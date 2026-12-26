"""生产级质量与性能工程的回归测试（不依赖渲染 GPU / 外网）。"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.artifact_qc import check_frame, full_audit  # noqa: E402
from core.cache import Cache  # noqa: E402
from core.db import Database  # noqa: E402
from core.prod_config import CFG, SLO  # noqa: E402


def _img(path: Path, rgb: tuple[int, int, int], size: tuple[int, int] = (64, 64)) -> Path:
    Image.new("RGB", size, rgb).save(path)
    return path


def test_check_frame_black(tmp_path):
    r = check_frame(_img(tmp_path / "black.png", (0, 0, 0)))
    assert r["ok"] is False
    assert "black_or_too_dark" in r["reason"]
    assert r["brightness"] < CFG.min_frame_brightness
    assert set(r) >= {"ok", "brightness", "color_std", "black_ratio", "reason"}


def test_check_frame_flat_color(tmp_path):
    r = check_frame(_img(tmp_path / "flat.png", (200, 200, 200)))
    assert r["ok"] is False
    assert "flat_color" in r["reason"]
    assert r["color_std"] < CFG.min_frame_color_std


def test_check_frame_valid_gradient(tmp_path):
    arr = np.linspace(40, 220, 64 * 64, dtype=np.uint8).reshape((64, 64, 1))
    rgb = np.concatenate([arr, np.roll(arr, 10, axis=1), np.roll(arr, 20, axis=1)], axis=2)
    p = tmp_path / "grad.png"
    Image.fromarray(rgb).save(p)
    r = check_frame(p)
    assert r["ok"] is True, r
    assert r["brightness"] >= CFG.min_frame_brightness
    assert r["color_std"] >= CFG.min_frame_color_std


def test_missing_frame(tmp_path):
    r = check_frame(tmp_path / "nope.png")
    assert r["ok"] is False and "missing" in r["reason"]


def test_full_audit_missing_video(tmp_path):
    r = full_audit(None, tmp_path / "nope.mp4")
    assert r["passed"] is False
    assert {c["name"] for c in r["checks"]} >= {"video_stream", "frames", "audio"}


def test_cache_degrades_to_memory_on_dead_redis():
    c = Cache(redis_url="redis://127.0.0.1:6399/0")
    assert c.backend == "memory"
    k = "test:" + uuid.uuid4().hex
    c.set_json(k, {"ok": 1}, ttl=10)
    assert c.get_json(k) == {"ok": 1}


def test_db_degrades_to_sqlite_on_dead_postgres(tmp_path):
    db = Database(dsn="postgresql+psycopg://u:p@127.0.0.1:5499/nope",
                  sqlite_path=tmp_path / "fallback.db")
    assert db.backend == "sqlite"
    run = db.create_run("fault test", engine="BLENDER_WORKBENCH")
    assert db.cas_update(run["run_id"], run["version"], status="ok")
    assert db.get_run(run["run_id"])["status"] == "ok"


def test_slo_idempotency_target():
    assert SLO["idempotency_consistency"]["target"] == 1.0
    assert SLO["idempotency_consistency"]["error_budget"] == 0
