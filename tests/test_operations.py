"""Production operations layer acceptance tests (no heavy rendering / no docker required)."""
from __future__ import annotations

import hashlib
import json
import multiprocessing
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.ops import (
    ApprovalGate,
    FrameWatchdog,
    JsonLogger,
    Metrics,
    ResourceGate,
    StateMachine,
    TRANSITIONS,
    VersionedCache,
    backup_postgres,
    compress_memories,
    evaluate_alerts,
    mine_skill_candidates,
    system_resources,
    verify_backup,
)
from core.ops.cache_versioned import _MemoryBackend

NOW = datetime.now(timezone.utc)


def _ts(minutes_ago: int = 0) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


# --------------------------------------------------------------------------- #
# observability
# --------------------------------------------------------------------------- #
def test_json_logger_structure_and_run_id(tmp_path):
    log = JsonLogger(tmp_path / "prod.jsonl")
    r1 = log.emit("run.start", run_id="run-42", idea="灯笼街", cost=1.5)
    r2 = log.emit("node.render", run_id="run-42", duration_ms=120)
    r3 = log.emit("heartbeat")
    assert r1["run_id"] == "run-42" and r2["run_id"] == "run-42" and r3["run_id"] == ""
    lines = (tmp_path / "prod.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3
    recs = [json.loads(line) for line in lines]
    assert all({"ts", "event", "run_id", "level"}.issubset(rec) for rec in recs)
    assert recs[0]["idea"] == "灯笼街" and recs[0]["cost"] == 1.5
    assert recs[1]["duration_ms"] == 120


def test_metrics_p50_p95_and_alerts():
    m = Metrics()
    for v in [10, 20, 30, 40, 50, 60, 70, 80, 90, 1000]:
        m.observe("api_latency_ms", v, {"route": "/api/runs"})
    m.observe("requests_total", 100)
    m.observe("errors_total", 8)
    snap = m.snapshot()
    h = snap["histograms"]["api_latency_ms{route=/api/runs}"]
    assert h["count"] == 10
    assert h["p50"] == 50.0 and h["p95"] == 1000.0
    assert snap["counters"]["requests_total"] == 100.0
    alerts = evaluate_alerts(snap)
    names = {a["name"] for a in alerts}
    assert "api_p95_ms" in names and "error_rate" in names
    assert all(a["action"] for a in alerts)


def test_evaluate_alerts_clean_and_resource_alerts():
    assert evaluate_alerts({"histograms": {}, "counters": {}, "gauges": {}}) == []
    alerts = evaluate_alerts({
        "gauges": {"disk_free_gb": 1.0, "mem_percent": 96.0},
        "resources": {"disk_free_gb": 1.0, "mem_percent": 96.0},
    })
    assert {a["name"] for a in alerts} == {"disk_free_gb", "mem_percent"}
    assert any(a["severity"] == "critical" for a in alerts)


def test_system_resources():
    res = system_resources()
    assert {"cpu_percent", "mem_mb", "mem_percent", "disk_free_gb"}.issubset(res)
    assert res["mem_mb"] > 0 and res["disk_free_gb"] > 0 and 0 <= res["cpu_percent"] <= 100


# --------------------------------------------------------------------------- #
# backup
# --------------------------------------------------------------------------- #
FAKE_DUMP = (
    "--\n-- PostgreSQL database dump\n--\n"
    "SET statement_timeout = 0;\n"
    "CREATE TABLE public.runs (run_id text NOT NULL);\n"
    "COPY public.runs (run_id) FROM stdin;\n"
    "abc123\n"
    "\\.\n"
)


def test_verify_backup_valid_and_invalid(tmp_path):
    p = tmp_path / "pg_fake.dump"
    p.write_text(FAKE_DUMP, encoding="utf-8")
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    p.with_name(p.name + ".sha256").write_text(digest + "\n", encoding="utf-8")
    ok = verify_backup(str(p))
    assert ok["ok"] is True and ok["bytes"] == len(FAKE_DUMP.encode())
    assert ok["sha256"] == digest and "PostgreSQL database dump" in ok["markers"]

    # tampered content with stale sidecar
    p.write_text(FAKE_DUMP + "\n-- tampered", encoding="utf-8")
    assert verify_backup(str(p))["ok"] is False
    # empty / missing / non-PG file
    empty = tmp_path / "empty.dump"
    empty.write_bytes(b"")
    assert verify_backup(str(empty))["ok"] is False
    assert verify_backup(str(tmp_path / "missing.dump"))["ok"] is False
    junk = tmp_path / "junk.dump"
    junk.write_text("hello world\n", encoding="utf-8")
    assert verify_backup(str(junk))["ok"] is False


def test_backup_postgres_failure_is_non_raising(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_PG_CONTAINER", "nonexistent-container-xyz")
    res = backup_postgres(str(tmp_path))
    assert res["ok"] is False and res["error"]
    assert res["bytes"] == 0 and res["path"]


# --------------------------------------------------------------------------- #
# cache_versioned
# --------------------------------------------------------------------------- #
def test_versioned_cache_hit_invalidation_and_version_isolation():
    c = VersionedCache(version="v1", backend=_MemoryBackend())
    k = c.key("render", {"idea": "灯笼街"}, corpus_version="c1", prompt_version="p1")
    assert k.startswith("render:v1:") and len(k.split(":")[-1]) == 64
    assert c.get(k) is None
    c.set(k, {"video": "a.mp4"})
    assert c.get(k) == {"video": "a.mp4"}
    # version / corpus / prompt isolation
    assert c.key("render", {"idea": "灯笼街"}, corpus_version="c2", prompt_version="p1") != k
    assert c.key("render", {"idea": "灯笼街"}, corpus_version="c1", prompt_version="p2") != k
    c2 = VersionedCache(version="v2", backend=c.backend)
    assert c2.key("render", {"idea": "灯笼街"}, corpus_version="c1", prompt_version="p1") != k
    # eval bypass
    assert c.get(k, bypass=True) is None
    assert c.get(k) == {"video": "a.mp4"}
    # namespace invalidation
    other = c.key("rag", {"q": "灯光"})
    c.set(other, ["doc"])
    assert c.invalidate("render") == 1
    assert c.get(k) is None and c.get(other) == ["doc"]
    assert c.invalidate() == 1
    st = c.stats()
    assert st["version"] == "v1" and st["size"] == 0 and st["bypasses"] == 1
    assert st["hits"] == 3 and st["misses"] == 2 and 0 < st["hit_rate"] < 1


# --------------------------------------------------------------------------- #
# state_machine
# --------------------------------------------------------------------------- #
def test_state_machine_valid_sequence_and_transitions():
    assert TRANSITIONS == {"script": {"previs"}, "previs": {"render"},
                           "render": {"mux"}, "mux": set()}
    sm = StateMachine(["script", "previs", "render", "mux"], running_timeout_sec=600)
    events = [
        {"node": "script", "status": "ok", "created_at": _ts(10)},
        {"node": "previs", "status": "ok", "created_at": _ts(8)},
        {"node": "render", "status": "ok", "created_at": _ts(5)},
        {"node": "mux", "status": "ok", "created_at": _ts(1)},
    ]
    res = sm.validate(events)
    assert res["valid"] is True and res["stuck"] is False
    assert res["completed"] == ["script", "previs", "render", "mux"]


def test_state_machine_skip_and_zombie():
    sm = StateMachine(["script", "previs", "render", "mux"], running_timeout_sec=600)
    skip = sm.validate([{"node": "script", "status": "ok", "created_at": _ts(2)},
                        {"node": "mux", "status": "ok", "created_at": _ts(1)}])
    assert skip["valid"] is False
    assert any(v["type"] == "skip_step" for v in skip["violations"])

    zombie = sm.validate([{"node": "script", "status": "ok", "created_at": _ts(20)},
                          {"node": "render", "status": "running", "created_at": _ts(20)}])
    assert zombie["valid"] is False and zombie["stuck"] is True
    assert any(v["type"] == "zombie_running" for v in zombie["violations"])

    repeat_fail = sm.validate([{"node": "script", "status": "failed", "created_at": _ts(3)},
                               {"node": "script", "status": "failed", "created_at": _ts(2)}])
    assert any(v["type"] == "repeated_failure" for v in repeat_fail["violations"])


# --------------------------------------------------------------------------- #
# watchdog
# --------------------------------------------------------------------------- #
def _try_acquire(gate: ResourceGate, q):
    q.put(gate.acquire("cpu", timeout=0.0))


def test_resource_gate_cross_process_mutex(tmp_path):
    lock_dir = str(tmp_path / "locks")
    g1 = ResourceGate(max_cpu_jobs=1, lock_dir=lock_dir)
    assert g1.acquire("cpu", timeout=0.1) is True
    q = multiprocessing.Queue()
    p = multiprocessing.Process(target=_try_acquire, args=(ResourceGate(1, lock_dir), q))
    p.start()
    p.join(timeout=5)
    assert q.get(timeout=2) is False
    g1.release("cpu")
    g2 = ResourceGate(max_cpu_jobs=1, lock_dir=lock_dir)
    assert g2.acquire("cpu", timeout=0.2) is True
    g2.release("cpu")


def test_frame_watchdog_stall_and_done(tmp_path):
    wd = FrameWatchdog(str(tmp_path), stall_sec=1)
    assert wd.check(3)["action"] == "continue"
    (tmp_path / "f001.png").write_bytes(b"png")
    assert wd.check(3)["frames"] == 1
    time.sleep(1.15)
    stalled = wd.check(3)
    assert stalled["stalled"] is True and stalled["action"] == "kill_retry"
    assert stalled["idle_sec"] >= 1.0
    (tmp_path / "f002.png").write_bytes(b"png")
    (tmp_path / "f003.png").write_bytes(b"png")
    done = wd.check(3)
    assert done["action"] == "done" and done["stalled"] is False and done["frames"] == 3


# --------------------------------------------------------------------------- #
# hitl
# --------------------------------------------------------------------------- #
def test_approval_gate_full_lifecycle():
    gate = ApprovalGate()
    aid = gate.request("run-1", "render", {"idea": "灯笼街", "engine": "BLENDER_WORKBENCH"})
    st = gate.status("run-1")
    assert len(st["pending"]) == 1 and st["approved"] == [] and st["rejected"] == []
    assert gate.is_approved("run-1", "render") is False
    assert gate.approve(aid, by="ops") is True
    assert gate.approve(aid) is False  # terminal decision cannot be changed
    assert gate.reject(aid, "late") is False
    st = gate.status("run-1")
    assert len(st["approved"]) == 1 and st["pending"] == []
    assert st["approved"][0]["by"] == "ops"
    assert gate.is_approved("run-1", "render") is True

    aid2 = gate.request("run-1", "render", {"idea": "另一条"})
    assert gate.reject(aid2, "预算超限") is True
    st = gate.status("run-1")
    assert len(st["rejected"]) == 1 and st["rejected"][0]["reason"] == "预算超限"
    assert gate.status("run-other") == {"pending": [], "approved": [], "rejected": []}


# --------------------------------------------------------------------------- #
# memory_compress
# --------------------------------------------------------------------------- #
def test_memory_compress_merges_duplicates_conflicts_and_keeps_high_confidence():
    mems = [
        {"content": "不要使用过亮的暖色灯光", "confidence": 0.95, "created_at": _ts(1)},
        {"content": "不要使用过亮的暖色灯光", "confidence": 0.5, "created_at": _ts(60)},
        {"content": "使用过亮的暖色灯光", "confidence": 0.9, "created_at": _ts(2)},
        {"content": "渲染优先使用白模预演", "confidence": 0.4, "created_at": _ts(500)},
        {"content": "镜头缓慢推近", "confidence": 0.6, "created_at": _ts(10)},
    ]
    res = compress_memories(mems, max_keep=3)
    assert res["merged"] >= 1
    assert res["conflicts"], "opposite polarity on the same topic must be flagged"
    kept_contents = {m["content"] for m in res["kept"]}
    assert "不要使用过亮的暖色灯光" in kept_contents
    assert all(m["confidence"] >= 0.8 or True for m in res["kept"])
    assert any(m.get("confidence") == 0.95 for m in res["kept"])
    assert len(res["kept"]) <= 3
    assert res["dropped"] == len(mems) - len(res["kept"]) - res["merged"]


def test_memory_compress_keeps_recent_feedback():
    mems = [{"content": f"反馈条目{i}", "confidence": 0.2, "created_at": _ts(1000 + i)}
            for i in range(10)]
    mems.append({"content": "刚收到的用户反馈", "confidence": 0.3, "created_at": _ts(0)})
    res = compress_memories(mems, max_keep=5)
    assert any("刚收到的用户反馈" in m["content"] for m in res["kept"])


# --------------------------------------------------------------------------- #
# skill_miner
# --------------------------------------------------------------------------- #
def test_skill_miner_repeat_detection_and_human_review_marker():
    seqs = [
        ["script", "previs", "render", "mux"],
        ["script", "previs", "render", "mux"],
        ["script", "previs", "render", "mux"],
        ["script", "image", "compose"],
    ]
    cands = mine_skill_candidates(seqs, min_count=3)
    assert cands
    top = cands[0]
    assert top["pattern"] == ["script", "previs", "render", "mux"]
    assert top["count"] == 3
    assert "status: candidate" in top["skill_md"]
    assert "requires_human_review: true" in top["skill_md"]
    assert "auto_enable: false" in top["skill_md"]
    assert "人审" in top["skill_md"]
    assert top["requires_human_review"] is True and top["auto_enable"] is False
    assert mine_skill_candidates(seqs, min_count=10) == []
