"""Unified backend adapters: wrap the four legacy pipelines as selectable backends.

Design: each legacy project (animeflow / cloudflow-local / videodemo-vflow /
cloud-updream) runs as a SUBPROCESS in its own directory. Its stdout stage logs
("[1/7 剧本] ... (1ms)") are parsed live and converted into run_events, so the
web UI can show per-stage status without touching the pipelines' internals.
Subprocess isolation also avoids module-name collisions (config.py, store.py…).
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

WORKSPACE = Path(__file__).resolve().parents[1]
VENV_PY = str(WORKSPACE / ".venv/bin/python")
if not Path(VENV_PY).exists():
    VENV_PY = "python3"

Emit = Callable[..., None]  # emit(node, status, message="", duration_ms=0, degraded=False)


@dataclass
class Backend:
    id: str
    name: str
    desc: str
    stages: list[tuple[str, str]]  # (id, 中文label)
    cwd: Path
    argv: Callable[[str, str], list[str]]  # (idea, run_id) -> command
    timeout: int = 600
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    enabled_check: Callable[[], tuple[bool, str]] | None = None

    def availability(self) -> tuple[bool, str]:
        if self.enabled_check:
            return self.enabled_check()
        return True, ""


# ---------------- parsers ----------------

class AnimeflowParser:
    """[1/7 剧本] xxx (1ms) / 完成: path | 总耗时 22.0s"""
    NAME2ID = {"剧本": "script", "人设": "character", "分镜": "storyboard",
               "关键帧": "keyframe", "补帧": "inbetween", "上色打光": "render",
               "音频": "audio", "合成": "compose"}
    RE = re.compile(r"^\[(\d+/\d+\s+\S+)\]\s*(.*?)(?:\s*\((\d+)ms\))?$")

    def __init__(self):
        self.current: str | None = None
        self.t0 = 0.0
        self.artifact: str | None = None

    def feed(self, line: str, emit: Emit) -> None:
        m = re.match(r"^完成:\s*(.+?)\s*\|", line) or re.match(r"^完成:\s*(.+)$", line)
        if m:
            self.artifact = m.group(1).strip()
            return
        m = self.RE.match(line)
        if not m:
            return
        raw, msg, ms = m.group(1), m.group(2), int(m.group(3) or 0)
        label = raw.split(" ", 1)[-1]
        sid = self.NAME2ID.get(label, raw)
        self._close(emit, ms)
        self.current = sid
        self.t0 = time.time()
        emit(sid, "running", msg)

    def _close(self, emit: Emit, ms: int = 0) -> None:
        if self.current:
            dur = ms or int((time.time() - self.t0) * 1000)
            emit(self.current, "ok", "", dur)
        self.current = None

    def finish(self, emit: Emit) -> str | None:
        self._close(emit)
        return self.artifact


class CloudflowParser:
    """[1 规划] ... / [6 合成] 交付 -> path / 完成: path（同名阶段可能连续多行）"""
    NAME2ID = {"规划": "plan", "白模": "previs", "线稿": "lineart",
               "着色": "color", "补帧": "inbetween", "合成": "compose"}
    RE = re.compile(r"^\[(\d+)\s+([^\]]+)\]\s*(.*)$")

    def __init__(self):
        self.current: str | None = None
        self.t0 = 0.0
        self.seen_ms: dict[str, int] = {}
        self.artifact: str | None = None

    def feed(self, line: str, emit: Emit) -> None:
        m = re.match(r"^完成:\s*(.+)$", line)
        if m:
            self.artifact = m.group(1).strip()
            return
        m = re.match(r".*交付\s*->\s*(\S+)", line)
        if m and not self.artifact:
            self.artifact = m.group(1).strip()
        m = self.RE.match(line)
        if not m:
            return
        label, msg = m.group(2).strip(), m.group(3).strip()
        sid = self.NAME2ID.get(label, label)
        if sid == self.current:
            emit(sid, "log", msg)  # 同一阶段多行输出（如白模逐幕）
            return
        if self.current:
            emit(self.current, "ok", "", int((time.time() - self.t0) * 1000))
        self.current = sid
        self.t0 = time.time()
        emit(sid, "running", msg)

    def finish(self, emit: Emit) -> str | None:
        if self.current:
            emit(self.current, "ok", "", int((time.time() - self.t0) * 1000))
            self.current = None
        return self.artifact


class VflowParser:
    """run_id=xxx DAG层数=7 / OUTPUT: path（平台版自身有 SQLite 事件库，这里取粗粒度）"""

    def __init__(self):
        self.artifact: str | None = None

    def feed(self, line: str, emit: Emit) -> None:
        m = re.match(r"^OUTPUT:\s*(.+)$", line)
        if m:
            self.artifact = m.group(1).strip()
        elif "DAG层数" in line:
            emit("submit", "running", line)

    def finish(self, emit: Emit) -> str | None:
        return self.artifact


class BlenderParser:
    """[blender3d] 1/3 渲染... / 完成: path（blender3d 后端三阶段）"""
    STEP2NODE = {"1": "render", "2": "compose", "3": "delivery"}

    def __init__(self):
        self.current: str | None = None
        self.t0 = 0.0
        self.artifact: str | None = None

    def feed(self, line: str, emit: Emit) -> None:
        m = re.match(r"^完成:\s*(.+)$", line)
        if m:
            self.artifact = m.group(1).strip()
            return
        m = re.match(r"^\[blender3d\]\s+(\d)/3\s+(.*)$", line)
        if m:
            if self.current:
                emit(self.current, "ok", "", int((time.time() - self.t0) * 1000))
            self.current = self.STEP2NODE.get(m.group(1), m.group(1))
            self.t0 = time.time()
            emit(self.current, "running", m.group(2))

    def finish(self, emit: Emit) -> str | None:
        if self.current:
            emit(self.current, "ok", "", int((time.time() - self.t0) * 1000))
            self.current = None
        return self.artifact


def _cloud_check() -> tuple[bool, str]:
    enabled = os.environ.get("UPDREAM_ENABLED", "0") == "1"
    if enabled:
        return True, ""
    return False, "云端未启用（UPDREAM_API 未续费）。续费后把 .env 中 UPDREAM_ENABLED 改为 1 即可解锁"


BACKENDS: list[Backend] = [
    Backend(
        id="animeflow", name="二次元流水线（推荐）",
        desc="8 步全本地：模板剧本→Pillow人设/分镜/关键帧→补帧→上色打光→edge-tts配音+BGM→ffmpeg合成。带音频，约 22s。",
        stages=[("script", "剧本"), ("character", "人设"), ("storyboard", "分镜"),
                ("keyframe", "关键帧"), ("inbetween", "补帧"), ("render", "上色打光"),
                ("audio", "音频"), ("compose", "合成")],
        cwd=WORKSPACE / "animeflow",
        argv=lambda idea, run_id: [VENV_PY, "anime_pipeline.py", idea],
        timeout=300,
    ),
    Backend(
        id="cloudflow-local", name="白模+Krita 线稿（零积分）",
        desc="Blender 白模预演→Krita(interop)/PIL 线稿→风格锚着色→推镜补帧→ffmpeg 合成。无声，交付到 视频产物/成片/。",
        stages=[("plan", "规划"), ("previs", "白模"), ("lineart", "线稿"),
                ("color", "着色"), ("inbetween", "补帧"), ("compose", "合成")],
        cwd=WORKSPACE / "cloudflow",
        argv=lambda idea, run_id: [VENV_PY, "local_pipeline.py"],
        timeout=420,
    ),
    Backend(
        id="videodemo-vflow", name="平台版 DAG（Blender 背景）",
        desc="vflow 平台：脚本契约门禁→Blender 3D 背景→逐帧渲染→edge-tts→时间轴合成→ffmpeg 调色水印。事件溯源/Kahn 调度。",
        stages=[("submit", "提交"), ("pipeline", "流水线"), ("mux", "输出")],
        cwd=WORKSPACE / "videodemo",
        argv=lambda idea, run_id: [VENV_PY, "-m", "vflow.cli", "submit", "--idea", idea],
        timeout=600,
    ),
    Backend(
        id="cloud-updream", name="云端 AI（未续费时锁定）",
        desc="deepseek 剧本→qwen-image 生图→图生视频→云端配音→ffmpeg 合成。需 UPDREAM_API_KEY 且已续费。",
        stages=[("script", "剧本"), ("image", "生图"), ("video", "生视频"),
                ("audio", "配音"), ("compose", "合成")],
        cwd=WORKSPACE / "animefactory",
        argv=lambda idea, run_id: [],  # 由 Java 控制平面驱动，UI 仅展示可用性
        enabled_check=_cloud_check,
    ),
    Backend(
        id="blender3d", name="Blender 三维（Cycles 品质档）",
        desc="Blender 4.5 无头渲染：三维海面/栈桥/少女剪影/烟花粒子/相机关键帧，Cycles 24spp+降噪，"
             "配音字幕合成走交付门禁。单支约 75 分钟。",
        stages=[("render", "渲染"), ("compose", "配音合成"), ("delivery", "交付")],
        cwd=WORKSPACE / "animeflow",
        argv=lambda idea, run_id: ["bash", "blender_video/full_pipeline.sh", run_id, idea],
        timeout=7200,
        enabled_check=lambda: (
            Path("/usr/local/bin/blender").exists(),
            "" if Path("/usr/local/bin/blender").exists() else "需要宿主机 blender 4.5（容器内未装）"),
    ),
]

BACKEND_MAP = {b.id: b for b in BACKENDS}


def backend_catalog() -> list[dict[str, Any]]:
    out = []
    for b in BACKENDS:
        ok, reason = b.availability()
        out.append({"id": b.id, "name": b.name, "desc": b.desc,
                    "stages": [{"id": s, "label": l} for s, l in b.stages],
                    "available": ok, "reason": reason})
    return out


def run_backend(backend_id: str, run_id: str, idea: str, emit: Emit) -> dict[str, Any]:
    """Execute a backend subprocess, streaming parsed stage events. Thread-blocking."""
    b = BACKEND_MAP[backend_id]
    ok, reason = b.availability()
    if not ok:
        emit("backend", "failed", reason, degraded=True)
        return {"ok": False, "artifact": None, "message": reason}
    if not b.argv(idea, run_id):
        emit("backend", "failed", "该后端由 animefactory Java 控制平面驱动，请用 ./animefactory/build.sh && java 启动", degraded=True)
        return {"ok": False, "artifact": None, "message": "cloud backend requires java control plane"}

    with b.lock:  # 各项目工作区为固定目录，同后端串行
        emit("backend", "running", f"{b.name} 启动")
        tail: deque[str] = deque(maxlen=50)
        parser_cls = {"animeflow": AnimeflowParser, "cloudflow-local": CloudflowParser,
                      "videodemo-vflow": VflowParser, "blender3d": BlenderParser}[backend_id]
        parser = parser_cls()
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        t0 = time.time()
        try:
            proc = subprocess.Popen(
                b.argv(idea, run_id), cwd=str(b.cwd), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", bufsize=1, env=env)
        except Exception as exc:
            emit("backend", "failed", f"启动失败: {exc}", degraded=True)
            return {"ok": False, "artifact": None, "message": str(exc)}

        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            tail.append(line)
            try:
                parser.feed(line, emit)
            except Exception:
                pass  # 解析失败不影响流水线
        proc.wait(timeout=60)
        artifact = parser.finish(emit)
        dur = int((time.time() - t0) * 1000)

        if proc.returncode == 0 and artifact and Path(artifact).exists():
            emit("final", "ok", f"成片 {Path(artifact).name}", dur, artifact=artifact)
            return {"ok": True, "artifact": artifact, "message": "ok"}
        msg = " / ".join(list(tail)[-3:]) or f"exit={proc.returncode}"
        emit("final", "failed", msg[-500:], dur,
             degraded=proc.returncode == 0)
        return {"ok": False, "artifact": artifact, "message": msg[-500:]}
