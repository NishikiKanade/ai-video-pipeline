"""本机软件资产层：Blender 无头渲染 3D 背景（带缓存/超时/降级）。

- Blender: D:\\blender\\blender.exe，Workbench 引擎无需 GPU，确定性 seed
- Krita: 仅 GUI，生成提示文件供人工打开，不阻塞流水线
- ffmpeg: 调色/锐化/暗角滤镜链（在 polish 节点使用）
"""

import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve()
for _p in (_ROOT, *_ROOT.parents):
    if (_p / "paths.py").exists():
        if str(_p) not in _sys.path:
            _sys.path.insert(0, str(_p))
        break
import paths as _paths

import subprocess
from pathlib import Path

from . import store
from .config import RUNS_DIR, W, H
from .scheduler import TOOL_LOCKS

ASSETS_DIR = Path(__file__).resolve().parent.parent / "_assets"
BLENDER = Path(_paths.BLENDER)
BLENDER_SCRIPT = ASSETS_DIR / "blender_bg.py"
KRITA = Path(_paths.KRITA_GUI) if _paths.KRITA_GUI else None


def blender_available():
    return BLENDER.exists() and BLENDER_SCRIPT.exists()


def gen_blender_bg(run_id, seed, cache):
    """同步生成 3D 背景 PNG。缓存 -> Blender 渲染 -> 失败降级返回 None。"""
    params = {"tool": "blender_bg", "seed": seed, "size": [W, H]}
    key = cache.make_key("blender_bg", params)
    cached = cache.get("blender_bg", params, suffix=".png", run_id=run_id)
    if cached is not None:
        out = RUNS_DIR / run_id / "assets" / f"bg_{key[:8]}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        if not out.exists():
            out.write_bytes(cached)
        store.emit(run_id, "gen_assets", "cache_hit", {"key": key, "type": "blender_bg"})
        return out

    if not blender_available():
        store.emit(run_id, "gen_assets", "failed", {"message": "Blender 不可用，降级为纯 2D"})
        return None

    out = RUNS_DIR / run_id / "assets" / f"bg_{key[:8]}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(BLENDER), "-b", "-noaudio", "-P", str(BLENDER_SCRIPT),
           "--", str(out), str(seed)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=90)
        if out.exists() and out.stat().st_size > 1000:
            cache.put("blender_bg", params, out.read_bytes(), suffix=".png", run_id=run_id)
            store.emit(run_id, "gen_assets", "completed", {"bg": str(out), "source": "blender"})
            return out
    except Exception as e:
        store.emit(run_id, "gen_assets", "failed",
                   {"message": "Blender 渲染失败，降级为纯 2D", "error": str(e)})
    return None


def make_krita_hint(run_id, bg_path):
    """Krita 只能 GUI 运行：生成提示清单，供人工打开精修。"""
    hint = RUNS_DIR / run_id / "assets" / "krita_open_me.txt"
    hint.parent.mkdir(parents=True, exist_ok=True)
    hint.write_text(
        "Krita 精修提示（本机 Krita 5.2.13，GUI 程序，需人工打开）\n"
        f"背景图: {bg_path}\n"
        "建议：滤镜 > 调整 > 色调曲线；图层混合模式 滤色/叠加；导出覆盖背景图即可被流水线采用。\n",
        encoding="utf-8")
    return hint
