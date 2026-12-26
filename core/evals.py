"""Dataset-driven regression framework: fixed cases, scoring, baseline comparison."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .pipeline import Pipeline


def load_cases(directory: Path) -> list[dict[str, Any]]:
    cases = []
    for path in sorted(directory.glob("*.json")):
        cases.append(json.loads(path.read_text(encoding="utf-8")))
    return cases


def evaluate(pipeline: Pipeline, cases: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    for case in cases:
        res = pipeline.run(case["idea"], engine=case.get("engine", "BLENDER_WORKBENCH"),
                           shot_type=case.get("shot_type", "全景"), characters=case.get("characters", 1),
                           lighting=case.get("lighting", "暖色灯笼光"), use_cache=False)
        ok = res["status"] == "ok" and bool(res.get("video")) and Path(res["video"]).exists()
        rows.append({"id": case["id"], "idea": case["idea"], "passed": ok,
                     "run_id": res["run_id"], "degraded": res["degraded"], "engine": res["engine"]})
    passed = sum(1 for r in rows if r["passed"])
    return {"total": len(rows), "passed": passed, "pass_rate": round(passed / max(1, len(rows)), 3), "cases": rows}
