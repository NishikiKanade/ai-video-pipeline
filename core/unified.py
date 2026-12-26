"""Unified control plane: run any backend pipeline and watch stage status live.

Adds /api/backends, /api/runs, /api/runs/{id}/events, /artifacts and the full
web console (render_ui) that api.py serves at "/".
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .backends import WORKSPACE, backend_catalog, run_backend
from .db import Database, json_dumps
from .delivery_gate import audit

router = APIRouter()
_db = Database()
_db_lock = threading.Lock()
_IDEM_READY = False


def _ensure_idem():
    global _IDEM_READY
    if not _IDEM_READY:
        _db.execute("CREATE TABLE IF NOT EXISTS idempotency ("
                    "key TEXT PRIMARY KEY, run_id TEXT NOT NULL, created_at TEXT NOT NULL)")
        _IDEM_READY = True


ALLOWED_ARTIFACT_SUFFIX = {".mp4", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".wav", ".mp3", ".json", ".txt"}


class UnifiedRunRequest(BaseModel):
    idea: str = "夏日祭灯笼街的治愈故事"
    backend: str = "animeflow"


@router.get("/api/backends")
def list_backends():
    return {"backends": backend_catalog()}


@router.post("/api/runs")
def create_unified_run(req: UnifiedRunRequest,
                       idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    catalog = {b["id"]: b for b in backend_catalog()}
    b = catalog.get(req.backend)
    if not b:
        raise HTTPException(404, f"unknown backend: {req.backend}")
    if not b["available"]:
        raise HTTPException(409, b["reason"] or "backend unavailable")
    _ensure_idem()
    run_id = "u" + uuid.uuid4().hex[:10]
    if idempotency_key:
        # 原子占位：INSERT ... ON CONFLICT DO NOTHING 消除 SELECT-then-INSERT 竞态
        _db.execute(
            "INSERT INTO idempotency (key, run_id, created_at) VALUES (:k, :r, :t) "
            "ON CONFLICT (key) DO NOTHING",
            {"k": idempotency_key, "r": run_id,
             "t": datetime.now(timezone.utc).isoformat()},
        )
        rows = _db.execute("SELECT run_id FROM idempotency WHERE key = :k",
                           {"k": idempotency_key})
        existing = rows[0]["run_id"] if rows else None
        if existing and existing != run_id:
            return {"run_id": existing, "backend": req.backend, "status": "replayed",
                    "replayed": True}
    _db.create_run(req.idea, req.backend, run_id=run_id)
    _db.add_event(run_id, "backend", "pending", f"已排队：{b['name']}")
    threading.Thread(target=_execute, args=(run_id, req.backend, req.idea), daemon=True).start()
    return {"run_id": run_id, "backend": req.backend, "status": "running", "replayed": False}


def _execute(run_id: str, backend_id: str, idea: str) -> None:
    from .prod_config import CFG  # 局部导入避免循环

    def emit(node: str, status: str, message: str = "", duration_ms: int = 0,
             degraded: bool = False, artifact: str | None = None) -> None:
        with _db_lock:
            _db.add_event(run_id, node, status, message,
                          artifact_path=artifact, duration_ms=duration_ms, degraded=degraded)
        try:
            from .ops import JsonLogger
            JsonLogger().emit("node", run_id=run_id, node=node, status=status,
                              message=message, duration_ms=duration_ms, degraded=degraded)
        except Exception:
            pass

    # 人审闸：生产模式且渲染前必须先批准（通过 /prod/approvals/{id}/approve）
    try:
        from .ops import ApprovalGate
        approval = ApprovalGate()
        if CFG.hitl_required and backend_id in ("blender3d", "animeflow"):
            aid = approval.request(run_id, "pre_render", {"idea": idea, "backend": backend_id})
            emit("hitl", "pending", f"需人审批准: {aid}")
            # 非阻塞：生产模式下未批准则停在本节点，等待 approve 后由上层恢复执行
            if not approval.is_approved(run_id):
                with _db_lock:
                    _db.cas_update(run_id, _db.get_run(run_id)["version"],
                                   status="pending_approval")
                return
    except Exception:
        pass

    # 资源闸门：CPU 密集后端跨进程互斥，避免渲染与评测互踩
    gate_acquired = False
    try:
        from .ops import ResourceGate
        rg = ResourceGate(max_cpu_jobs=CFG.max_concurrent_runs)
        gate_acquired = rg.acquire("cpu", timeout=30.0)
        if not gate_acquired:
            emit("resource", "degraded", "CPU 资源闸门忙，排队等待")
    except Exception:
        pass

    try:
        res = run_backend(backend_id, run_id, idea, emit)
        gate = audit(backend_id, run_id=run_id)
        ok = bool(res["ok"]) and bool(gate["passed"])
        failures = [c for c in gate.get("checks", []) if not c["ok"]]
        emit("delivery", "ok" if ok else "failed",
             "门禁全绿" if ok else
             ("后端执行失败" if not res["ok"] else
              "；".join(f"{c['name']}({c['detail']})" for c in failures)[:400]),
             degraded=not ok)
        run = _db.get_run(run_id)
        status = "ok" if ok else ("degraded" if res["ok"] else "failed")
        degraded = [] if ok else (["delivery_gate_failed"] if res["ok"] else ["backend_failed"])
        # 内容级副产品检测（黑帧/纯色/音视频流），不阻断但写入事件与 recipe
        try:
            from . import artifact_qc
            if CFG.artifact_qc and res["artifact"] and Path(res["artifact"]).exists():
                qc = artifact_qc.full_audit(None, res["artifact"])
                emit("artifact_qc", "ok" if qc["passed"] else "failed",
                     json.dumps(qc.get("metrics", {}), ensure_ascii=False)[:300],
                     degraded=not qc["passed"])
                metrics = qc.get("metrics", {})
            else:
                metrics = {}
        except Exception:
            metrics = {}

        with _db_lock:
            _db.cas_update(run_id, run["version"], status=status,
                           degraded=json_dumps(degraded),
                           recipe_json=json_dumps({"backend": backend_id, "artifact": res["artifact"],
                                                   "message": res["message"][:300],
                                                   "gate": gate["passed"], "qc": metrics}))
    except Exception as exc:  # keep thread from dying silently
        with _db_lock:
            _db.add_event(run_id, "backend", "failed", str(exc)[:500], degraded=True)
            run = _db.get_run(run_id)
            _db.cas_update(run_id, run["version"], status="failed")
    finally:
        if gate_acquired:
            try:
                from .ops import ResourceGate
                ResourceGate().release("cpu")
            except Exception:
                pass


@router.get("/api/runs/{run_id}/events")
def run_events(run_id: str, after: int = 0):
    run = _db.get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    events = [e for e in _db.events(run_id) if int(e["id"]) > after]
    return {"run": run, "events": events}


@router.get("/api/runs")
def list_unified_runs(limit: int = 30):
    return {"runs": _db.list_runs(limit)}


@router.get("/artifacts")
def artifact(p: str):
    path = Path(p).resolve()
    if path != WORKSPACE and WORKSPACE not in path.parents:
        raise HTTPException(403, "path outside workspace")
    if path.suffix.lower() not in ALLOWED_ARTIFACT_SUFFIX:
        raise HTTPException(403, "file type not allowed")
    if not path.is_file():
        raise HTTPException(404, "artifact not found")
    return FileResponse(str(path))


def render_ui() -> str:
    return _UI


_UI = r"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI 视频工作台 · 统一控制台</title>
<style>
:root{--bg:#0d1117;--card:#161b22;--line:#30363d;--fg:#e6edf3;--dim:#8b949e;
 --ok:#3fb950;--bad:#f85149;--run:#d29922;--acc:#58a6ff}
*{box-sizing:border-box}body{font-family:system-ui,"Microsoft YaHei",sans-serif;background:var(--bg);color:var(--fg);margin:0;padding:18px}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--dim);font-size:12px;margin-bottom:14px}
.grid{display:grid;grid-template-columns:340px 1fr;gap:14px;align-items:start}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:14px}
.card h3{font-size:14px;margin:0 0 10px;color:var(--acc)}
textarea,input,select{background:#0d1117;color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:7px;font-size:13px;width:100%}
button{background:#238636;color:#fff;border:0;border-radius:6px;padding:7px 14px;cursor:pointer;font-size:13px}
button:disabled{opacity:.45;cursor:not-allowed}
table{width:100%;border-collapse:collapse;font-size:12.5px}
td,th{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
.badge{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;border:1px solid var(--line)}
.b-ok{color:var(--ok);border-color:var(--ok)}.b-failed{color:var(--bad);border-color:var(--bad)}
.b-running{color:var(--run);border-color:var(--run)}.b-dim{color:var(--dim)}
.stages{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0 4px}
.stage{border:1px solid var(--line);border-radius:8px;padding:6px 12px;font-size:12px;color:var(--dim);position:relative}
.stage.ok{color:var(--ok);border-color:var(--ok)}
.stage.running{color:var(--run);border-color:var(--run);animation:pulse 1.2s infinite}
.stage.failed{color:var(--bad);border-color:var(--bad)}
@keyframes pulse{50%{opacity:.55}}
.msg{color:var(--dim);font-size:12px;margin:4px 0}
video,img.artifact{max-width:280px;border-radius:8px;border:1px solid var(--line);display:block;margin-top:8px}
pre{white-space:pre-wrap;word-break:break-all;font-size:12px;color:var(--dim)}
a{color:var(--acc)}tr.sel td{background:#1c2431}
.small{font-size:11px;color:var(--dim)}
</style></head><body>
<h1>🎬 AI 视频工作台 · 统一控制台</h1>
<div class="sub">全流程实时监控 · 一个入口驱动全部流水线 · <span id="health"></span> · <a href="/docs">API</a> · <a href="http://127.0.0.1:16686" target="_blank">Jaeger</a></div>
<div class="grid">
<div>
  <div class="card">
    <h3>🚀 新建全流程运行</h3>
    <textarea id="idea" rows="3">夏夜灯笼街的治愈故事</textarea>
    <div style="height:8px"></div>
    <select id="backend"></select>
    <div class="msg" id="backend-desc"></div>
    <div style="height:8px"></div>
    <button id="go" onclick="submitRun()">开始自动制作</button>
    <div class="msg" id="submit-msg"></div>
  </div>
  <div class="card">
    <h3>📋 运行列表</h3>
    <table><thead><tr><th>Run</th><th>创意</th><th>后端</th><th>状态</th><th>阶段</th><th>耗时</th></tr></thead>
    <tbody id="runs"></tbody></table>
  </div>
</div>
<div>
  <div class="card" id="detail-card">
    <h3 id="detail-title">运行详情 <span class="small">（点击左侧列表选择）</span></h3>
    <div class="stages" id="stages"></div>
    <div class="msg" id="final-msg"></div>
    <div id="artifact"></div>
    <div style="height:6px"></div>
    <table><thead><tr><th style="width:70px">阶段</th><th style="width:64px">状态</th><th>信息</th><th style="width:70px">耗时</th><th>时间</th></tr></thead>
    <tbody id="events"></tbody></table>
  </div>
</div>
</div>
<script>
let backends = {}, selected = null, lastEventId = 0, allEvents = {}, timer = null;
const $ = id => document.getElementById(id);
const esc = s => (s==null?'':String(s)).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const badge = st => `<span class="badge b-${st==='ok'?'ok':st==='failed'?'failed':(st==='running'?'running':'dim')}">${esc(st)}</span>`;

async function loadBackends(){
  const d = await (await fetch('/api/backends')).json();
  $('backend').innerHTML = d.backends.map(b =>
    `<option value="${b.id}" ${b.available?'':'disabled'}>${esc(b.name)}${b.available?'':' · 不可用'}</option>`).join('');
  d.backends.forEach(b => backends[b.id] = b);
  showDesc();
}
function showDesc(){
  const b = backends[$('backend').value];
  $('backend-desc').textContent = b ? (b.available ? b.desc : (b.reason||'不可用')) : '';
}

async function submitRun(){
  const body = {idea: $('idea').value.trim(), backend: $('backend').value};
  if (!body.idea) { $('submit-msg').textContent = '请输入创意'; return; }
  $('go').disabled = true; $('submit-msg').textContent = '提交中…';
  const r = await fetch('/api/runs', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  $('go').disabled = false;
  if (!r.ok) { $('submit-msg').textContent = '提交失败: ' + (await r.text()); return; }
  const d = await r.json();
  $('submit-msg').textContent = '已启动 run_id=' + d.run_id;
  selected = d.run_id; lastEventId = 0; refreshRuns(); selectRun(d.run_id);
}

async function refreshRuns(){
  const d = await (await fetch('/api/runs?limit=30')).json();
  $('runs').innerHTML = d.runs.map(r => {
    const b = backends[r.engine]; const label = b ? b.name : r.engine;
    const sel = r.run_id === selected ? ' class="sel"' : '';
    return `<tr${sel} style="cursor:pointer" onclick="selectRun('${r.run_id}')">
      <td>${esc(r.run_id)}</td><td>${esc(r.idea.slice(0,16))}</td>
      <td class="small">${esc(label)}</td><td>${badge(r.status)}</td>
      <td class="small">${esc(r.updated_at.slice(11,19))}</td></tr>`;
  }).join('');
}

async function selectRun(id){
  selected = id; lastEventId = 0; allEvents = {};
  $('events').innerHTML=''; $('artifact').innerHTML=''; $('final-msg').textContent='';
  clearTimeout(timer); pollEvents();
}

function renderStages(bk, events){
  const b = backends[bk]; if (!b) return;
  const state = {};
  let final = null;
  events.forEach(e => {
    const st = b.stages.find(s => s.id === e.node);
    if (st && e.status !== 'log') state[e.node] = e.status;
    if ((e.node === 'final' || e.node === 'backend') && e.status !== 'pending') final = e;
  });
  $('stages').innerHTML = b.stages.map(s =>
    `<div class="stage ${state[s.id]||''}">${esc(s.label)}</div>`).join('');
  if (final){
    $('final-msg').innerHTML = `${badge(final.status)} <span class="msg">${esc(final.message)}</span>`;
    const ap = events.filter(e => e.artifact_path).map(e => e.artifact_path).pop();
    if (ap){
      const u = '/artifacts?p=' + encodeURIComponent(ap);
      let html = '';
      if (ap.endsWith('.mp4')) html = `<video controls src="${u}"></video>`;
      else if (/\.(png|jpg|jpeg|webp|gif)$/.test(ap)) html = `<img class="artifact" src="${u}">`;
      html += `<a class="small" href="${u}" download>⬇ 下载 ${esc(ap.split('/').pop())}</a>`;
      $('artifact').innerHTML = html;
    }
  }
}

async function pollEvents(){
  if (!selected) return;
  try {
    const d = await (await fetch(`/api/runs/${selected}/events?after=${lastEventId}`)).json();
    if (d.run){
      if (d.events.length){
        d.events.forEach(e => allEvents[e.id] = e);
        lastEventId = Math.max(lastEventId, ...d.events.map(e => e.id));
      }
      const evs = Object.values(allEvents);
      $('detail-title').innerHTML = `运行详情 <span class="small">${esc(selected)} · ${esc(d.run.engine)} · ${badge(d.run.status)}</span>`;
      $('events').innerHTML = evs.map(e =>
        `<tr><td class="small">${esc(e.node)}</td><td>${badge(e.status)}</td>
         <td class="small">${esc(e.message).slice(0,120)}</td>
         <td>${e.duration_ms||''}</td><td class="small">${esc(e.created_at.slice(11,19))}</td></tr>`).join('');
      renderStages(d.run.engine, evs);
    }
  } catch(e){}
  timer = setTimeout(pollEvents, 1200);
}

async function init(){
  await loadBackends();
  $('backend').onchange = showDesc;
  const h = await (await fetch('/health')).json();
  $('health').textContent = `db=${h.db} · cache=${h.cache}`;
  refreshRuns(); setInterval(refreshRuns, 2500);
}
init();
</script></body></html>"""
