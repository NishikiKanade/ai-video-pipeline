"""Industrial pipeline: script -> previs -> render -> mux with tracing, caching and degradation."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from .cache import Cache, content_key
from .db import Database, json_dumps, sha256_file
from .telemetry import current_trace_id, span

WORKSPACE = Path(os.environ.get("WORKBENCH_HOME", str(Path.home() / "work/ai-video-workbench")))
OUT_DIR = Path(os.environ.get("WORKBENCH_OUT", str(WORKSPACE / "phase0/out")))
PREVIS_SCRIPT = WORKSPACE / "cloudflow/blender_previs.py"
MAX_CONCURRENCY = int(os.getenv("WORKBENCH_MAX_CONCURRENCY", "2"))


class Pipeline:
    def __init__(self, db: Database | None = None, cache: Cache | None = None):
        self.db = db or Database()
        self.cache = cache or Cache()
        OUT_DIR.mkdir(parents=True, exist_ok=True)

    def _record(self, run_id: str, node: str, status: str, message: str = "",
                artifact: Path | None = None, duration_ms: int = 0, degraded: bool = False) -> None:
        self.db.add_event(
            run_id, node, status, message,
            artifact_path=str(artifact) if artifact else None,
            artifact_sha256=sha256_file(artifact) if artifact and artifact.exists() else None,
            duration_ms=duration_ms, degraded=degraded,
        )

    def _run(self, cmd: list[str], env: dict[str, str] | None = None, timeout: int = 600) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                                  env={**os.environ, **(env or {})})
        except (FileNotFoundError, OSError) as exc:
            # 生产降级：工具缺失不得让引擎阶梯崩溃，交给上层降级到占位图
            return subprocess.CompletedProcess(cmd, 127, "", f"executable unavailable: {exc}")

    def _script_node(self, idea: str, shot_type: str, characters: int, lighting: str) -> dict[str, Any]:
        # Deterministic contract-layer script (LLM adapter plugs in here in later phases).
        return {
            "visual": idea,
            "shot_type": shot_type,
            "characters": max(1, min(5, int(characters))),
            "lighting": lighting,
            "camera_move": "缓慢推近",
            "duration_sec": 2,
            "fps": 12,
            "prompt_version": "v1",
        }

    def _render_node(self, spec_path: Path, out_path: Path, engine: str) -> tuple[bool, str, bool]:
        """Try engine ladder; returns (ok, actual_engine, degraded)."""
        ladder = [engine]
        if engine != "BLENDER_WORKBENCH":
            ladder.append("BLENDER_WORKBENCH")
        if "BLENDER_WORKBENCH" not in ladder:
            ladder.append("BLENDER_WORKBENCH")
        for candidate in ladder:
            proc = self._run(
                ["blender", "-b", "--python", str(PREVIS_SCRIPT), "--", str(spec_path), str(out_path)],
                env={"RENDER_ENGINE": candidate}, timeout=300,
            )
            if proc.returncode == 0 and out_path.exists():
                return True, candidate, candidate != engine
        return False, "none", True

    def run(self, idea: str, engine: str = "BLENDER_WORKBENCH", shot_type: str = "全景",
            characters: int = 1, lighting: str = "暖色灯笼光", use_cache: bool = True) -> dict[str, Any]:
        run = self.db.create_run(idea, engine)
        run_id = run["run_id"]
        degraded_events: list[str] = []
        with span("pipeline.run", {"run_id": run_id, "idea": idea, "engine": engine}) as root:
            root.set_attribute("trace_id", current_trace_id())
            self.db.cas_update(run_id, run["version"], trace_id=current_trace_id())

            # 1. script
            t0 = time.time()
            with span("node.script", {"run_id": run_id}):
                spec = self._script_node(idea, shot_type, characters, lighting)
                self._record(run_id, "script", "ok", "contract_spec", duration_ms=int((time.time() - t0) * 1000))

            key = content_key("render", {"spec": spec, "engine": engine})
            cached = self.cache.get_json(key) if use_cache else None
            if cached:
                with span("node.render", {"run_id": run_id, "cache.hit": True}):
                    out_path = Path(cached["artifact"])
                    if out_path.exists():
                        degraded_events.append("cache_hit")
                        self._record(run_id, "render", "ok", "cache_hit", out_path, 0, degraded=False)
                        self._record(run_id, "mux", "cache_hit", "reused", Path(cached["video"]), 0)
                        return {"run_id": run_id, "status": "ok", "artifact": str(out_path),
                                "video": cached["video"], "engine": cached["engine"],
                                "degraded": degraded_events, "trace_id": current_trace_id()}

            spec_path = OUT_DIR / f"{run_id}.json"
            png_path = OUT_DIR / f"{run_id}.png"
            mp4_path = OUT_DIR / f"{run_id}.mp4"
            spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

            # 2. previs / render with degradation ladder
            t0 = time.time()
            with span("node.render", {"run_id": run_id, "engine": engine}):
                ok, actual, degraded = self._render_node(spec_path, png_path, engine)
                self._record(run_id, "render", "ok" if ok else "failed",
                             f"engine={actual}", png_path if ok else None,
                             int((time.time() - t0) * 1000), degraded)
                if degraded:
                    degraded_events.append(f"render_engine_fallback:{actual}")
                if not ok:
                    # last resort: static placeholder frame
                    placeholder = OUT_DIR / "placeholder.png"
                    if not placeholder.exists():
                        self._run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                                   "-i", "color=c=0x222831:s=540x960:d=1", "-frames:v", "1", str(placeholder)])
                    png_path = placeholder
                    degraded_events.append("static_placeholder")
                    self._record(run_id, "render", "degraded", "static_placeholder", png_path, 0, True)

            # 3. mux
            t0 = time.time()
            with span("node.mux", {"run_id": run_id}):
                fps = spec["fps"]
                duration = spec["duration_sec"]
                proc = self._run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1",
                                  "-i", str(png_path), "-t", str(duration), "-r", str(fps),
                                  "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4_path)])
                mux_ok = proc.returncode == 0 and mp4_path.exists()
                self._record(run_id, "mux", "ok" if mux_ok else "failed",
                             proc.stderr[-500:] if not mux_ok else "h264",
                             mp4_path if mux_ok else None, int((time.time() - t0) * 1000), not mux_ok)
                if not mux_ok:
                    degraded_events.append("mux_failed")

            recipe = {"spec": spec, "engine": actual, "degraded": degraded_events}
            self.db.cas_update(run_id, self.db.get_run(run_id)["version"],
                               status="ok" if mux_ok else "degraded",
                               engine=actual, degraded=json_dumps(degraded_events),
                               recipe_json=json_dumps(recipe))
            if mux_ok:
                self.cache.set_json(key, {"artifact": str(png_path), "video": str(mp4_path), "engine": actual}, ttl=86400)
            return {"run_id": run_id, "status": "ok" if mux_ok else "degraded",
                    "artifact": str(png_path), "video": str(mp4_path) if mux_ok else None,
                    "engine": actual, "degraded": degraded_events, "trace_id": current_trace_id()}
