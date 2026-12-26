"""postfx — 后期制作框架（全部本地实现，零积分）。

包含三项剩余能力的框架：
1. 音效轨：环境音/音效素材库 + 四轨分层混音（对白/环境/音乐/音效）
2. 口型同步：动态漫级嘴部开合动画（基于音频音量包络，不追求逐帧精确）
3. 缩略图总表：批量产物拼图预览，人工快速筛废片

设计：框架先行，素材库可扩展；等有积分后可用云端音效/音乐模型替换本地合成。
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

import math
import subprocess
import wave
import struct
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "workspace"
OUT = WORK / "final"
AUDIO = WORK / "audio"
ASSETS = ROOT / "assets"          # 音效素材库
PREVIEW = ROOT / "previews"
for d in (OUT, AUDIO, ASSETS, PREVIEW):
    d.mkdir(parents=True, exist_ok=True)

FFMPEG = _paths.FFMPEG
FFPROBE = _paths.FFPROBE

# ---- 混音规范（来自上下文工程的 AUDIO_RULES）----
MIX_LEVELS = {"dialogue": 0.0, "ambient": -18.0, "music": -20.0, "sfx": -12.0}

# ---- 内置音效素材库：ffmpeg 程序化合成（无需下载素材，商用安全）----
SFX_LIBRARY = {
    "wind":  ("sine=frequency=90:sample_rate=22050", "lowpass=f=300,volume=0.15"),
    "rain":  ("anoisesrc=color=pink:sample_rate=22050", "highpass=f=1000,volume=0.08"),
    "heartbeat": ("sine=frequency=55:sample_rate=22050", "tremolo=f=2:d=0.9,volume=0.3"),
    "bell":  ("sine=frequency=880:sample_rate=22050", "tremolo=f=1:d=0.5,volume=0.12"),
    "footstep": ("anoisesrc=color=brown:sample_rate=22050", "lowpass=f=200,volume=0.2"),
}


def probe_dur(p):
    r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0


# ============ 1. 音效轨框架 ============

def synth_sfx(name, duration, out=None):
    """从素材库合成一段音效（本地，零成本）。"""
    if name not in SFX_LIBRARY:
        raise ValueError(f"未知音效 {name}，可选 {list(SFX_LIBRARY)}")
    src, filt = SFX_LIBRARY[name]
    out = out or (ASSETS / f"{name}_{duration:.0f}s.wav")
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", src, "-t", str(duration),
                    "-af", filt, "-c:a", "pcm_s16le", str(out)],
                   check=True, capture_output=True)
    return out


def mix_tracks(dialogue, music=None, ambient=None, sfx=None, out=None):
    """四轨分层混音：按 MIX_LEVELS 调整各轨音量后叠加。
    dialogue 必填；其余可选。"""
    out = out or OUT / "mixed_audio.m4a"
    inputs = ["-i", str(dialogue)]
    parts = ["[0:a]volume=1.0[d]"]
    labels = ["[d]"]
    idx = 1
    for track, level in (("music", MIX_LEVELS["music"]),
                         ("ambient", MIX_LEVELS["ambient"]),
                         ("sfx", MIX_LEVELS["sfx"])):
        f = {"music": music, "ambient": ambient, "sfx": sfx}[track]
        if f and Path(f).exists():
            inputs += ["-i", str(f)]
            db = level
            parts.append(f"[{idx}:a]volume={db/20:.3f}[{track[0]}]")
            labels.append(f"[{track[0]}]")
            idx += 1
    fc = ";".join(parts) + ";" + "".join(labels) + f"amix=inputs={len(labels)}[out]"
    subprocess.run([FFMPEG, "-y", *inputs, "-filter_complex", fc,
                    "-map", "[out]", "-c:a", "aac", "-b:a", "128k", str(out)],
                   check=True, capture_output=True)
    return out


def build_ambience(scenes, out=None):
    """按剧本情绪自动铺环境音框架：检测关键词选音效。"""
    out = out or AUDIO / "ambient.wav"
    total = 4.0 * len(scenes)
    # 默认风声底噪；检测到"雨"用雨声；检测到"心跳/紧张"用心跳
    text = " ".join(s.get("narration", "") + s.get("visual", "") for s in scenes)
    kind = "rain" if "雨" in text else ("heartbeat" if any(
        k in text for k in ("紧张", "心跳", "危险")) else "wind")
    return synth_sfx(kind, total, out)


# ============ 2. 口型同步框架 ============

def audio_envelope(audio, fps=12, out=None):
    """按音频音量包络生成嘴部开合序列（0~1），动态漫级近似。
    输出 JSON：{"fps":12,"frames":[0.2,0.8,...]}
    """
    out = out or AUDIO / "mouth_envelope.json"
    import json
    # 用 ffmpeg 的 astats 逐窗口提取 RMS（0.1s窗口 ≈ 10fps）
    r = subprocess.run([FFMPEG, "-y", "-i", str(audio), "-af",
                        f"astats=metadata=1:reset={int(44100/fps)},ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
                        "-f", "null", "-"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    vals = []
    for line in r.stderr.splitlines() + r.stdout.splitlines():
        if "=" in line and "RMS_level" in line:
            v = line.split("=")[-1].strip()
            try:
                db = float(v)
                # -60dB~0dB 映射到 0~1
                vals.append(max(0.0, min(1.0, (db + 60) / 60)))
            except Exception:
                pass
    if not vals:
        vals = [0.5] * max(1, int(probe_dur(audio) * fps))
    out.write_text(json.dumps({"fps": fps, "frames": vals}, ensure_ascii=False),
                   encoding="utf-8")
    return out


def apply_mouth_animation(image_path, envelope_path, out_dir):
    """用嘴部开合序列生成逐帧 PNG（动态漫级：嘴部区域轻微缩放）。
    框架实现：只处理嘴部矩形区域，其余画面不动。"""
    import json
    out_dir.mkdir(parents=True, exist_ok=True)
    env = json.loads(Path(envelope_path).read_text(encoding="utf-8"))
    im = Image.open(image_path).convert("RGB")
    w, h = im.size
    # 嘴部区域（面部中下方，经验位置；可按角色调整）
    mx, my, mw, mh = int(w*0.42), int(h*0.50), int(w*0.16), int(h*0.05)
    frames = []
    for i, open_amt in enumerate(env["frames"]):
        frame = im.copy()
        d = ImageDraw.Draw(frame)
        mouth_h = max(1, int(mh * (0.3 + open_amt * 1.4)))
        d.ellipse([mx, my, mx + mw, my + mouth_h],
                  fill=(140, 60, 70), outline=(60, 30, 35))
        p = out_dir / f"mouth_{i:04d}.png"
        frame.save(p)
        frames.append(p)
    return frames


# ============ 3. 缩略图总表 ============

def make_contact_sheet(images, out=None, cols=3, thumb=(240, 426), labels=None):
    """把多张分镜图拼成缩略图总表（人工快速筛废片）。"""
    out = out or PREVIEW / "contact_sheet.jpg"
    images = [Path(p) for p in images if Path(p).exists()]
    if not images:
        return None
    rows = math.ceil(len(images) / cols)
    sheet = Image.new("RGB", (cols * thumb[0], rows * (thumb[1] + 24)), (20, 20, 28))
    d = ImageDraw.Draw(sheet)
    for i, p in enumerate(images):
        im = Image.open(p).convert("RGB")
        im.thumbnail(thumb)
        x = (i % cols) * thumb[0] + (thumb[0] - im.width) // 2
        y = (i // cols) * (thumb[1] + 24)
        sheet.paste(im, (x, y))
        label = labels[i] if labels else p.stem
        d.text((x + 4, y + thumb[1] + 4), label[:24], fill=(220, 220, 230))
    sheet.save(out, quality=88)
    return out


def sheet_from_workspace(out=None):
    """对 workspace/image 下所有分镜图生成总表。"""
    imgs = sorted((WORK / "image").glob("*.png"))
    return make_contact_sheet(imgs, out)


if __name__ == "__main__":
    import json
    print("=== postfx 框架自检 ===")
    print("混音规范:", MIX_LEVELS)
    print("音效库:", list(SFX_LIBRARY))
    s = sheet_from_workspace()
    print("缩略图总表:", s if s else "无图片可拼")
