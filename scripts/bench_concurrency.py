#!/usr/bin/env python3
"""并发压测矩阵 + Idempotency-Key 幂等验证。

CLI:
  python scripts/bench_concurrency.py --base http://127.0.0.1:8091 --levels 1,5,10,20 --repeat 3

设计：
- 轻量端点组合 POST /api/runs（animeflow 后端实际启动渲染，受后端锁串行）
  与 GET /health + POST /rag/query（控制面轻负载）。可通过 --profile 选择。
- 每个 (concurrency, repeat) 批次记录吞吐/P50/P95/Pmax/错误率，落 docs/metrics/concurrency.json。
- 幂等验证：同 Idempotency-Key 并发 N 次 POST /api/runs，要求返回的 run_id 全相同。
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/metrics/concurrency.json"


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def _one(client: httpx.Client, profile: str, key: str | None = None,
         ep_idx: int = 0) -> tuple[bool, dict, float]:
    """单次请求；profile='mixed' 按 ep_idx 轮询 /health + /rag/query + /api/runs。"""
    t0 = time.perf_counter()
    try:
        effective = ["health", "rag", "runs"][ep_idx % 3] if profile == "mixed" else profile
        if effective == "control" or effective == "health":
            r = client.get("/health")
            ok = r.status_code == 200 and r.json().get("status") == "ok"
        elif effective == "rag":
            r = client.post("/rag/query", json={"query": "BGM 音量", "top_k": 3})
            ok = r.status_code == 200 and isinstance(r.json().get("results"), list)
        else:  # runs: 触发 animeflow 后端
            headers = {"Idempotency-Key": key} if key else {}
            r = client.post("/api/runs", json={"idea": "压测灯笼街", "backend": "animeflow"},
                            headers=headers)
            ok = r.status_code == 200 and bool(r.json().get("run_id"))
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        return ok, body, (time.perf_counter() - t0) * 1000.0
    except Exception as exc:  # noqa: BLE001
        return False, {"error": f"{type(exc).__name__}: {exc}"}, (time.perf_counter() - t0) * 1000.0


def run_batch(base: str, level: int, repeat: int, profile: str, timeout: float) -> dict:
    latencies: list[float] = []
    errors: list[dict] = []
    success = 0
    t0 = time.perf_counter()
    with httpx.Client(base_url=base, timeout=timeout) as client:
        for rep in range(repeat):
            with ThreadPoolExecutor(max_workers=level) as pool:
                futs = [pool.submit(_one, client, profile, None, rep * level + i)
                        for i in range(level)]
                for f in futs:
                    ok, body, ms = f.result()
                    latencies.append(ms)
                    if ok:
                        success += 1
                    else:
                        errors.append(body)
    wall = time.perf_counter() - t0
    total = level * repeat
    s = sorted(latencies)
    return {
        "concurrency": level,
        "requests": total,
        "success": success,
        "errors": len(errors),
        "error_rate": round(len(errors) / max(1, total), 4),
        "throughput_rps": round(total / wall, 3),
        "latency_p50_ms": round(_percentile(s, 0.50), 2),
        "latency_p95_ms": round(_percentile(s, 0.95), 2),
        "latency_max_ms": round(max(s), 2) if s else 0.0,
        "latency_mean_ms": round(statistics.mean(s), 2) if s else 0.0,
        "wall_sec": round(wall, 3),
        "error_samples": errors[:3],
    }


def check_idempotency(base: str, n: int, timeout: float) -> dict:
    """同 key 并发 N 次 POST /api/runs → run_id 必须全相同。"""
    key = "idem-" + uuid.uuid4().hex[:16]
    with httpx.Client(base_url=base, timeout=timeout) as client:
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=n) as pool:
            futs = [pool.submit(_one, client, "runs", key) for _ in range(n)]
            results = [f.result() for f in futs]
    wall = time.perf_counter() - t0
    run_ids = [body.get("run_id") for ok, body, _ in results if ok]
    ok_count = sum(1 for ok, _, _ in results if ok)
    distinct = sorted(set(run_ids))
    consistency = 1.0 if ok_count == n and len(distinct) == 1 else 0.0
    return {
        "key": key,
        "concurrent_requests": n,
        "success": ok_count,
        "distinct_run_ids": distinct,
        "idempotency_consistency": consistency,
        "latency_p95_ms": round(_percentile(sorted(ms for _, _, ms in results), 0.95), 2),
        "wall_sec": round(wall, 3),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8091")
    ap.add_argument("--levels", default="1,5,10,20")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--profile", default="mixed", choices=["runs", "control", "rag", "mixed"])
    ap.add_argument("--idem-n", type=int, default=10)
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--skip-idempotency", action="store_true")
    args = ap.parse_args()

    levels = [int(x) for x in args.levels.split(",") if x.strip()]
    matrix = [run_batch(args.base, lv, args.repeat, args.profile, args.timeout) for lv in levels]
    idem = None if args.skip_idempotency else check_idempotency(args.base, args.idem_n, args.timeout)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base": args.base,
        "profile": args.profile,
        "repeat": args.repeat,
        "matrix": matrix,
        "idempotency": idem,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
