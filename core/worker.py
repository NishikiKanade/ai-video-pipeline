"""Isolated worker/renderer process: consumes queued render jobs from Redis/PostgreSQL."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from .cache import Cache
from .db import Database
from .pipeline import OUT_DIR, Pipeline
from .telemetry import setup_tracing, span

setup_tracing(os.getenv("OTEL_SERVICE_NAME", "video-workbench-worker"))


def claim(cache: Cache, queue: str = "render:queue") -> dict | None:
    """Poll a capability-specific Redis queue via short-timeout BLPOP on a fresh connection."""
    import redis as _redis
    try:
        r = _redis.Redis.from_url(cache.redis_url, socket_connect_timeout=2.0, socket_timeout=10.0)
        item = r.blpop(queue, timeout=2)
        if not item:
            r.close()
            return None
        payload = json.loads(item[1])
        r.set(f"render:lock:{payload['run_id']}", "1", nx=True, ex=300)
        r.close()
        return payload
    except Exception as exc:
        print("claim error:", exc, flush=True)
        return None


def execute_job(payload: dict, pipeline: Pipeline, cache: Cache) -> dict:
    run_id = payload["run_id"]
    spec = payload["spec"]
    run = pipeline.db.get_run(run_id)
    if not run:
        pipeline.db.create_run(payload["idea"], payload["engine"], run_id=run_id)
    cached = cache.get_json(payload["cache_key"]) if payload.get("use_cache", True) else None
    if cached and Path(cached["artifact"]).exists() and Path(cached["video"]).exists():
        pipeline.db.add_event(run_id, "render", "ok", "cache_hit", str(cached["artifact"]), degraded=False)
        pipeline.db.add_event(run_id, "mux", "ok", "cache_hit", str(cached["video"]), degraded=False)
        run = pipeline.db.get_run(run_id)
        pipeline.db.cas_update(run_id, run["version"], status="ok", engine=cached["engine"], degraded="[]", trace_id=run_id)
        return {"run_id": run_id, "status": "ok", "cache_hit": True}

    spec_path = OUT_DIR / f"{run_id}.json"
    png_path = OUT_DIR / f"{run_id}.png"
    mp4_path = OUT_DIR / f"{run_id}.mp4"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

    ok, engine, degraded = pipeline._render_node(spec_path, png_path, payload["engine"])
    degraded_events = []
    if degraded:
        degraded_events.append(f"render_engine_fallback:{engine}")
    if not ok:
        placeholder = OUT_DIR / "placeholder.png"
        if not placeholder.exists():
            pipeline._run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                           "-i", "color=c=0x222831:s=540x960:d=1", "-frames:v", "1", str(placeholder)])
        png_path = placeholder
        degraded_events.append("static_placeholder")
    pipeline.db.add_event(run_id, "render", "ok" if ok else "degraded",
                          f"engine={engine}", str(png_path) if ok else None, degraded=degraded)

    proc = pipeline._run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1",
                          "-i", str(png_path), "-t", str(spec["duration_sec"]),
                          "-r", str(spec["fps"]), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4_path)])
    mux_ok = proc.returncode == 0 and mp4_path.exists()
    pipeline.db.add_event(run_id, "mux", "ok" if mux_ok else "failed",
                          "h264" if mux_ok else proc.stderr[-500:], str(mp4_path) if mux_ok else None,
                          degraded=not mux_ok)
    if mux_ok and ok:
        cache.set_json(payload["cache_key"], {"artifact": str(png_path), "video": str(mp4_path), "engine": engine}, ttl=86400)
    run = pipeline.db.get_run(run_id)
    if run:
        pipeline.db.cas_update(run_id, run["version"], status="ok" if mux_ok else "degraded",
                               engine=engine, degraded=json.dumps(degraded_events), trace_id=run_id)
    return {"run_id": run_id, "status": "ok" if mux_ok else "degraded", "video": str(mp4_path) if mux_ok else None}


def main() -> None:
    renderer_only = "--renderer-only" in sys.argv
    cache = Cache()
    db = Database()
    pipeline = Pipeline(db, cache)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    queue = os.getenv("WORKER_QUEUE", "render:queue" if renderer_only else "worker:queue")
    print(f"worker started renderer_only={renderer_only} queue={queue} db={db.backend} cache={cache.backend}", flush=True)
    while True:
        try:
            payload = claim(cache, queue)
            if payload:
                with span("worker.execute", {"run_id": payload["run_id"], "renderer_only": renderer_only, "queue": queue}):
                    res = execute_job(payload, pipeline, cache)
                    print("job done", res, flush=True)
            else:
                time.sleep(0.2)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            print("worker error:", exc, flush=True)
            time.sleep(1.0)


if __name__ == "__main__":
    main()
