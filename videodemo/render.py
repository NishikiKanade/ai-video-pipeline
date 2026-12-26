"""
videodemo：单机视频工作流最小可运行 demo（外部神经语音版）

流程：
  script.json (契约层)
    -> [1] edge-tts 外部神经语音逐句合成 -> probe 真实时长 -> timeline.json
    -> [2] 按真实时长用 PIL 确定性渲染逐帧
    -> [3] ffmpeg 拼接音轨 + 帧序列 -> H.264/AAC 成片

所有中间文件统一放在 _workspace 总文件夹：
  _workspace/
    audio/{scene_id}.mp3, narration.mp3
    frames/%05d.png
    timeline.json
    out/demo.mp4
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

import asyncio
import json
import math
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).parent
WORK = ROOT / "_workspace"          # 中间文件总文件夹
FRAMES = WORK / "frames"
AUDIO = WORK / "audio"
OUT = WORK / "out"
FFMPEG = Path(_paths.FFMPEG)
FFPROBE = Path(_paths.FFPROBE)
sys.path.insert(0, str(ROOT / "_deps"))   # edge-tts 本地依赖目录

W, H, FPS = 540, 960, 24
VOICE = "zh-CN-XiaoxiaoNeural"       # 外部神经语音：微软晓晓（女声）
FONT_CANDIDATES = _paths.FONT_CANDIDATES


# ---------- 字体与绘制 ----------

def load_font(size, bold=False):
    paths = FONT_CANDIDATES if not bold else list(reversed(FONT_CANDIDATES))
    for p in paths:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))


def draw_wrapped(draw, text, xy, font, fill, max_width, line_gap=12):
    x, y = xy
    lines, cur = [], ""
    for ch in text:
        test = cur + ch
        if draw.textlength(test, font=font) > max_width and cur:
            lines.append(cur)
            cur = ch
        else:
            cur = test
    if cur:
        lines.append(cur)
    line_h = font.size + line_gap
    total_h = len(lines) * line_h - line_gap
    top = y - total_h / 2
    for i, line in enumerate(lines):
        lw = draw.textlength(line, font=font)
        draw.text((x - lw / 2, top + i * line_h), line, font=font, fill=fill)


def render_vector_graph(frame, scene, t, duration):
    """确定性动画：节点呼吸 + 连线 + 环绕粒子 + 进度条（无随机、可复现）。"""
    d = ImageDraw.Draw(frame)
    accent = hex_rgb(scene["visual"]["accent"])
    cx, cy = W // 2, int(H * 0.44)

    bg_top = (12, 16, 32)
    bg_bot = (18, 22 + int(6 * math.sin(t * 0.5)), 44)
    for y in range(H):
        r = y / H
        c = tuple(int(bg_top[i] * (1 - r) + bg_bot[i] * r) for i in range(3))
        d.line([(0, y), (W, y)], fill=c)

    grid = 60
    off = int((t * 12) % grid)
    grid_color = (28, 32, 52)
    for x in range(-grid + off, W + grid, grid):
        d.line([(x, 0), (x, H)], fill=grid_color, width=1)
    for y in range(0, H, grid):
        d.line([(0, y), (W, y)], fill=grid_color, width=1)

    pulse = 1 + 0.12 * math.sin(t * 2.2)
    R = int(46 * pulse)
    d.ellipse([cx-R-14, cy-R-14, cx+R+14, cy+R+14], outline=accent, width=2)
    d.ellipse([cx-R, cy-R, cx+R, cy+R], fill=accent, outline=(255, 255, 255), width=2)
    f = load_font(30, bold=True)
    d.text((cx - d.textlength("语义", font=f)/2, cy - 18), "语义", font=f, fill=(255, 255, 255))

    words = ["搜索", "推荐", "图像", "语音", "文档", "代码"]
    count = len(words)
    for i in range(count):
        ang = (i / count) * 2 * math.pi + t * 0.35
        rad = 150 + 14 * math.sin(t * 1.6 + i)
        nx, ny = cx + int(rad * math.cos(ang)), cy + int(rad * math.sin(ang))
        d.line([(cx, cy), (nx, ny)], fill=accent, width=2)
        nr = 16
        d.ellipse([nx-nr, ny-nr, nx+nr, ny+nr], fill=(255, 255, 255), outline=accent, width=3)
        fw = load_font(16)
        d.text((nx - d.textlength(words[i], font=fw)/2, ny - 10), words[i], font=fw, fill=(20, 24, 40))

    p = max(0.0, min(1.0, t / duration)) if duration > 0 else 0
    bar_y = H - 58
    d.rounded_rectangle([40, bar_y, W-40, bar_y+8], radius=4, fill=(60, 66, 90))
    d.rounded_rectangle([40, bar_y, 40 + int((W-80) * p), bar_y+8], radius=4, fill=accent)


def render_scene_frames(scene, start_idx, duration):
    n_frames = max(1, int(round(duration * FPS)))
    for i in range(n_frames):
        t = i / FPS
        frame = Image.new("RGB", (W, H), (12, 16, 32))
        render_vector_graph(frame, scene, t, duration)
        d = ImageDraw.Draw(frame)

        f_title = load_font(22, bold=True)
        d.text((36, 40), "AI · 三分钟", font=f_title, fill=(180, 190, 220))

        f_sub = load_font(34, bold=True)
        draw_wrapped(d, scene["subtitle"], (W // 2, H - 150), f_sub,
                     (255, 255, 255), max_width=W - 80, line_gap=14)

        frame.save(FRAMES / f"{start_idx + i:05d}.png")
    return n_frames


# ---------- 步骤 1：外部神经语音合成 + 真实时长 ----------

def probe_duration(path):
    out = subprocess.run(
        [str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return round(float(out), 3)


async def _synth_all(scenes):
    import edge_tts
    for sc in scenes:
        out = AUDIO / f"{sc['id']}.mp3"
        await edge_tts.Communicate(sc["narration"], VOICE).save(str(out))
        print(f"  - {sc['id']}: {out.name} ({probe_duration(out)}s)")


def synth_and_timeline(script):
    """先合成语音，再用真实时长构建时间轴（文档铁律）。"""
    print("[1/3] 外部神经语音合成（edge-tts / " + VOICE + "）")
    try:
        asyncio.run(_synth_all(script["scenes"]))
    except Exception as e:
        print(f"[error] 外部语音合成失败：{e}")
        raise

    timeline = []
    for sc in script["scenes"]:
        mp3 = AUDIO / f"{sc['id']}.mp3"
        timeline.append({
            "id": sc["id"],
            "audio": str(mp3),
            "duration": probe_duration(mp3),   # 真实时长，不用 script 里的估值
            "subtitle": sc["subtitle"],
        })

    # 拼接所有语音为一条完整旁白轨
    list_file = AUDIO / "concat.txt"
    list_file.write_text(
        "".join(f"file '{t['audio']}'\n" for t in timeline), encoding="utf-8"
    )
    subprocess.run(
        [str(FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
         "-c", "copy", str(AUDIO / "narration.mp3")],
        check=True, capture_output=True,
    )

    total = round(sum(t["duration"] for t in timeline), 3)
    tl = {"voice": VOICE, "total_duration": total, "scenes": timeline}
    (WORK / "timeline.json").write_text(
        json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"  时间轴已按真实音频时长生成：总长 {total}s -> timeline.json")
    return tl


# ---------- 步骤 3：合成 ----------

def compose(tl):
    print("[3/3] ffmpeg 合成")
    cmd = [
        str(FFMPEG), "-y",
        "-framerate", str(FPS), "-i", str(FRAMES / "%05d.png"),
        "-i", str(AUDIO / "narration.mp3"),
        "-t", str(tl["total_duration"]),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", str(OUT / "demo.mp4"),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def main():
    for d in (WORK, FRAMES, AUDIO, OUT):
        d.mkdir(parents=True, exist_ok=True)
    for f in FRAMES.glob("*.png"):
        f.unlink()

    script = json.loads((ROOT / "script.json").read_text(encoding="utf-8"))

    tl = synth_and_timeline(script)

    print("[2/3] 按真实时长渲染帧")
    idx = 0
    for t in tl["scenes"]:
        scene = next(s for s in script["scenes"] if s["id"] == t["id"])
        n = render_scene_frames(scene, idx, t["duration"])
        idx += n
        print(f"  - {t['id']}: {n} 帧 ({t['duration']}s)")

    compose(tl)

    size = (OUT / "demo.mp4").stat().st_size / 1024 / 1024
    print(f"\n完成：{OUT / 'demo.mp4'}  ({size:.2f} MB, {idx} 帧, {tl['total_duration']}s)")
    print(f"外部语音：{VOICE}（edge-tts 神经语音，联网合成）")
    print(f"中间文件总文件夹：{WORK}")


if __name__ == "__main__":
    main()
