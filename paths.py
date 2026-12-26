"""Unified path and tool resolution layer for WSL / Docker / Windows interop.

All legacy Windows absolute paths and %USERPROFILE% expansions are resolved here.
Tool resolution order: env override -> PATH (shutil.which) -> /mnt Windows assets.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent
DELIVER = WORKSPACE / "视频产物"
ANIMEFLOW = WORKSPACE / "animeflow"
VIDEODEMO = WORKSPACE / "videodemo"
ANIMEFACTORY = WORKSPACE / "animefactory"
CLOUDFLOW = WORKSPACE / "cloudflow"
CACHE = ANIMEFACTORY / "workspace/cache"
EDGE_DEPS = VIDEODEMO / "_deps"
ASSETS = VIDEODEMO / "_assets"


def _which(override_env: str, *names: str, win_paths: tuple[str, ...] = (), required: bool = True) -> str:
    override = os.getenv(override_env)
    if override:
        return override
    for n in names:
        found = shutil.which(n)
        if found:
            return found
    for wp in win_paths:
        if Path(wp).exists():
            return wp
    if required:
        raise FileNotFoundError(f"tool not found: {override_env} / {names} / {win_paths}")
    return names[0] if names else ""


FFMPEG = _which("FFMPEG_BIN", "ffmpeg", win_paths=("/mnt/d/ffmpeg-9.0.2-essentials_build/bin/ffmpeg.exe",))
FFPROBE = _which("FFPROBE_BIN", "ffprobe", win_paths=("/mnt/d/ffmpeg-9.0.2-essentials_build/bin/ffprobe.exe",))
BLENDER = _which("BLENDER_BIN", "blender", win_paths=("/mnt/d/blender/blender.exe",), required=False)
KRITA_CLI = _which(
    "KRITA_CLI",
    "krita",
    win_paths=("/mnt/d/krita-cli-master/.venv/Scripts/krita.exe",),
    required=False,
)
KRITA_GUI = _which(
    "KRITA_GUI",
    win_paths=("/mnt/c/Program Files/Krita (x64)/bin/krita.exe",),
    required=False,
)
UPDREAM_EXE = _which(
    "UPDREAM_EXE",
    "updream",
    win_paths=("/mnt/c/Users/jkuil/bin/updream.exe",),
    required=False,
)
SOVITS_SCRIPT = ANIMEFLOW / "sovits_voice.py"


def _first_existing(candidates: list[str], default: str) -> str:
    return next((p for p in candidates if Path(p).exists()), default)


FONT = _first_existing(
    [
        str(ASSETS / "font.ttc"),
        str(ANIMEFLOW / "assets/font.ttc"),
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/mnt/c/Windows/Fonts/msyh.ttc",
    ],
    str(ASSETS / "font.ttc"),
)
FONT_CANDIDATES = [
    str(ASSETS / "font.ttc"),
    str(ANIMEFLOW / "assets/font.ttc"),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/mnt/c/Windows/Fonts/msyh.ttc",
    "/mnt/c/Windows/Fonts/msyhbd.ttc",
    "/mnt/c/Windows/Fonts/Deng.ttf",
]

UPDREAM_API_KEY = os.getenv("UPDREAM_API_KEY", "")


def env_with_api_key() -> dict[str, str]:
    """Return environment with UPDREAM_API_KEY from .env / os.environ (no powershell)."""
    env = os.environ.copy()
    if UPDREAM_API_KEY:
        env["UPDREAM_API_KEY"] = UPDREAM_API_KEY
    return env


def run_winexe(exe: str, *args: str, timeout: int = 600) -> subprocess.CompletedProcess:
    """Run a Windows exe via WSL interop with cwd on a Windows mount (avoids UNC warnings)."""
    return subprocess.run(
        [exe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd="/mnt/c" if Path("/mnt/c").exists() else None,
        timeout=timeout,
    )


def video_encoder() -> str:
    """Probe ffmpeg for AMD AMF hardware encoder; fall back to libx264 (CPU-only WSL/Docker)."""
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-encoders"],
                             capture_output=True, text=True, timeout=30).stdout
        return "h264_amf" if "h264_amf" in out else "libx264"
    except Exception:
        return "libx264"
