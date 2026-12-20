r"""视频 Agent 监控平台 — FastAPI 后端。

读取流水线真实数据（事件溯源 / 运行状态 / 审查记录 / 多 Agent 报告），
提供 REST API 供前端展示"Agent 全生命周期 + 性能状态"。

数据来源（可通过环境变量覆盖）：
  - pipeline.db: runs / events / artifacts / reviews / llm_cache
  - cloudflow/state/harness/*_reviews.jsonl: Harness 门禁记录
  - cloudflow/state/multi_agent/report.json: 多 Agent 任务报告

启动：uvicorn app:app --reload --port 8100
"""
import json
import os
import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

# 数据根目录（默认指向本机工作台；部署时用环境变量覆盖）
DATA_ROOT = Path(os.getenv("VIDEO_DATA_ROOT", r"D:\TIAOCAO\AI视频工作台"))
DB_PATH = DATA_ROOT / "videodemo" / "_workspace" / "_platform" / "pipeline.db"
STATE = DATA_ROOT / "cloudflow" / "state"

app = FastAPI(title="Video Agent Monitor", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


@app.get("/api/health")
def health():
    """健康检测：服务 + 依赖数据源状态。"""
    return {
        "status": "ok",
        "database": "ok" if DB_PATH.exists() else "missing",
        "harness_logs": len(list((STATE / "harness").glob("*.jsonl"))) if (STATE / "harness").exists() else 0,
        "agent_report": (STATE / "multi_agent" / "report.json").exists(),
        "data_root": str(DATA_ROOT),
    }


@app.get("/api/runs")
def runs():
    """运行列表：每次任务的状态、重试次数、输出。"""
    with db() as c:
        rows = c.execute(
            "SELECT run_id, idea, status, current_node, retry_count, output, created_at, updated_at "
            "FROM runs ORDER BY created_at DESC LIMIT 100"
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/events/{run_id}")
def events(run_id: str):
    """单次运行的事件时间线（全生命周期）。
    payload 为 JSON 字符串，解析后返回；parent_event_id 可还原链路树。"""
    with db() as c:
        rows = c.execute(
            "SELECT id, node, type, payload, parent_event_id, created_at "
            "FROM events WHERE run_id=? ORDER BY id", (run_id,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = json.loads(d["payload"]) if d["payload"] else None
        except (ValueError, TypeError):
            pass
        out.append(d)
    return out


@app.get("/api/metrics")
def metrics():
    """性能聚合：任务成功率、事件量、缓存/降级/回灌次数、平均重试。"""
    with db() as c:
        total = c.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        done = c.execute("SELECT COUNT(*) FROM runs WHERE status='done'").fetchone()[0]
        events_n = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        artifacts_n = c.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        retries = c.execute("SELECT AVG(retry_count) FROM runs").fetchone()[0] or 0
        # 事件类型分布（缓存命中 / 门禁 / 失败 / 降级）
        types = {}
        for row in c.execute("SELECT type, COUNT(*) n FROM events GROUP BY type"):
            types[row["type"]] = row["n"]
    return {
        "runs_total": total,
        "runs_done": done,
        "success_rate": round(done / total, 4) if total else 0,
        "events_total": events_n,
        "artifacts_total": artifacts_n,
        "avg_retry": round(retries, 2),
        "event_type_breakdown": types,
    }


@app.get("/api/agents")
def agents():
    """多 Agent 任务看板：读真实 report.json，返回每任务状态与 reviewer 结论。"""
    rp = STATE / "multi_agent" / "report.json"
    if not rp.exists():
        return {"available": False, "tasks": []}
    try:
        data = json.loads(rp.read_text(encoding="utf-8"))
    except Exception:
        raise HTTPException(500, "report.json 解析失败")
    return {
        "available": True,
        "idea": data.get("idea"),
        "ok": data.get("ok"),
        "failed": data.get("failed"),
        "tasks": [
            {"id": r.get("id"), "ok": r.get("ok"), "elapsed_ms": r.get("elapsed_ms"),
             "failures": r.get("failures", [])}
            for r in data.get("results", [])
        ],
    }


@app.get("/api/reviews")
def reviews():
    """Harness 质量门禁记录：四阶段检查点 + 三级 reviewer 结论。"""
    out = []
    hd = STATE / "harness"
    if hd.exists():
        for f in sorted(hd.glob("*_reviews.jsonl")):
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    return out[-50:]


@app.get("/api/artifacts")
def artifacts():
    """产物清单：版本、状态、配方（验证副产物不重复生成）。"""
    with db() as c:
        rows = c.execute(
            "SELECT run_id, node, type, path, version, status, created_at "
            "FROM artifacts ORDER BY created_at DESC LIMIT 100"
        ).fetchall()
    return [dict(r) for r in rows]
