"""内容级副产品检测（帧 / 音频 / 视频 / 联合审计）。

与 core/delivery_gate.py（阶段产物齐备性门禁）互补：本模块检查**内容本身**
是否黑帧、纯色帧、过暗帧、长静音、缺流或分辨率/码率异常。
阈值统一来自 core.prod_config.CFG，便于灰度与回归对比。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .prod_config import CFG


def _ffprobe_json(path: Path, timeout: int = 30) -> dict[str, Any]:
    ff = shutil.which("ffprobe")
    if not ff:
        raise RuntimeError("ffprobe not found")
    out = subprocess.run(
        [ff, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=timeout,
    )
    if out.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {out.stderr.strip()[:300]}")
    return json.loads(out.stdout)


def _ffmpeg_silence(path: Path, noise_db: str = "-35dB", min_silence: float = 0.2,
                    timeout: int = 60) -> float:
    """用 ffmpeg silencedetect 量化静音时长比例（返回 0..1）。"""
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg not found")
    out = subprocess.run(
        [ff, "-hide_banner", "-nostats", "-i", str(path), "-af",
         f"silencedetect=noise={noise_db}:d={min_silence}", "-f", "null", "-"],
        capture_output=True, text=True, timeout=timeout,
    )
    starts: list[float] = []
    ends: list[float] = []
    for line in out.stderr.splitlines():
        if "silence_start:" in line:
            try:
                starts.append(float(line.split("silence_start:", 1)[1].strip().split()[0]))
            except ValueError:
                pass
        elif "silence_end:" in line:
            try:
                ends.append(float(line.split("silence_end:", 1)[1].strip().split()[0]))
            except ValueError:
                pass
    # 配对区间（防止尾部未闭合或噪声误报）
    total = 0.0
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else (starts[i + 1] if i + 1 < len(starts) else None)
        if e is not None and e > s:
            total += e - s
    return total


def check_frame(image_path: str | Path) -> dict:
    """返回 {"ok", "brightness", "color_std", "black_ratio", "reason"}。

    brightness: 全图灰度均值（0..255）；color_std: RGB 三通道标准差均值；
    black_ratio: 亮度 ≤ 8 的像素占比。阈值来自 CFG.min_frame_brightness /
    CFG.min_frame_color_std。
    """
    p = Path(image_path)
    result = {"ok": False, "brightness": 0.0, "color_std": 0.0,
              "black_ratio": 1.0, "reason": ""}
    if not p.is_file():
        result["reason"] = f"frame missing: {p}"
        return result
    try:
        with Image.open(p) as im:
            rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
    except Exception as exc:  # noqa: BLE001
        result["reason"] = f"frame decode failed: {exc}"
        return result
    gray = rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    brightness = float(gray.mean())
    color_std = float(rgb.std(axis=(0, 1)).mean())
    black_ratio = float((gray <= 8.0).mean())
    result.update(brightness=round(brightness, 3), color_std=round(color_std, 3),
                  black_ratio=round(black_ratio, 4))
    reasons = []
    if brightness < CFG.min_frame_brightness or black_ratio >= 0.98:
        reasons.append(f"black_or_too_dark(brightness={brightness:.2f}<{CFG.min_frame_brightness}, black_ratio={black_ratio:.3f})")
    if color_std < CFG.min_frame_color_std:
        reasons.append(f"flat_color(color_std={color_std:.2f}<{CFG.min_frame_color_std})")
    result["ok"] = not reasons
    result["reason"] = "; ".join(reasons) if reasons else "ok"
    return result


def check_audio(audio_path: str | Path) -> dict:
    """用 ffprobe/ffmpeg 判静音率/时长/采样率；返回 {"ok", "duration", "silence_ratio", "reason"}。"""
    p = Path(audio_path)
    result = {"ok": False, "duration": 0.0, "silence_ratio": 1.0,
              "sample_rate": None, "reason": ""}
    if not p.is_file():
        result["reason"] = f"audio missing: {p}"
        return result
    try:
        info = _ffprobe_json(p)
    except Exception as exc:  # noqa: BLE001
        result["reason"] = str(exc)
        return result
    audio_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if not audio_streams:
        result["reason"] = "no audio stream"
        return result
    duration = float(info.get("format", {}).get("duration") or audio_streams[0].get("duration") or 0.0)
    sample_rate = audio_streams[0].get("sample_rate")
    result["duration"] = round(duration, 3)
    result["sample_rate"] = int(sample_rate) if sample_rate else None
    try:
        sil = _ffmpeg_silence(p)
        ratio = round(min(1.0, sil / duration), 4) if duration > 0 else 1.0
    except Exception as exc:  # noqa: BLE001
        result["reason"] = f"silencedetect failed: {exc}"
        return result
    result["silence_ratio"] = ratio
    if duration <= 0:
        result["reason"] = "zero audio duration"
    elif ratio > CFG.max_silence_ratio:
        result["reason"] = f"excessive_silence({ratio:.3f}>{CFG.max_silence_ratio})"
    else:
        result["reason"] = "ok"
    result["ok"] = result["reason"] == "ok"
    return result


def check_video(video_path: str | Path) -> dict:
    """ffprobe 校验时长/音视频流/分辨率/码率；返回
    {"ok", "duration", "width", "height", "video_codec", "audio_codec", "reason"}。
    """
    p = Path(video_path)
    result = {"ok": False, "duration": 0.0, "width": 0, "height": 0,
              "video_codec": None, "audio_codec": None, "bit_rate": 0, "reason": ""}
    if not p.is_file():
        result["reason"] = f"video missing: {p}"
        return result
    try:
        info = _ffprobe_json(p)
    except Exception as exc:  # noqa: BLE001
        result["reason"] = str(exc)
        return result
    fmt = info.get("format", {})
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float(fmt.get("duration") or (v or {}).get("duration") or 0.0)
    br = int(fmt.get("bit_rate") or (v or {}).get("bit_rate") or 0)
    result.update(
        duration=round(duration, 3),
        width=int(v.get("width") or 0) if v else 0,
        height=int(v.get("height") or 0) if v else 0,
        video_codec=v.get("codec_name") if v else None,
        audio_codec=a.get("codec_name") if a else None,
        bit_rate=br,
    )
    reasons = []
    if v is None:
        reasons.append("no video stream")
    if a is None:
        reasons.append("no audio stream")
    if duration <= 0:
        reasons.append("zero duration")
    if result["width"] < 64 or result["height"] < 64:
        reasons.append(f"invalid resolution({result['width']}x{result['height']})")
    if br <= 0:
        reasons.append("unknown/zero bitrate")
    result["ok"] = not reasons
    result["reason"] = "; ".join(reasons) if reasons else "ok"
    return result


def _extract_frames(video: Path, count: int, out_dir: Path) -> list[Path]:
    """用 ffmpeg 按时间均匀抽帧（不依赖 opencv）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    probe = _ffprobe_json(video)
    dur = float(probe.get("format", {}).get("duration") or 0.0)
    if dur <= 0:
        return []
    # 均匀时间点单帧抽取，避免 fps 表达式边界误差
    paths = []
    for i in range(count):
        t = (i + 0.5) * dur / count
        dest = out_dir / f"qc_{i:03d}.png"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}",
             "-i", str(video), "-frames:v", "1", str(dest)],
            capture_output=True, text=True, timeout=30,
        )
        if dest.exists():
            paths.append(dest)
    return paths


