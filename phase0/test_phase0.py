"""Phase 0 regression tests."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api as phase0_api


def test_health():
    client = TestClient(phase0_api.app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_blender_previs_produces_artifact():
    client = TestClient(phase0_api.app)
    r = client.post("/render", json={"visual": "夏日祭", "shot_type": "全景", "characters": 1})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok", body.get("stderr")
    assert Path(body["artifact"]).exists()


@pytest.mark.parametrize("engine", ["BLENDER_WORKBENCH", "CYCLES"])
def test_blender_engines_available(engine):
    out = subprocess.run(
        ["blender", "-b", "--python", str(Path(__file__).resolve().parent / "blender_probe.py")],
        capture_output=True,
        text=True,
        env={**os.environ, "RENDER_ENGINE": engine},
    )
    assert out.returncode == 0, out.stderr[-1000:]
