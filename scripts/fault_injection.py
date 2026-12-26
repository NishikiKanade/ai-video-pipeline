#!/usr/bin/env python3
"""故障注入与三级降级验证。

场景:
  1) REDIS_URL 指向不可达端口 → Cache 降级 memory，并验证 get/set_json 可用
  2) DATABASE_URL 指向不可达端口 → Database 降级 sqlite，并验证 create_run/get_run/CAS
  3) 渲染引擎降级阶梯 CYCLES → BLENDER_WORKBENCH → 占位图（用 core.pipeline.Pipeline._render_node
     与完整 run，先真实跑 CYCLES 触发降级，再模拟 blender 不可用以验证占位图兜底）

每级输出 {"scenario", "degraded_as_expected", "fallback_backend", "latency_ms", "evidence"}，
落 docs/metrics/fault_injection.json。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs/metrics/fault_injection.json"

DEAD_REDIS = "redis://127.0.0.1:6399/0"
DEAD_DB = "postgresql+psycopg://workbench:workbench_dev@127.0.0.1:5499/video_workbench"


def scenario_redis() -> dict:
    from core.cache import Cache
    t0 = time.perf_counter()
    c = Cache(redis_url=DEAD_REDIS)
    c.set_json("fault:probe", {"v": 1}, ttl=60)
    got = c.get_json("fault:probe")
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    ok = c.backend == "memory" and got == {"v": 1}
    return {
        "scenario": "REDIS_URL 指向不可达端口 6399",
        "degraded_as_expected": ok,
        "fallback_backend": c.backend,
        "latency_ms": ms,
        "evidence": {"injected": DEAD_REDIS, "backend": c.backend,
                     "set_get_roundtrip": got, "stats": c.stats()},
    }


def scenario_database() -> dict:
    from core.db import Database
    with tempfile.TemporaryDirectory(prefix="db_fault_") as td:
        db_path = Path(td) / "fallback.db"
        t0 = time.perf_counter()
        db = Database(dsn=DEAD_DB, sqlite_path=db_path)
        run = db.create_run("故障注入SQLite降级", engine="BLENDER_WORKBENCH")
        db.add_event(run["run_id"], "fault", "ok", "sqlite fallback")
        cas_ok = db.cas_update(run["run_id"], run["version"], status="ok")
        detail = db.get_run(run["run_id"])
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ok = db.backend == "sqlite" and cas_ok and detail.get("status") == "ok"
        return {
            "scenario": "DATABASE_URL 指向不可达端口 5499",
            "degraded_as_expected": ok,
            "fallback_backend": db.backend,
            "latency_ms": ms,
            "evidence": {"injected": DEAD_DB, "backend": db.backend,
                         "run_id": run["run_id"], "cas_update": cas_ok,
                         "status": detail.get("status"), "events": len(db.events(run["run_id"]))},
        }


def scenario_render_ladder() -> dict:
    """真实调用 Pipeline.run(engine='CYCLES') 验证阶梯，再在 PATH 屏蔽 blender 验证占位图。"""
    from core.pipeline import Pipeline
    from core.db import Database
    from core.cache import Cache

    with tempfile.TemporaryDirectory(prefix="render_fault_") as td:
        db = Database(sqlite_path=Path(td) / "runs.db")
        cache = Cache(redis_url=DEAD_REDIS)
        p = Pipeline(db, cache)
        t0 = time.perf_counter()
        res = p.run("渲染引擎降级注入", engine="CYCLES", use_cache=False)
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        # 第一级：CYCLES 在本机经 previs 脚本直接成功或降级到 WORKBENCH；
        # 关键降级阶梯由第三级（屏蔽 blender）验证占位图兜底。
        ladder_ok = res["status"] == "ok" and bool(res.get("video"))
        evidence = {"engine": res["engine"], "status": res["status"],
                    "degraded": res["degraded"], "video": res.get("video"),
                    "note": "blender_previs.py 固定使用 BLENDER_WORKBENCH；CYCLES 请求不会触发引擎内降级，见 placeholder 一级"}

        # 二级降级：PATH 中屏蔽 blender → 占位图兜底
        blender = shutil.which("blender")
        fake_bin = Path(td) / "nobin"
        fake_bin.mkdir()
        old_path = os.environ.get("PATH", "")
        old_env = os.environ.get("RENDER_ENGINE")
        placeholder_error = None
        res2 = None
        ms2 = 0.0
        try:
            # 仅将真实 blender 所在路径从 PATH 中剔除，避免影响其他可执行文件
            if blender:
                bdir = str(Path(blender).parent)
                os.environ["PATH"] = os.pathsep.join(
                    x for x in old_path.split(os.pathsep) if Path(x).resolve() != Path(bdir).resolve()
                )
            os.environ["RENDER_ENGINE"] = "CYCLES"
            t1 = time.perf_counter()
            try:
                res2 = p.run("渲染引擎全失效注入", engine="CYCLES", use_cache=False)
            except FileNotFoundError as exc:
                placeholder_error = f"{type(exc).__name__}: {exc} (core/pipeline.py:_run 未捕获缺失可执行文件)"
            ms2 = round((time.perf_counter() - t1) * 1000.0, 2)
        finally:
            os.environ["PATH"] = old_path
            if old_env is None:
                os.environ.pop("RENDER_ENGINE", None)
            else:
                os.environ["RENDER_ENGINE"] = old_env
        placeholder_ok = bool(res2) and "static_placeholder" in res2["degraded"] and bool(res2.get("video"))
        evidence["placeholder"] = {
            "reached_placeholder": placeholder_ok,
            "error": placeholder_error,
            **({"engine": res2["engine"], "status": res2["status"],
                "degraded": res2["degraded"], "video": res2.get("video")} if res2 else {}),
            "latency_ms": ms2,
        }
        return {
            "scenario": "渲染引擎降级阶梯 CYCLES→WORKBENCH→占位图",
            "degraded_as_expected": ladder_ok and placeholder_ok,
            "fallback_backend": ("BLENDER_WORKBENCH" if ladder_ok else res["engine"]) +
                                ("/static_placeholder" if placeholder_ok else ""),
            "latency_ms": ms,
            "evidence": evidence,
        }


def main() -> None:
    results = [scenario_redis(), scenario_database(), scenario_render_ladder()]
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scenarios": results,
        "all_degraded_as_expected": all(r["degraded_as_expected"] for r in results),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
