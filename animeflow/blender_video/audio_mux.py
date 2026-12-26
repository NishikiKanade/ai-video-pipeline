"""audio_mux — Blender 渲染帧 → 配音/BGM/字幕烧录 → 成片。

在宿主机 Python 下运行（edge-tts 走 videodemo/_deps vendored 包）：
  .venv/bin/python audio_mux.py --frames /tmp/blender_frames_xx --out 成片路径 --run-id xxx
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

_ANIMEFLOW = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ANIMEFLOW))
sys.path.insert(0, str(_ANIMEFLOW.parent / "videodemo" / "_deps"))

import theme_story  # noqa: E402

FONT = _ANIMEFLOW / "assets" / "font.ttc"
VOICE = "zh-CN-XiaoxiaoNeural"


def esc_drawtext(s: str) -> str:
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\u2019").replace("%", "\\%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--run-id", default="manual")
    ap.add_argument("--idea", default="夏日烟花少女海边")
    args = ap.parse_args()

    ffmpeg = "ffmpeg"
    frames = Path(args.frames)
    scenes = theme_story.get_scenes(args.idea) or []
    total = sum(float(s["duration"]) for s in scenes)
    fps = 12
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    work = frames.parent / f"audio_{args.run_id}"
    work.mkdir(parents=True, exist_ok=True)

    # 1) 每幕旁白
    files = []
    for s in scenes:
        f = work / f"{s['id']}.mp3"
        if not f.exists():
            code = (f"import sys; sys.path.insert(0, {str(_ANIMEFLOW.parent / 'videodemo' / '_deps')!r}); "
                    f"import asyncio, edge_tts; "
                    f"asyncio.run(edge_tts.Communicate({s['narration']!r}, {VOICE!r}).save({str(f)!r}))")
            subprocess.run([sys.executable, "-c", code], check=True, capture_output=True)
        files.append(f)

    # 2) 拼接 + BGM
    concat = work / "concat.txt"
    concat.write_text("".join(f"file '{f}'\n" for f in files), encoding="utf-8")
    narr = work / "narration.mp3"
    subprocess.run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
                    "-c", "copy", str(narr)], check=True, capture_output=True)
    bgm = work / "bgm.wav"
    subprocess.run([ffmpeg, "-y",
                    "-f", "lavfi", "-i", f"sine=frequency=196:sample_rate=44100:duration={total:.2f}",
                    "-f", "lavfi", "-i", f"sine=frequency=392:sample_rate=44100:duration={total:.2f}",
                    "-filter_complex",
                    "[0:a]volume=0.04[a];[1:a]volume=0.02,tremolo=f=0.4:d=0.7[b];[a][b]amix=inputs=2",
                    "-c:a", "pcm_s16le", str(bgm)], check=True, capture_output=True)

    # 3) 字幕（按时间轴烧录）
    tl, t0 = [], 0.0
    for s in scenes:
        tl.append((s["subtitle"], t0, t0 + float(s["duration"])))
        t0 += float(s["duration"])
    filters = []
    for i, (sub, a, b) in enumerate(tl):
        filters.append(
            f"drawtext=fontfile={esc_drawtext(str(FONT))}:text='{esc_drawtext(sub)}':"
            f"fontsize=30:fontcolor=white:borderw=2:bordercolor=black@0.6:"
            f"x=(w-text_w)/2:y=h-120:enable='between(t,{a:.2f},{b:.2f})'")
    vf = ",".join(filters)

    # 4) 合成
    cmd = [ffmpeg, "-y", "-framerate", str(fps), "-i", str(frames / "%04d.png"),
           "-i", str(narr), "-i", str(bgm),
           "-filter_complex", f"[0:v]{vf}[v];[2:a]volume=0.35[bg];[1:a][bg]amix=inputs=2[a]",
           "-map", "[v]", "-map", "[a]", "-t", f"{total:.2f}",
           "-c:v", "libx264", "-preset", "medium", "-crf", "20",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
           str(out)]
    subprocess.run(cmd, check=True, capture_output=True)
    print(f"完成: {out}", flush=True)


if __name__ == "__main__":
    main()
