"""FastAPI control plane for phases 1-5."""
from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from .cache import Cache
from .db import Database
from .memory import MemoryStore
from .pipeline import Pipeline
from .prompts import TOOL_CONTEXTS, build_prompt
from .rag import RAGService
from .telemetry import setup_tracing

setup_tracing(os.getenv("OTEL_SERVICE_NAME", "video-workbench-api"))
app = FastAPI(title="AI Video Workbench", version="1.0.0")
db = Database()
cache = Cache()
pipeline = Pipeline(db, cache)
memory = MemoryStore(db, cache)
rag = RAGService(db, cache)

from .unified import router as unified_router  # noqa: E402
app.include_router(unified_router)

from .production_middleware import install as install_production  # noqa: E402
PRODUCTION_STATUS = install_production(app)


class RenderRequest(BaseModel):
    idea: str = "夏日祭灯笼街"
    engine: str = "BLENDER_WORKBENCH"
    shot_type: str = "全景"
    characters: int = 1
    lighting: str = "暖色灯笼光"
    use_cache: bool = True


class FeedbackRequest(BaseModel):
    content: str
    scope: str = "global"
    kind: str = "feedback"
    source: str = "user"
    confidence: float = 1.0
    ttl_days: int = 90


class DocRequest(BaseModel):
    title: str
    content: str
    source: str = ""
    tags: str = ""


class QueryRequest(BaseModel):
    query: str
    top_k: int = 3
    use_cache: bool = True


@app.get("/health")
def health():
    return {"status": "ok", "db": db.backend, "cache": cache.backend, "service": "video-workbench-api"}


@app.post("/render")
def render(req: RenderRequest):
    if os.getenv("RENDERER_MODE", "local") == "remote":
        import json as _json
        import uuid as _uuid
        from .cache import content_key
        run_id = _uuid.uuid4().hex[:12]
        spec = pipeline._script_node(req.idea, req.shot_type, req.characters, req.lighting)
        payload = {"run_id": run_id, "idea": req.idea, "engine": req.engine, "spec": spec,
                   "use_cache": req.use_cache,
                   "cache_key": content_key("render", {"spec": spec, "engine": req.engine})}
        db.create_run(req.idea, req.engine, run_id=run_id)
        db.add_event(run_id, "script", "ok", "queued")
        cache._r.rpush("render:queue", _json.dumps(payload, ensure_ascii=False))
        return {"run_id": run_id, "status": "queued", "trace_id": run_id}
    return pipeline.run(req.idea, req.engine, req.shot_type, req.characters, req.lighting, req.use_cache)


@app.get("/runs")
def runs(limit: int = 50):
    return {"runs": db.list_runs(limit)}


@app.get("/runs/{run_id}")
def run_detail(run_id: str):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return {"run": run, "events": db.events(run_id)}


@app.get("/events")
def events(limit: int = 100):
    return {"events": db.recent_events(limit)}


# ---- Memory & feedback ----
@app.post("/memory/feedback")
def add_feedback(req: FeedbackRequest):
    return memory.add(req.content, req.scope, req.kind, req.source, req.confidence, req.ttl_days)


@app.get("/memory")
def list_memory(scope: str = "global", include_expired: bool = False):
    return {"memories": memory.list(scope, include_expired)}


@app.post("/memory/expire")
def expire_memory():
    return {"archived": memory.expire()}


# ---- RAG ----
@app.post("/rag/docs")
def add_doc(req: DocRequest):
    return rag.upsert(req.title, req.content, req.source, req.tags)


@app.post("/rag/query")
def rag_query(req: QueryRequest):
    return rag.query(req.query, req.top_k, req.use_cache)


@app.get("/rag/stats")
def rag_stats():
    return rag.stats()


@app.get("/prompt/preview")
def prompt_preview(idea: str = "夏日祭灯笼街", node: str = "script", scope: str = "global"):
    hits = rag.query(idea, top_k=2)["results"]
    rag_ctx = "\n".join(h["content"] for h in hits)
    return build_prompt(idea, node, memory, scope, rag_ctx)


