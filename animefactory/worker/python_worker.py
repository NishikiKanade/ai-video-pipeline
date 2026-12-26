"""animefactory Python 执行平面：复用 animeflow 绘制引擎，暴露每步 CLI。

用法：python python_worker.py <step> <jobDir> [args...]
步骤：script | character | storyboard | keyframe | inbetween | render | audio | finalize
每步产物写入 jobDir/<step>/，便于分类与断点续跑。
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
import hashlib
import json
import math
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance

# 复用 animeflow 的绘制引擎
ANIMEFLOW = _paths.ANIMEFLOW
sys.path.insert(0, str(ANIMEFLOW))
import draw as D
import config as AC

FFMPEG = _paths.FFMPEG
EDGE_DEPS = str(_paths.EDGE_DEPS)
W, H, FPS = 540, 960, 24
DUR = 4.0


def cache(key, suffix, out, cache_dir):
    """内容寻址缓存：命中直接复制（对应 Java HashMap 的 get/put）。"""
    f = cache_dir / f"{key}{suffix}"
    if f.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(f.read_bytes())
        return True
    return False


def put_cache(key, suffix, path, cache_dir):
    (cache_dir / f"{key}{suffix}").write_bytes(Path(path).read_bytes())


def _template_script(idea, style):
    """模板剧本（降级路径）。"""
    lines = ["故事的开始：一切从那个瞬间改变。", "主角做出了重要决定。",
             "关键时刻的冲突与成长。", "温暖的结局与新的开始。"]
    scenes = [{"id": f"s{i+1:02d}",
               "narration": f"{idea}。{t}。",
               "subtitle": ["新的篇章", "决定的一刻", "跨越障碍", "向着未来"][i],
               "duration": DUR} for i, t in enumerate(lines)]
    return {"idea": idea, "style": style, "scenes": scenes}


def step_script(job, idea, style):
    out = job / "script" / "script.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    data = None
    backend = "template"

    # 外部 LLM 剧本（UPDREAM_ENABLED=1 时启用，失败降级模板）
    if os.environ.get("UPDREAM_ENABLED") == "1":
        try:
            import updream_adapter as UA
            prompt = (f"为二次元{style}风格短片写4句旁白台词和4个短字幕，"
                      f"主题：{idea}。严格只输出JSON："
                      '{"scenes":[{"narration":"...","subtitle":"..."}]}，不要其他文字。')
            tmp = job / "script" / "llm_raw.txt"
            ok, info = UA.generate("text", prompt, tmp)
            if ok:
                raw = tmp.read_text(encoding="utf-8").strip()
                raw = raw.strip("`").replace("json", "", 1).strip()
                parsed = json.loads(raw)
                scenes = []
                for i, s in enumerate(parsed.get("scenes", [])[:4]):
                    scenes.append({"id": f"s{i+1:02d}",
                                   "narration": s.get("narration", "")[:80],
                                   "subtitle": s.get("subtitle", "")[:18],
                                   "duration": DUR})
                if len(scenes) == 4:
                    data = {"idea": idea, "style": style, "scenes": scenes}
                    backend = f"updream:{UA.MODELS['text']}"
        except Exception as e:
            print(f"SCRIPT_FALLBACK: {e}", flush=True)

    if data is None:
        data = _template_script(idea, style)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SCRIPT_OK scenes={len(data['scenes'])} style={style} backend={backend}")


def _ai_image(prompt, out, fallback_fn, params=None):
    """通用图片生成：Updream 优先，失败降级程序化绘制。"""
    if os.environ.get("UPDREAM_ENABLED") == "1":
        try:
            import updream_adapter as UA
            ok, info = UA.generate("image", prompt, out, params=params)
            if ok:
                return f"updream:{UA.MODELS['image']}"
            print(f"IMAGE_FALLBACK: {info}", flush=True)
        except Exception as e:
            print(f"IMAGE_FALLBACK: {e}", flush=True)
    fallback_fn()
    return "programmatic"


def step_character(job, idea, cache_dir):
    out = job / "character" / "sheet.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    key = hashlib.md5(f"char:{idea}".encode()).hexdigest()[:16]
    backend = "programmatic"
    if not cache(key, ".png", out, cache_dir):
        prompt = (f"原创二次元角色设定图，风格：{idea}，正面全身立绘，"
                  "干净线条，赛璐璐上色，白色背景，不参考任何现有作品")
        done = _ai_image(prompt, out, lambda: D.draw_character_sheet(idea, out),
                         params={"ratio": "9:16"})
        if done.startswith("updream"):
            backend = done
        put_cache(key, ".png", out, cache_dir)
    print(f"CHARACTER_OK {out.name} backend={backend}")


def step_storyboard(job, script, cache_dir):
    out_dir = job / "storyboard"; out_dir.mkdir(parents=True, exist_ok=True)
    style = script["style"]
    for i, sc in enumerate(script["scenes"]):
        out = out_dir / f"sb_{sc['id']}.png"
        key = hashlib.md5(f"sb:{sc['id']}:{style}".encode()).hexdigest()[:16]
        if not cache(key, ".png", out, cache_dir):
            prompt = f"二次元{style}风格四格漫画分镜，场景：{sc['narration']}，字幕：{sc['subtitle']}"
            _ai_image(prompt, out, lambda: D.draw_storyboard(sc, i, style, out),
                      params={"ratio": "9:16"})
            put_cache(key, ".png", out, cache_dir)
    print(f"STORYBOARD_OK {len(script['scenes'])}")


def step_keyframe(job, script, cache_dir):
    out_dir = job / "keyframe"; out_dir.mkdir(parents=True, exist_ok=True)
    style = script["style"]
    for i, sc in enumerate(script["scenes"]):
        for k, t in enumerate([0.0, 1.0]):
            out = out_dir / f"kf_{sc['id']}_{k}.png"
            key = hashlib.md5(f"kf:{sc['id']}:{k}:{style}".encode()).hexdigest()[:16]
            if not cache(key, ".png", out, cache_dir):
                motion = "起始画面" if k == 0 else "结束画面"
                prompt = (f"二次元{style}风格动画关键帧，{motion}，"
                          f"场景：{sc['narration']}，竖屏构图，干净线条")
                _ai_image(prompt, out, lambda: D.draw_keyframe(sc, i, style, t, out),
                          params={"ratio": "9:16"})
                put_cache(key, ".png", out, cache_dir)
    print(f"KEYFRAME_OK {len(script['scenes'])*2}")


def step_inbetween(job, script, threads):
    """补帧：默认程序化插值；VIDEO_BACKEND!=programmatic 时用外部视频模型生成画面帧。"""
    import video_adapter
    out_dir = job / "inbetween"; out_dir.mkdir(parents=True, exist_ok=True)
    backend = os.environ.get("VIDEO_BACKEND", "programmatic")
    if os.environ.get("UPDREAM_ENABLED") == "1" and backend == "programmatic":
        backend = "updream"          # Updream 作为视频后端（可通过 VIDEO_BACKEND 覆盖）
    jobs = []
    for si, sc in enumerate(script["scenes"]):
        scene_dir = job / "video" / sc["id"]
        frames = None
        if backend == "updream":
            try:
                import updream_adapter as UA
                scene_dir.mkdir(parents=True, exist_ok=True)
                mp4 = scene_dir / "ai.mp4"
                prompt = (f"二次元{script['style']}风格动画，{sc['narration']}，"
                          "镜头运动流畅，人物一致")
                ok, info = UA.generate("video", prompt, mp4,
                                       params={"duration": int(sc["duration"]),
                                               "aspect_ratio": "9:16", "resolution": "720p"})
                if ok:
                    frames = video_adapter.video_to_frames(mp4, scene_dir, sc["duration"])
                else:
                    print(f"VIDEO_FALLBACK: {info}", flush=True)
            except Exception as e:
                print(f"VIDEO_FALLBACK {sc['id']}: {e}", flush=True)
        elif backend != "programmatic":
            try:
                frames = video_adapter.generate_scene(
                    sc, scene_dir, script["style"], backend=backend,
                    duration=sc["duration"], seed=si + 1)
            except Exception as e:
                print(f"VIDEO_FALLBACK {sc['id']}: {e}", flush=True)  # 失败降级程序化
                frames = None
        if frames is None and backend == "updream":
            backend = "programmatic"   # 本次降级后，后续场景也走程序化
        if frames:
            # 外部模型产物：把帧按场景命名复制到 inbetween
            for i, f in enumerate(frames[:int(sc["duration"] * FPS)]):
                target = out_dir / f"{sc['id']}_{i:04d}.png"
                target.write_bytes(f.read_bytes())
        else:
            # 程序化：关键帧交叉淡化插值
            kfs = [Image.open(job / "keyframe" / f"kf_{sc['id']}_{k}.png").convert("RGB")
                   for k in (0, 1)]
            n = max(2, int(sc["duration"] * FPS))
            for i in range(n):
                jobs.append((Image.blend(kfs[0], kfs[1], i / (n - 1)),
                             out_dir / f"{sc['id']}_{i:04d}.png"))
    if jobs:
        with ThreadPoolExecutor(max_workers=threads) as pool:
            list(pool.map(lambda j: j[0].save(j[1]), jobs))
    print(f"INBETWEEN_OK backend={backend} frames={len(list(out_dir.glob('*.png')))}")


def step_render(job, threads):
    src_dir, out_dir = job / "inbetween", job / "render"
    out_dir.mkdir(parents=True, exist_ok=True)
    glow = Image.new("RGB", (W, H), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([W//2-220, H-120, W//2+220, H+100], fill=(40, 25, 10))
    gd.ellipse([W//2-260, -120, W//2+260, 180], fill=(10, 20, 45))

    def one(src):
        im = Image.open(src).convert("RGB")
        im = Image.blend(im, glow, 0.10)
        im = ImageEnhance.Color(im).enhance(1.08)
        im = ImageEnhance.Contrast(im).enhance(1.04)
        im.save(out_dir / src.name)
    srcs = sorted(src_dir.glob("*.png"))
    with ThreadPoolExecutor(max_workers=threads) as pool:
        list(pool.map(one, srcs))
    print(f"RENDER_OK {len(srcs)}")


def step_audio(job, script, style, cache_dir):
    """语音合成 + BGM：Updream 优先（带情绪/真音乐），失败降级 edge-tts/sine。"""
    import tts_adapter
    out_dir = job / "audio"; out_dir.mkdir(parents=True, exist_ok=True)
    voice = {"治愈": "zh-CN-XiaoxiaoNeural", "热血": "zh-CN-YunxiNeural",
             "悬疑": "zh-CN-YunjianNeural"}.get(style, "zh-CN-XiaoxiaoNeural")
    backend = os.environ.get("TTS_BACKEND", "edge")
    used = []

    def synth_one(sc):
        out = out_dir / f"{sc['id']}.mp3"
        # Updream 语音（带情绪标签）优先
        if os.environ.get("UPDREAM_ENABLED") == "1":
            try:
                import updream_adapter as UA
                emotion = {"治愈": "calm", "热血": "happy", "悬疑": "fearful"}.get(style, "calm")
                ok, info = UA.generate("audio", sc["narration"], out,
                                       params={"emotion": emotion})
                if ok:
                    used.append("updream-audio")
                    return out
                print(f"AUDIO_FALLBACK: {info}", flush=True)
            except Exception as e:
                print(f"AUDIO_FALLBACK: {e}", flush=True)
        try:
            b = tts_adapter.synthesize(sc["narration"], out, voice, backend=backend)
        except Exception as e:
            print(f"TTS_FALLBACK {sc['id']}: {e}", flush=True)   # 失败降级
            b = tts_adapter.synthesize(sc["narration"], out, voice, backend="edge")
        used.append(b)
        return out

    # 并行合成（线程池：I/O 密集，绕过 GIL 等待）
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(synth_one, script["scenes"]))

    # 拼接旁白（不同后端扩展名不一，先统一转 mp3）
    parts = []
    for sc in script["scenes"]:
        raw = out_dir / f"{sc['id']}.mp3"
        parts.append(raw)
    lst = out_dir / "concat.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts), encoding="utf-8")
    subprocess.run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c", "copy", str(out_dir / "narration.mp3")],
                   check=True, capture_output=True)

    total = sum(sc["duration"] for sc in script["scenes"])
    bgm = out_dir / "bgm.wav"
    bgm_backend = "sine"
    if os.environ.get("UPDREAM_ENABLED") == "1":
        try:
            import updream_adapter as UA
            mp3 = out_dir / "bgm_up.mp3"
            ok, info = UA.generate("music", f"二次元{style}风格背景音乐，轻柔，适合动画短片", mp3)
            if ok:
                # 统一转为 wav 供后续合成
                subprocess.run([FFMPEG, "-y", "-i", str(mp3), "-ar", "44100",
                                "-ac", "2", str(bgm)], check=True, capture_output=True)
                bgm_backend = f"updream:{UA.MODELS['music']}"
        except Exception as e:
            print(f"MUSIC_FALLBACK: {e}", flush=True)
    if bgm_backend == "sine":
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i",
                        f"sine=frequency=196:sample_rate=44100:duration={total}",
                        "-f", "lavfi", "-i",
                        f"sine=frequency=392:sample_rate=44100:duration={total}",
                        "-filter_complex", "[0:a]volume=0.04[a];[1:a]volume=0.02[b];[a][b]amix=inputs=2",
                        "-c:a", "pcm_s16le", str(bgm)],
                       check=True, capture_output=True)
    print(f"AUDIO_OK {len(script['scenes'])} voices | backend={backend}/{bgm_backend} | used={sorted(set(used))}")


def step_final(job, script, out_file):
    final_dir = job / "final"; final_dir.mkdir(parents=True, exist_ok=True)
    out = Path(out_file)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for sc in script["scenes"]:
        n = max(2, int(sc["duration"] * FPS))
        for i in range(n):
            lines.append(f"file '{job / 'render' / (sc['id'] + '_' + f'{i:04d}' + '.png')}'")
            lines.append(f"duration {1/FPS}")
    fl = final_dir / "frames.txt"
    fl.write_text("\n".join(lines) + "\n", encoding="utf-8")
    total = sum(sc["duration"] for sc in script["scenes"])
    subprocess.run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(fl),
                    "-i", str(job / "audio" / "narration.mp3"),
                    "-i", str(job / "audio" / "bgm.wav"),
                    "-filter_complex", "[2:a]volume=0.35[b];[1:a][b]amix=inputs=2[a]",
                    "-map", "0:v", "-map", "[a]",
                    "-vf", "eq=contrast=1.05:saturation=1.08,vignette=PI/8",
                    "-t", str(total), "-c:v", "h264_amf", "-b:v", "1200k",
                    "-maxrate", "1800k", "-bufsize", "2400k", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", str(out)],
                   check=True, capture_output=True)
    subprocess.run([FFMPEG, "-y", "-i", str(out), "-vf", "select=eq(n\\,50)",
                    "-frames:v", "1", "-update", "1", str(final_dir / "cover.png")],
                   check=True, capture_output=True)
    print(f"FINAL_OK {out} duration={total}")


def main():
    step, job_dir = sys.argv[1], Path(sys.argv[2])
    args = sys.argv[3:]
    cache_dir = Path(args[0]) if args else job_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    script_path = job_dir / "script" / "script.json"

    def load_script():
        return json.loads(script_path.read_text(encoding="utf-8"))

    if step == "script":
        step_script(job_dir, args[1], args[2] if len(args) > 2 else D.style_of(args[1]))
    elif step == "character":
        step_character(job_dir, args[1], cache_dir)
    elif step == "storyboard":
        step_storyboard(job_dir, load_script(), cache_dir)
    elif step == "keyframe":
        step_keyframe(job_dir, load_script(), cache_dir)
    elif step == "inbetween":
        step_inbetween(job_dir, load_script(), int(args[1]) if len(args) > 1 else 8)
    elif step == "render":
        step_render(job_dir, int(args[1]) if len(args) > 1 else 8)
    elif step == "audio":
        step_audio(job_dir, load_script(), load_script()["style"], cache_dir)
    elif step == "final":
        step_final(job_dir, load_script(), args[1])
    else:
        print(f"UNKNOWN_STEP {step}"); sys.exit(2)


if __name__ == "__main__":
    main()
