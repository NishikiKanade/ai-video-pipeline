"""Phase 1-5 regression suite."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.api import app, db, cache, rag, memory
from core.evals import evaluate, load_cases
from core.pipeline import Pipeline


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_render_and_trace_events(client):
    r = client.post("/render", json={"idea": "夏日祭灯笼街", "engine": "BLENDER_WORKBENCH", "use_cache": False})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in ("ok", "degraded")
    assert body["trace_id"]
    assert Path(body["artifact"]).exists()
    detail = client.get(f"/runs/{body['run_id']}").json()
    nodes = {e["node"] for e in detail["events"]}
    assert {"script", "render", "mux"}.issubset(nodes)


def test_render_cache_hit(client):
    payload = {"idea": "缓存验证场景", "engine": "BLENDER_WORKBENCH", "use_cache": True}
    first = client.post("/render", json=payload).json()
    second = client.post("/render", json=payload).json()
    assert first["status"] == "ok"
    assert second["status"] == "ok"
    assert "cache_hit" in second["degraded"]


def test_degradation_ladder(client):
    r = client.post("/render", json={"idea": "降级测试", "engine": "CYCLES", "use_cache": False})
    assert r.status_code == 200
    assert r.json()["engine"] in ("CYCLES", "BLENDER_WORKBENCH")


def test_memory_feedback_and_expiry(client):
    r = client.post("/memory/feedback", json={"content": "不要使用过亮的暖色", "ttl_days": 1})
    assert r.status_code == 200
    items = client.get("/memory").json()["memories"]
    assert any("过亮" in m["content"] for m in items)
    assert client.post("/memory/expire").status_code == 200


def test_rag_multirecall_and_cache(client):
    r = client.post("/rag/docs", json={"title": "Blender 白模预演", "content": "Workbench 渲染最快，适合无 GPU CPU 环境", "tags": "blender,render"})
    assert r.status_code == 200
    client.post("/rag/docs", json={"title": "上下文工程", "content": "spec.json 是唯一真相源，风格锚保证角色一致性", "tags": "context"})
    q = {"query": "Blender CPU 渲染", "top_k": 2}
    first = client.post("/rag/query", json=q).json()
    second = client.post("/rag/query", json=q).json()
    assert first["results"], first
    assert "Blender" in first["results"][0]["title"]
    assert first["channels"] == ["lexical", "semantic", "rerank"]
    assert second["cache_hit"] is True


def test_monitor_ui(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "实时监控" in r.text


def test_dataset_evaluation():
    p = Pipeline(db, cache)
    cases = load_cases(ROOT / "datasets/cases")
    result = evaluate(p, cases)
    assert result["total"] >= 2
    assert result["pass_rate"] == 1.0, result