def full_audit(frames_dir: str | Path | None, video_path: str | Path,
               audio_path: str | Path | None = None, sample_frames: int = 8) -> dict:
    """抽帧 + 视频 + 音频联合审计；返回 {"passed", "checks", "metrics"}。"""
    video = Path(video_path)
    checks: list[dict[str, Any]] = []
    metrics: dict[str, Any] = {}

    def add(name: str, ok: bool, detail: str = "", extra: dict | None = None):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if extra:
            metrics[name] = extra

    vres = check_video(video)
    add("video_stream", vres["ok"], vres["reason"], vres)

    # 帧源：优先 frames_dir（渲染中的原始帧），否则从视频均匀抽帧
    frame_paths: list[Path] = []
    source = "frames_dir"
    if frames_dir:
        fd = Path(frames_dir)
        if fd.is_dir():
            all_frames = sorted(fd.glob("*.png"))
            step = max(1, len(all_frames) // max(1, sample_frames))
            frame_paths = all_frames[::step][:sample_frames]
    if not frame_paths and vres["ok"]:
        source = "video_extract"
        import tempfile
        with tempfile.TemporaryDirectory(prefix="artifact_qc_") as td:
            extracted = _extract_frames(video, max(1, sample_frames), Path(td))
            frame_results = [check_frame(p) for p in extracted]
    else:
        frame_results = [check_frame(p) for p in frame_paths]

    if frame_results:
        brs = [r["brightness"] for r in frame_results]
        stds = [r["color_std"] for r in frame_results]
        blks = [r["black_ratio"] for r in frame_results]
        bad = [i for i, r in enumerate(frame_results) if not r["ok"]]
        fmetrics = {"source": source, "sampled": len(frame_results),
                    "brightness_mean": round(float(np.mean(brs)), 3),
                    "brightness_min": round(float(np.min(brs)), 3),
                    "color_std_mean": round(float(np.mean(stds)), 3),
                    "color_std_min": round(float(np.min(stds)), 3),
                    "black_ratio_max": round(float(np.max(blks)), 4),
                    "bad_frames": bad}
        add("frames", not bad, f"{len(frame_results) - len(bad)}/{len(frame_results)} ok", fmetrics)
    else:
        add("frames", False, "no frames available for inspection")

    # 音频：显式 audio_path 优先，否则从视频流探测（有音轨即检查音频内容）
    a_target = Path(audio_path) if audio_path else (video if vres.get("audio_codec") else None)
    if a_target is not None:
        ares = check_audio(a_target)
        add("audio", ares["ok"], ares["reason"], ares)
    else:
        add("audio", True, "no audio stream (silent-by-design)", {"skipped": True})

    return {"passed": all(c["ok"] for c in checks), "checks": checks, "metrics": metrics}


if __name__ == "__main__":
    import sys
    p = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("视频产物/成片/blender3d/夏日烟花少女海边.mp4")
    print(json.dumps(full_audit(None, p), ensure_ascii=False, indent=2))
