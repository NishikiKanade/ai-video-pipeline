"""continuity — 多短片连贯拼接：尾帧锚定 + 前情提要 + 交叉溶解。

解决"每个小短片割裂"的问题：
  1. 提取上一片尾帧，作为下一片生成的首帧（锚帧续写，视觉连续）
  2. 基于前面剧本生成"前情提要"字幕卡（叙事连续）
  3. 交叉溶解转场拼接，成片更长更流畅

用法：
  # 连贯模式（会调用云端图生视频，花积分）
  python continuity.py --idea "一个夏日祭故事" --episodes 3

  # 本地验证模式：用已有片段拼接，不调用任何 API（不花钱）
  python continuity.py --local --clips clip1.mp4 clip2.mp4 ... --recaps "提要1" "提要2"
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

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "workspace"
CACHE = ROOT / "cache"
FFMPEG = _paths.FFMPEG
FFPROBE = _paths.FFPROBE
DELIVER = _paths.DELIVER
OUT = DELIVER / "成片" / "cloudflow" / "连续剧"
OUT.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(ROOT))
import cloud_pipeline as CP   # 复用上传/生成/预算守卫等能力


def extract_last_frames(video, out_dir, n=8):
    """提取视频最后 n 帧为 PNG（尾帧锚点）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    for f in out_dir.glob("*.png"):
        f.unlink()
    # 用 ffprobe 取总帧数，定位最后 n 帧
    r = subprocess.run([FFPROBE, "-v", "error", "-count_frames", "-select_streams", "v:0",
                        "-show_entries", "stream=nb_read_frames", "-of",
                        "default=noprint_wrappers=1:nokey=1", str(video)],
                       capture_output=True, text=True)
    try:
        total = int(r.stdout.strip())
    except Exception:
        total = 0
    start = max(0, total - n)
    subprocess.run([FFMPEG, "-y", "-i", str(video),
                    "-vf", f"select='gte(n\\,{start})'", "-vsync", "0",
                    str(out_dir / "tail_%03d.png")], check=True, capture_output=True)
    frames = sorted(out_dir.glob("tail_*.png"))
    # 返回最后一帧（用于图生视频首帧）
    return frames[-1] if frames else None


def recap_text(prev_scenes, ep_idx):
    """前情提要：本地生成（省积分），基于前几幕的旁白浓缩成一句。"""
    lines = [s.get("narration", "") for s in prev_scenes[-4:]]
    if not lines:
        return f"第{ep_idx}集之前的故事"
    core = lines[-1]
    return f"前情提要：{core[:30]}……而现在，故事继续。"


def write_recap_card(text, out_mp4, duration=2.0, font="Microsoft YaHei"):
    """生成"前情提要"字幕卡视频（本地，不花积分）。"""
    ass = out_mp4.with_suffix(".ass")
    safe = text.replace("\n", " ").replace("{", "").replace("}", "")
    ass.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 720\nPlayResY: 1280\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font},40,&H00FFFFFF,&H00000000,&H90000000,"
        "-1,0,0,0,100,100,0,0,3,2,0,2,20,20,640,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:00.00,0:00:{duration:.2f},Default,,0,0,0,,{safe}\n",
        encoding="utf-8")
    ap = str(ass).replace("\\", "/").replace(":", r"\\:")
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i",
                    f"color=c=0x101426:s=720x1280:d={duration}:r=24",
                    "-vf", f"ass={ap}", "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "21", "-pix_fmt", "yuv420p", str(out_mp4)],
                   check=True, capture_output=True)
    return out_mp4


