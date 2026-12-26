#!/usr/bin/env python3
"""黄金集全量回归 + 耗时基线对比 + pytest 统计。

- 用 datasets/cases/ 全部 case 跑 core.evals.evaluate，记录每 case 耗时
- 与 docs/metrics/baseline.json 对比；首次生成或 --update-baseline 时更新基线
- 跑 `pytest -q tests/` 记录真实总数与通过数
- 落 docs/metrics/golden_regression.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.api import cache, db  # noqa: E402
from core.evals import evaluate, load_cases  # noqa: E402
from core.pipeline import Pipeline  # noqa: E402

METRICS = ROOT / "docs/metrics"
BASELINE = METRICS / "baseline.json"
OUT = METRICS / "golden_regression.json"


def timed_evaluate() -> dict:
    cases = load_cases(ROOT / "datasets/cases")
    p = Pipeline(db, cache)
    rows = []
    t_all = time.perf_counter()
    for case in cases:
        t0 = time.perf_counter()
        res = p.run(case["idea"], engine=case.get("engine", "BLENDER_WORKBENCH"),
                    shot_type=case.get("shot_type", "全景"),
                    characters=case.get("characters", 1),
                    lighting=case.get("lighting", "暖色灯笼光"), use_cache=False)
        dur = round((time.perf_counter() - t0) * 1000.0, 2)
        ok = res["status"] == "ok" and bool(res.get("video")) and Path(res["video"]).exists()
        rows.append({"id": case["id"], "idea": case["idea"], "passed": ok,
                     "duration_ms": dur, "run_id": res["run_id"],
                     "degraded": res["degraded"], "engine": res["engine"]})
    wall = round((time.perf_counter() - t_all) * 1000.0, 2)
    passed = sum(1 for r in rows if r["passed"])
    durs = sorted(r["duration_ms"] for r in rows)
    return {
        "total": len(rows), "passed": passed,
        "pass_rate": round(passed / max(1, len(rows)), 3),
        "wall_ms": wall,
        "duration_p50_ms": durs[len(durs) // 2] if durs else 0,
        "duration_max_ms": durs[-1] if durs else 0,
        "cases": rows,
        "eval_api_consistent": None,  # filled by caller
    }


def pytest_stats() -> dict:
    py = str(ROOT / ".venv/bin/python")
    if not Path(py).exists():
        py = "python3"
    proc = subprocess.run([py, "-m", "pytest", "-q", "tests/"], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=1800)
    out = (proc.stdout + "\n" + proc.stderr).strip()
    summary = out.splitlines()[-1] if out else ""
    # 解析 "17 passed in 1.23s" / "16 passed, 1 skipped in ..."
    import re
    passed = int(m.group(1)) if (m := re.search(r"(\d+)\s+passed", summary)) else 0
    failed = int(m.group(1)) if (m := re.search(r"(\d+)\s+failed", summary)) else 0
    skipped = int(m.group(1)) if (m := re.search(r"(\d+)\s+skipped", summary)) else 0
    errors = int(m.group(1)) if (m := re.search(r"(\d+)\s+error", summary)) else 0
    return {"exit_code": proc.returncode, "summary": summary,
            "collected": passed + failed + skipped + errors,
            "passed": passed, "failed": failed, "skipped": skipped, "errors": errors}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update-baseline", action="store_true")
    args = ap.parse_args()

    result = timed_evaluate()
    # 验证 core.evals.evaluate 口径与逐 case 计时一致
    cases = load_cases(ROOT / "datasets/cases")
    api_res = evaluate(Pipeline(db, cache), cases)
    result["eval_api_consistent"] = (
        api_res["total"] == result["total"] and api_res["passed"] == result["passed"]
    )
    result["pytest"] = pytest_stats()

    METRICS.mkdir(parents=True, exist_ok=True)
    baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None
    if baseline:
        delta = {
            "pass_rate_delta": round(result["pass_rate"] - baseline["pass_rate"], 3),
            "wall_ms_delta": round(result["wall_ms"] - baseline["wall_ms"], 2),
            "wall_ms_ratio": round(result["wall_ms"] / max(1.0, baseline["wall_ms"]), 3),
            "baseline_generated_at": baseline.get("generated_at"),
        }
    else:
        delta = {"baseline": "none", "note": "首次运行，已生成基线"}
    result["baseline_comparison"] = delta

    if baseline is None or args.update_baseline:
        BASELINE.write_text(json.dumps({
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "pass_rate": result["pass_rate"],
            "wall_ms": result["wall_ms"],
            "duration_p50_ms": result["duration_p50_ms"],
            "per_case_ms": {r["id"]: r["duration_ms"] for r in result["cases"]},
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    result["generated_at"] = datetime.now(timezone.utc).isoformat()
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