@app.get("/tool-contexts")
def tool_contexts():
    return TOOL_CONTEXTS


# ---- Monitoring UI ----
@app.get("/", response_class=HTMLResponse)
def monitor_ui():
    from .unified import render_ui  # 统一控制台：四后端全流程 + 阶段状态
    return render_ui()


@app.get("/legacy-ui", response_class=HTMLResponse)
def monitor_ui_legacy():
    return """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>AI Video Workbench · Monitor</title>
<style>body{font-family:system-ui;background:#121418;color:#e6e8eb;margin:0;padding:20px}
h1{font-size:20px;margin:0 0 12px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.card{background:#1c2027;border:1px solid #2c323d;border-radius:10px;padding:14px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid #2c323d}
.bad{color:#ff7b72}.ok{color:#3fb950}.dim{color:#8b949e}a{color:#58a6ff}
button{background:#238636;color:#fff;border:0;border-radius:6px;padding:6px 12px;cursor:pointer}
input,select{background:#0d1117;color:#e6e8eb;border:1px solid #30363d;border-radius:6px;padding:6px}</style></head><body>
<h1>AI Video Workbench · 实时监控</h1>
<div class="grid">
<div class="card"><h3>触发渲染</h3>
<input id="idea" value="夏日祭灯笼街" style="width:65%">
<select id="engine"><option>BLENDER_WORKBENCH</option><option>CYCLES</option></select>
<button onclick="submitRender()">运行</button><pre id="result" class="dim"></pre></div>
<div class="card"><h3>后端状态</h3><pre id="health"></pre>
<p><a href="http://127.0.0.1:16686" target="_blank">Jaeger Trace ↗</a> ·
<a href="http://127.0.0.1:3000" target="_blank">Grafana ↗</a> ·
<a href="/docs" target="_blank">API Docs ↗</a></p></div>
</div>
<div class="card" style="margin-top:16px"><h3>最近 Run</h3><table><thead><tr><th>Run ID</th><th>创意</th><th>状态</th><th>引擎</th><th>降级</th><th>时间</th></tr></thead><tbody id="runs"></tbody></table></div>
<div class="card" style="margin-top:16px"><h3>节点 / 副产品 Trace 事件</h3><table><thead><tr><th>Run</th><th>节点</th><th>状态</th><th>耗时ms</th><th>降级</th><th>副产品</th></tr></thead><tbody id="events"></tbody></table></div>
<script>
async function refresh(){{
 const h=await (await fetch('/health')).json(); document.getElementById('health').textContent=JSON.stringify(h,null,2);
 const r=await (await fetch('/runs?limit=20')).json();
 document.getElementById('runs').innerHTML=r.runs.map(x=>`<tr><td>${{x.run_id}}</td><td>${{x.idea}}</td><td class="${{x.status==='ok'?'ok':'dim'}}">${{x.status}}</td><td>${{x.engine}}</td><td>${{x.degraded}}</td><td>${{x.created_at}}</td></tr>`).join('');
 const e=await (await fetch('/events?limit=40')).json();
 document.getElementById('events').innerHTML=e.events.map(x=>`<tr><td>${{x.run_id}}</td><td>${{x.node}}</td><td class="${{x.status==='ok'?'ok':(x.degraded?'bad':'dim')}}">${{x.status}}</td><td>${{x.duration_ms}}</td><td>${{x.degraded}}</td><td class="dim">${{x.artifact_path||''}}</td></tr>`).join('');
}}
async function submitRender(){{
 const body={{idea:document.getElementById('idea').value,engine:document.getElementById('engine').value}};
 document.getElementById('result').textContent='running...';
 const r=await (await fetch('/render',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}})).json();
 document.getElementById('result').textContent=JSON.stringify(r,null,2); refresh();
}}
refresh(); setInterval(refresh,3000);
</script></body></html>"""
