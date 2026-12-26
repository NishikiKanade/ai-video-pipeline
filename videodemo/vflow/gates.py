"""质量门禁：规则校验 + 视觉抽检 + 失败回灌。

门禁分两类：
  规则门禁（代码，客观真值）：脚本 schema/业务规则、产物存在性、音画时长对齐
  视觉门禁（VLM 位）：当前用确定性像素检查代替；接 VLM 时替换 check_visual 即可

所有 fail 必须给出具体 reasons，供失败回灌。
"""
import json
import subprocess

from .config import FFMPEG


RUBRIC = "v1"


def validate_script(script):
    """规则门禁：返回 (pass, reasons)。"""
    reasons = []
    scenes = script.get("scenes", [])
    if not (1 <= len(scenes) <= 12):
        reasons.append(f"场景数非法：{len(scenes)}，应为 1-12")
    total_chars = 0
    prev_id = None
    for i, sc in enumerate(scenes):
        sid = sc.get("id")
        if not sid:
            reasons.append(f"场景[{i}]缺少 id")
        if sid == prev_id:
            reasons.append(f"场景 id 重复：{sid}")
        prev_id = sid
        narration = sc.get("narration", "")
        total_chars += len(narration)
        if not narration.strip():
            reasons.append(f"{sid}: 旁白为空")
        sub = sc.get("subtitle", "")
        if len(sub) > 18:
            reasons.append(f"{sid}: 字幕 {len(sub)} 字 > 18（竖屏一行放不下）")
        vis = sc.get("visual", {})
        allowed = {"vector_graph", "code_graphic", "image", "live2d", "blender"}
        if vis.get("type") not in allowed:
            reasons.append(f"{sid}: visual.type={vis.get('type')} 不在枚举 {sorted(allowed)}")
        d = sc.get("duration", 0)
        if not (1 <= d <= 20):
            reasons.append(f"{sid}: duration={d}s 越界（1-20）")
    # 字数与时长粗估：中文约 4.5 字/秒
    total_duration = sum(sc.get("duration", 0) for sc in scenes)
    if total_duration > 0:
        est = total_chars / 4.5
        if abs(est - total_duration) / total_duration > 0.30:
            reasons.append(
                f"字数/时长偏差过大：{total_chars}字≈{est:.1f}s，脚本估 {total_duration}s（>30%）")
    return (len(reasons) == 0), reasons


def check_artifacts_exist(paths):
    import os
    return all(p and os.path.exists(p) for p in paths)


def check_av_sync(timeline, video_duration, tol=0.6):
    """音画时长对齐门禁。"""
    diff = abs(video_duration - timeline["total_duration"])
    return diff <= tol, [f"音画时长偏差 {diff:.2f}s > {tol}s"] if diff > tol else []


def check_visual(frame_path):
    """视觉抽检位：确定性像素检查（亮度/非空/尺寸）。
    接 VLM 时：把这里换成 qwen-vl / GPT-4o 调用，rubric 逐项 yes/no + reasons。"""
    from PIL import Image, ImageStat
    reasons = []
    try:
        im = Image.open(frame_path).convert("RGB")
        if im.size[0] < 100 or im.size[1] < 100:
            reasons.append(f"尺寸异常：{im.size}")
        stat = ImageStat.Stat(im)
        if max(stat.stddev) < 2:
            reasons.append("画面近乎纯色（可能渲染失败）")
    except Exception as e:
        reasons.append(f"帧读取失败：{e}")
    return (len(reasons) == 0), reasons


def probe_encoder():
    """探测 ffmpeg 是否支持 AMD AMF 硬件编码；不支持回退 libx264。"""
    try:
        out = subprocess.run([str(FFMPEG), "-encoders"], capture_output=True, text=True).stdout
        return "h264_amf" if "h264_amf" in out else "libx264"
    except Exception:
        return "libx264"


ENCODER = probe_encoder()