def probe_duration(p):
    r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def concat_with_xfade(clips, out, xfade=0.6):
    """交叉溶解拼接多段视频（含字幕卡），输出更长成片。"""
    if not clips:
        return None
    if len(clips) == 1:
        shutil.copy2(clips[0], out)
        return out

    # 先统一规格（分辨率/帧率/像素格式），否则 concat/xfade 会失败
    norm = []
    for i, c in enumerate(clips):
        n = OUT / f"_norm_{i:02d}.mp4"
        subprocess.run([FFMPEG, "-y", "-i", str(c), "-vf", "scale=720:1280,fps=24",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                        "-pix_fmt", "yuv420p", "-an", str(n)],
                       check=True, capture_output=True)
        norm.append(n)

    # 逐级 xfade（每段与前一段溶解过渡）
    cmd = [FFMPEG, "-y"]
    for n in norm:
        cmd += ["-i", str(n)]
    filter_parts = []
    durations = [probe_duration(n) for n in norm]
    cur = "0:v"
    offset = 0.0
    for i in range(1, len(norm)):
        nxt = f"{i}:v"
        outlabel = f"v{i}"
        offset += durations[i - 1] - xfade
        filter_parts.append(
            f"[{cur}][{nxt}]xfade=transition=fade:duration={xfade}:"
            f"offset={offset:.3f}[{outlabel}]")
        cur = outlabel
    fc = ";".join(filter_parts)
    cmd += ["-filter_complex", fc, "-map", f"[{cur}]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)
    return out


def run_cloud(idea, episodes):
    """连贯模式：每集用上一集尾帧生成下一集（花积分）。"""
    CP.guard(f"连贯剧 {episodes} 集")
    script = CP.step_script(idea, episodes, False)
    clips = []
    for i, sc in enumerate(script["scenes"]):
        out = WORK / "video" / f"ep{i+1:02d}.mp4"
        anchor = None
        if i > 0 and clips:
            anchor = extract_last_frames(clips[-1], WORK / "anchors" / f"ep{i+1:02d}")
            CP.log("锚帧", f"第{i+1}集将用第{i}集尾帧作首帧")
        if anchor:
            url = CP.upload_asset(anchor, f"anchor_ep{i+1:02d}.png")
            params = {"duration": 4, "aspect_ratio": "9:16", "resolution": "720p"}
            if url:
                params["image"] = url
            ok, info = CP.generate("video", CP.motion_prompt(sc, script), out,
                                   params=params, timeout=600)
        else:
            ok, info = CP.generate("video", CP.motion_prompt(sc, script), out,
                                   params={"duration": 4, "aspect_ratio": "9:16",
                                           "resolution": "720p"}, timeout=600)
        CP.log("视频", f"第{i+1}集 {'OK' if ok else info}")
        if ok:
            clips.append(out)
    return clips, script


def run_local(clips, recaps):
    """本地验证模式：用已有片段 + 前情提要卡拼接（不花积分）。"""
    seq = []
    for i, c in enumerate(clips):
        if i > 0:
            recap = recaps[i - 1] if i - 1 < len(recaps) else f"前情提要：故事继续……"
            card = write_recap_card(recap, OUT / f"recap_{i:02d}.mp4")
            seq.append(card)
        seq.append(c)
    return seq


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--idea", default="一个夏日祭的二次元故事")
    ap.add_argument("--episodes", type=int, default=3)
    ap.add_argument("--local", action="store_true", help="本地验证模式（不花积分）")
    ap.add_argument("--clips", nargs="*", help="本地模式的输入片段")
    ap.add_argument("--recaps", nargs="*", help="本地模式的前情提要文案")
    args = ap.parse_args()

    if args.local:
        clips = [Path(c) for c in (args.clips or []) if Path(c).exists()]
        if len(clips) < 2:
            print("本地模式至少需要 2 个视频片段（--clips）")
            return
        seq = run_local(clips, args.recaps or [])
    else:
        clips, script = run_cloud(args.idea, args.episodes)
        seq = run_local(clips, [recap_text(script["scenes"][:i + 1], i + 1)
                                for i in range(len(clips) - 1)])

    out = OUT / "连续剧.mp4"
    concat_with_xfade(seq, out)
    shutil.copy2(out, OUT / "latest.mp4")
    print(f"\n连贯成片: {out} ({probe_duration(out):.1f}s, {len(seq)} 段)")


if __name__ == "__main__":
    main()
