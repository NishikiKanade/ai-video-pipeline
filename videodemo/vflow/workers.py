"""流水线节点（worker）：每个节点幂等、带缓存/事件/锁/CAS。

节点：
  write_script  -> 加载/生成脚本 + 规则门禁 + 失败回灌
  synth_audio   -> edge-tts 外部神经语音（令牌桶+熔断+缓存）
  build_timeline-> 真实音频时长 -> timeline.json
  render_frames -> PIL 逐帧（按真实时长，进度事件，产物版本化）
  qc_gate       -> 规则+视觉抽检，fail 带 reasons 回灌
  finalize      -> ffmpeg 合成（编码器择优）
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
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from . import store, gates
from .config import (ROOT, AUDIO_DIR, FRAMES_DIR, OUT_DIR, RUNS_DIR, FFMPEG,
                     FFPROBE, VOICE, W, H, FPS, MAX_RETRY,
                     get_preset, PRESETS)
from .cache import ToolCache
from .scheduler import API_BUCKET, TTS_BREAKER, TOOL_LOCKS, cas_advance

sys.path.insert(0, str(ROOT))
import render as base_render      # 复用 render.py 的确定性绘制函数

sys.path.insert(0, str(ROOT / "_deps"))


def probe_duration(path):
    out = subprocess.run(
        [str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        check=True, capture_output=True, text=True).stdout.strip()
    return round(float(out), 3)


# ---------- write_script ----------

def write_script(run_id, script_path=None):
    """加载脚本契约并过规则门禁。失败原因回灌由 pipeline 传入修正后的脚本。"""
    store.emit(run_id, "write_script", "started")
    path = Path(script_path) if script_path else ROOT / "script.json"
    script = json.loads(path.read_text(encoding="utf-8"))

    # 若上次门禁失败，把 reasons 附到脚本上供 LLM/规则修正（此处记录回灌事件）
    reasons = store.latest_reasons(run_id)
    if reasons:
        store.emit(run_id, "write_script", "progress",
                   {"message": "携带失败回灌", "reasons": reasons})

    passed, errs = gates.validate_script(script)
    aid = store.add_artifact(run_id, "write_script", "json", path,
                             version=store.next_version(run_id, "write_script", "json"),
                             recipe={"source": str(path), "inject_reasons": reasons})
    store.add_review(aid, "rule:script_validator", "pass" if passed else "fail", errs, gates.RUBRIC)
    store.emit(run_id, "write_script", "qc_passed" if passed else "qc_failed",
               {"reasons": errs})
    if not passed:
        raise ValueError("脚本门禁未通过：" + "; ".join(errs))
    store.emit(run_id, "write_script", "completed", {"scenes": len(script["scenes"])})
    return script


# ---------- synth_audio ----------

async def _tts_one(cache, sc, run_id):
    """单句 TTS：缓存 → 令牌桶 → 熔断 → 合成 → 落缓存。"""
    params = {"voice": VOICE, "text": sc["narration"]}
    cached = cache.get("tts", params, suffix=".mp3", run_id=run_id)
    if cached is not None:
        out = AUDIO_DIR / f"{sc['id']}.mp3"
        if not out.exists():            # 命中缓存也要落到场景文件路径
            out.write_bytes(cached)
        return str(out)

    if TTS_BREAKER.is_open():
        raise RuntimeError("edge-tts 熔断中，稍后重试")

    async with TOOL_LOCKS.get("edge-tts"):
        API_BUCKET.acquire(1, timeout=60)     # 令牌桶限流
        try:
            import edge_tts
            out = AUDIO_DIR / f"{sc['id']}.mp3"
            await edge_tts.Communicate(sc["narration"], VOICE).save(str(out))
            TTS_BREAKER.record_success()
            data = out.read_bytes()
            cache.put("tts", params, data, suffix=".mp3", run_id=run_id)
            return str(out)
        except Exception as e:
            if TTS_BREAKER.record_failure():
                store.emit(run_id, "synth_audio", "failed",
                           {"message": "熔断触发", "error": str(e)})
            raise


async def synth_audio(run_id, script, cache):
    store.emit(run_id, "synth_audio", "started")
    total = len(script["scenes"])
    paths = []
    for i, sc in enumerate(script["scenes"]):
        p = await _tts_one(cache, sc, run_id)
        paths.append(p)
        store.progress(run_id, "synth_audio", int((i + 1) / total * 100), sc["id"])
        store.add_artifact(run_id, "synth_audio", "mp3", p,
                           version=1, recipe={"voice": VOICE, "text": sc["narration"]})

    concat = AUDIO_DIR / f"concat_{run_id}.txt"
    concat.write_text("".join(f"file '{p}'\n" for p in paths), encoding="utf-8")
    narration = AUDIO_DIR / f"narration_{run_id}.mp3"
    subprocess.run([str(FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i",
                    str(concat), "-c", "copy", str(narration)],
                   check=True, capture_output=True)
    store.emit(run_id, "synth_audio", "completed", {"narration": str(narration)})
    return str(narration)


# ---------- build_timeline ----------

def build_timeline(run_id, script, narration):
    store.emit(run_id, "build_timeline", "started")
    scenes = []
    for sc in script["scenes"]:
        scenes.append({
            "id": sc["id"],
            "audio": str(AUDIO_DIR / f"{sc['id']}.mp3"),
            "duration": probe_duration(AUDIO_DIR / f"{sc['id']}.mp3"),  # 真实时长
            "subtitle": sc["subtitle"],
            "accent": sc["visual"].get("accent", "#4FC3F7"),
        })
    tl = {"voice": VOICE, "narration": narration,
          "total_duration": round(sum(s["duration"] for s in scenes), 3),
          "scenes": scenes}
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    tl_path = run_dir / "timeline.json"
    tl_path.write_text(json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf-8")
    store.add_artifact(run_id, "build_timeline", "json", tl_path, version=1)
    store.emit(run_id, "build_timeline", "completed",
               {"total_duration": tl["total_duration"]})
    return tl


# ---------- render_frames ----------

def render_frames(run_id, script, tl, bg_path=None):
    """逐帧渲染。bg_path 为 Blender 3D 背景：作为底图 + 2D 层半透明叠加。"""
    store.emit(run_id, "render_frames", "started", {"blender_bg": bool(bg_path)})
    run_dir = RUNS_DIR / run_id
    frame_dir = run_dir / "frames"
    frame_dir.mkdir(parents=True, exist_ok=True)
    for f in frame_dir.glob("*.png"):
        f.unlink()

    bg = Image.open(bg_path).convert("RGB").resize((W, H)) if bg_path else None

    idx = 0
    for sc_tl in tl["scenes"]:
        scene = next(s for s in script["scenes"] if s["id"] == sc_tl["id"])
        dur = sc_tl["duration"]
        n = max(1, int(round(dur * FPS)))
        for i in range(n):
            t = i / FPS
            frame = bg.copy() if bg else Image.new("RGB", (W, H), (12, 16, 32))
            if bg:
                # 2D 向量层以半透明叠加：保留 3D 纵深感，又有信息图形
                overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                base_render.render_vector_graph(overlay, scene, t, dur)
                # 亮度阈值过滤：只叠加高亮元素（节点/连线/文字），暗色背景与网格透出
                import numpy as np
                arr = np.array(overlay)
                lum = arr[:, :, :3].mean(axis=2)
                arr[:, :, 3] = np.clip((lum - 60) * 5, 0, 230).astype(np.uint8)
                overlay = Image.fromarray(arr, "RGBA")
                frame = Image.alpha_composite(frame.convert("RGBA"), overlay).convert("RGB")
                # 字幕区深色蒙版：保证文字在 3D 背景上仍清晰
                md = ImageDraw.Draw(frame, "RGBA")
                md.rounded_rectangle([28, H-205, W-28, H-95], radius=16,
                                     fill=(10, 12, 26, 190))
            else:
                base_render.render_vector_graph(frame, scene, t, dur)
            d = ImageDraw.Draw(frame)
            f_title = base_render.load_font(22, bold=True)
            d.text((36, 40), "AI · 三分钟", font=f_title, fill=(180, 190, 220))
            f_sub = base_render.load_font(34, bold=True)
            base_render.draw_wrapped(d, scene["subtitle"], (W // 2, H - 150),
                                     f_sub, (255, 255, 255), max_width=W - 80, line_gap=14)
            frame.save(frame_dir / f"{idx + i:05d}.png")
        idx += n
        store.progress(run_id, "render_frames",
                       int(idx / sum(max(1, int(round(s["duration"] * FPS))) for s in tl["scenes"]) * 100),
                       f"{sc_tl['id']} 完成")

    store.add_artifact(run_id, "render_frames", "dir", frame_dir,
                       version=1, recipe={"fps": FPS, "frames": idx})
    store.emit(run_id, "render_frames", "completed", {"frames": idx})
    return frame_dir, idx


# ---------- qc_gate ----------

def qc_gate(run_id, frame_dir, tl, sample_every):
    store.emit(run_id, "qc_gate", "started")
    reasons = []
    frames = sorted(frame_dir.glob("*.png"))
    if not frames:
        reasons.append("没有渲染出任何帧")
    else:
        for i in range(0, len(frames), sample_every):
            ok, errs = gates.check_visual(frames[i])
            reasons.extend([f"帧{i}: {e}" for e in errs])

    frame_version = store.next_version(run_id, "qc_gate", "report")
    report = RUNS_DIR / run_id / f"qc_v{frame_version}.json"
    report.write_text(json.dumps({"reasons": reasons}, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    aid = store.add_artifact(run_id, "qc_gate", "report", report, version=frame_version)
    verdict = "fail" if reasons else "pass"
    store.add_review(aid, "agent:vision_qc", verdict, reasons, gates.RUBRIC)
    store.emit(run_id, "qc_gate", "qc_failed" if reasons else "qc_passed",
               {"reasons": reasons})
    return not reasons, reasons


# ---------- finalize ----------

def _build_vf(preset, polish=True):
    """按预设构建 ffmpeg 滤镜链：统一色调 + 锐化 + 暗角 + [lanczos超分] + [水印]。"""
    filters = []
    if polish:
        cg = preset["color_grade"]
        filters.append(
            f"eq=contrast={cg['contrast']}:saturation={cg['saturation']}:"
            f"brightness={cg['brightness']}")
        filters.append(f"unsharp={cg['unsharp']}")
        filters.append(f"vignette={cg['vignette']}")
        # 超分：lanczos 高质量插值（非 AI 超分，但对系列标准化有帮助）
        ss = preset.get("supersample", 1.0)
        if ss > 1.0:
            filters.append(f"scale=iw*{ss}:ih*{ss}:flags=lanczos")
        # 水印：drawtext（ffmpeg 原生，无头批处理）
        wm = preset.get("watermark", {})
        if wm.get("enabled"):
            x = {"bottom_right": "w-tw-margin", "top_right": "w-tw-margin",
                 "top_left": "margin", "bottom_left": "margin"}.get(
                     wm["position"], "w-tw-margin")
            x = x.replace("margin", str(wm["margin"]))
            y = {"bottom_right": "h-th-margin", "top_right": "margin",
                 "top_left": "margin", "bottom_left": "h-th-margin"}.get(
                     wm["position"], "h-th-margin")
            y = y.replace("margin", str(wm["margin"]))
            # 字体已复制到项目内（_assets/font.ttc），用正斜杠相对盘符路径，
            # 彻底绕开 Windows 盘符冒号在 ffmpeg 滤镜里的转义问题
            font = _paths.FONT
            filters.append(
                f"drawtext=fontfile={font}:text='{wm['text']}':"
                f"fontsize={wm['fontsize']}:fontcolor={wm['color']}:x={x}:y={y}")
    return ",".join(filters)


def make_cover(run_id, frame_dir, preset):
    """按预设时间点导出一张封面 PNG（标准化配套产出）。"""
    frames = sorted(frame_dir.glob("*.png"))
    if not frames:
        return None
    ratio = preset.get("cover_frame", 0.15)
    idx = min(int(len(frames) * ratio), len(frames) - 1)
    cover_path = OUT_DIR / f"{run_id}_cover.png"
    subprocess.run(
        [str(FFMPEG), "-y", "-i", str(frames[idx]),
         "-vf", "scale=540:960:flags=lanczos", str(cover_path)],
        check=True, capture_output=True)
    store.add_artifact(run_id, "make_cover", "png", cover_path, version=1,
                       recipe={"frame_index": idx, "ratio": ratio})
    store.emit(run_id, "make_cover", "completed", {"cover": str(cover_path)})
    return str(cover_path)


def finalize(run_id, frame_dir, tl, polish=True, preset_name="vector_explainer"):
    """合成。调色/水印/超分/编码参数全部来自 presets.json（标准化）。"""
    preset = get_preset(preset_name)
    enc = PRESETS["encoding"]
    store.emit(run_id, "finalize", "started",
               {"polish": polish, "preset": preset_name})
    out_path = OUT_DIR / f"{run_id}.mp4"
    encoder = gates.ENCODER
    cmd = [
        str(FFMPEG), "-y",
        "-framerate", str(FPS), "-i", str(frame_dir / "%05d.png"),
        "-i", tl["narration"],
        "-t", str(tl["total_duration"]),
    ]
    vf = _build_vf(preset, polish)
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-c:v", encoder, "-pix_fmt", enc["pix_fmt"]]
    if encoder == "h264_amf":
        cmd += ["-b:v", enc["amf_bitrate"], "-maxrate", enc["amf_maxrate"],
                "-bufsize", enc["amf_bufsize"]]
    else:
        cmd += ["-preset", "veryfast", "-crf", str(enc["x264_crf"])]
    cmd += ["-c:a", "aac", "-b:a", "128k", "-shortest", str(out_path)]
    subprocess.run(cmd, check=True, capture_output=True)

    dur = probe_duration(out_path)
    ok, reasons = gates.check_av_sync(tl, dur)
    if not ok:
        store.emit(run_id, "finalize", "qc_failed", {"reasons": reasons})
        raise ValueError("音画不同步：" + "; ".join(reasons))

    # 标准化配套产出：封面
    make_cover(run_id, frame_dir, preset)

    v = store.next_version(run_id, "finalize", "mp4")
    store.add_artifact(run_id, "finalize", "mp4", out_path, version=v,
                       recipe={"encoder": encoder, "preset": preset_name, "fps": FPS})
    store.emit(run_id, "finalize", "completed",
               {"output": str(out_path), "duration": dur, "encoder": encoder,
                "preset": preset_name})
    return str(out_path)
