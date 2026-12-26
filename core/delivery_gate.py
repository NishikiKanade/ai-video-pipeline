"""交付门禁（防跳步审计）：阶段产物齐备且质检通过才允许归档交付。

对齐 docs/DIRECTOR-SYSTEM-PROMPT.md 的门禁清单。所有创作型后端跑完后必须过门禁，
任何一项失败 → run 状态 degraded/failed，禁止归档。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from .backends import WORKSPACE


def _ffprobe_duration(path: Path) -> float | None:
    ff = shutil.which("ffprobe")
    if not ff or not path.exists():
        return None
    try:
        out = subprocess.run(
            [ff, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, timeout=30).stdout.strip()
        return float(out)
    except Exception:
        return None


def audit_animeflow() -> dict:
    root = WORKSPACE / "animeflow/_workspace"
    checks = []

    def chk(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    script_path = root / "01_script/script.json"
    n_scenes, expect = 0, 0.0
    ok_script = script_path.exists()
    if ok_script:
        try:
            data = json.loads(script_path.read_text(encoding="utf-8"))
            n_scenes = len(data.get("scenes", []))
            expect = sum(float(s.get("duration", 4.0)) for s in data.get("scenes", []))
        except Exception:
            ok_script = False
    chk("剧本契约存在且可解析", ok_script, str(script_path))
    chk("人设图存在", bool(list((root / "02_character").glob("*.png"))), "02_character/")
    sb = list((root / "03_storyboard").glob("*.png"))
    chk("分镜数量>=幕数", n_scenes > 0 and len(sb) >= n_scenes,
        f"storyboard={len(sb)} scenes={n_scenes}")
    ib = list((root / "05_inbetween").glob("*.png"))
    rd = list((root / "06_render").glob("*.png"))
    chk("补帧>0", len(ib) > 0, f"inbetween={len(ib)}")
    chk("渲染帧==补帧数", len(ib) > 0 and len(rd) == len(ib),
        f"render={len(rd)} inbetween={len(ib)}")
    final = root / "08_final/anime.mp4"
    dur = _ffprobe_duration(final)
    chk("成片存在且含时长", dur is not None, f"{dur:.1f}s" if dur else "missing")
    chk("成片时长≈剧本总时长", dur is not None and expect > 0 and
        abs(dur - expect) <= max(2.0, expect * 0.2), f"{dur:.1f}s vs {expect:.1f}s" if dur else "-")
    return {"passed": all(c["ok"] for c in checks), "checks": checks}


def audit_blender(frames_dir: Path, final: Path, expect_frames: int) -> dict:
    checks = []

    def chk(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    frames = list(frames_dir.glob("*.png")) if frames_dir.exists() else []
    chk("渲染帧数>=预期", len(frames) >= expect_frames and expect_frames > 0,
        f"frames={len(frames)} expect={expect_frames}")
    dur = _ffprobe_duration(final)
    chk("成片存在且含时长", dur is not None, f"{dur:.1f}s" if dur else "missing")
    chk("成片时长≈帧数/fps", dur is not None and expect_frames > 0 and
        abs(dur - expect_frames / 12.0) <= max(2.0, expect_frames / 12.0 * 0.2),
        f"{dur:.1f}s vs {expect_frames / 12.0:.1f}s" if dur else "-")
    return {"passed": all(c["ok"] for c in checks), "checks": checks}


def audit(backend_id: str, run_id: str = "", **kw) -> dict:
    if backend_id == "animeflow":
        return audit_animeflow()
    if backend_id == "blender3d":
        frames = Path(kw.get("frames_dir", f"/tmp/blender_frames_{run_id}"))
        final = Path(kw.get("final") or
                     WORKSPACE / "视频产物/成片/blender3d" / f"{run_id}.mp4")
        return audit_blender(frames, final, int(kw.get("expect_frames", 270)))
    # 未注册审计的后端：不阻塞交付
    return {"passed": True, "checks": [{"name": "无门禁定义", "ok": True, "detail": backend_id}]}
