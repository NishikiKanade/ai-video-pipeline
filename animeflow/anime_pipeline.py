"""animeflow 二次元视频流水线：用户想法 → 剧本 → 人设 → 分镜 → 关键帧 → 补帧渲染 → 配音/音效/BGM → 成片。

每一步产物按 01~08 分类文件夹整理；全流程一条命令；关键帧复用+缓存提高速度。
"""
import asyncio
import hashlib
import json
import math
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops

import config as C
import draw as D
import paths as _paths  # noqa: E402  (config 已把工作区根加入 sys.path)


def now_ms():
    return int(time.time() * 1000)


def log(stage, msg, t0=None):
    tail = f" ({time.time()*1000 - t0:.0f}ms)" if t0 else ""
    print(f"[{stage}] {msg}{tail}", flush=True)


def cache_get(key, suffix, out):
    f = C.DIRS["cache"] / f"{key}{suffix}"
    if f.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(f.read_bytes())
        return True
    return False


def cache_put(key, suffix, path):
    (C.DIRS["cache"] / f"{key}{suffix}").write_bytes(Path(path).read_bytes())


# ---------- 步骤 1：剧本 ----------

def step_script(idea):
    t0 = time.time()*1000
    style = D.style_of(idea)
    # 模板化剧本生成（无 LLM 时；有 LLM 时替换此处即可）
    topics = ["故事的起点：一个平凡的日常被打破", "主角做出重要决定",
              "关键时刻的冲突与成长", "温暖的结局与新的开始"]
    scenes = []
    for i, line in enumerate(topics):
        scenes.append({
            "id": f"s{i+1:02d}",
            "narration": f"{idea}。{line}。",
            "subtitle": ["新的篇章开始了", "做出决定的那一刻", "跨越障碍的勇气", "向着未来出发"][i],
            "duration": 4.0,
        })
    script = {"idea": idea, "style": style, "scenes": scenes}
    out = C.DIRS["script"] / "script.json"
    out.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    log("1/7 剧本", f"{len(scenes)} 场，风格={style}", t0)
    return script


# ---------- 步骤 2：人设 ----------

def step_character(idea, style):
    t0 = time.time()*1000
    key = hashlib.md5(f"char:{idea}".encode()).hexdigest()[:16]
    out = C.DIRS["character"] / "character_sheet.png"
    if not cache_get(key, ".png", out):
        D.draw_character_sheet(idea, out)
        cache_put(key, ".png", out)
    log("2/7 人设", "原创角色设定图完成", t0)
    return out


# ---------- 步骤 3：分镜 ----------

def step_storyboard(script):
    t0 = time.time()*1000
    outs = []
    for i, sc in enumerate(script["scenes"]):
        key = hashlib.md5(f"sb:{sc['id']}:{sc['subtitle']}:{script['style']}".encode()).hexdigest()[:16]
        out = C.DIRS["storyboard"] / f"sb_{sc['id']}.png"
        if not cache_get(key, ".png", out):
            D.draw_storyboard(sc, i, script["style"], out)
            cache_put(key, ".png", out)
        outs.append(out)
    log("3/7 分镜", f"{len(outs)} 张分镜图", t0)
    return outs


# ---------- 步骤 4：关键帧原画 ----------

def step_keyframe(script):
    t0 = time.time()*1000
    map_path = C.DIRS["keyframe"] / "keyframe_map.json"
    kmap = {}
    for i, sc in enumerate(script["scenes"]):
        # 每场 2 张关键帧（起点/终点），补帧在两张之间插值
        frames = []
        for k, t in enumerate([0.0, 1.0]):
            key = hashlib.md5(f"kf:{sc['id']}:{k}:{script['style']}".encode()).hexdigest()[:16]
            out = C.DIRS["keyframe"] / f"kf_{sc['id']}_{k}.png"
            if not cache_get(key, ".png", out):
                D.draw_keyframe(sc, i, script["style"], t, out)
                cache_put(key, ".png", out)
            frames.append(str(out))
        kmap[sc["id"]] = {"frames": frames, "duration": sc["duration"]}
    map_path.write_text(json.dumps(kmap, ensure_ascii=False, indent=2), encoding="utf-8")
    log("4/7 关键帧", f"{len(kmap)*2} 张原画", t0)
    return kmap


# ---------- 步骤 5：补帧（纯插值，产物 -> 05_inbetween）----------

def step_inbetween(script, kmap):
    """关键帧之间交叉淡化补帧。瓶颈是 PNG 写盘（释放 GIL），用线程池并行保存。"""
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()*1000
    jobs = []   # (frame, path)
    for sc in script["scenes"]:
        f0, f1 = [Image.open(p).convert("RGB") for p in kmap[sc["id"]]["frames"]]
        n = max(2, int(sc["duration"] * C.FPS))
        for i in range(n):
            alpha = i / (n - 1)
            frame = Image.blend(f0, f1, alpha)
            jobs.append((frame, C.DIRS["inbetween"] / f"{sc['id']}_{i:04d}.png"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda j: j[0].save(j[1]), jobs))
    log("5/8 补帧", f"{len(jobs)} 帧（线程池并行写盘）", t0)
    return len(jobs)


# ---------- 步骤 6：上色 + 打光渲染（产物 -> 06_render）----------

def step_render(script):
    """对补帧做统一上色调色 + 赛璐璐打光；产物独立放 06_render。

    速度优化：光罩预计算一次（而非每帧新建）；PNG 写盘用线程池并行。
    """
    from PIL import ImageDraw, ImageEnhance
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()*1000

    # 预计算静态光罩（只算一次）
    glow = Image.new("RGB", (C.W, C.H), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([C.W//2 - 220, C.H - 120, C.W//2 + 220, C.H + 100], fill=(40, 25, 10))
    gd.ellipse([C.W//2 - 260, -120, C.W//2 + 260, 180], fill=(10, 20, 45))

    def render_one(src):
        frame = Image.open(src).convert("RGB")
        frame = Image.blend(frame, glow, 0.10)
        frame = ImageEnhance.Color(frame).enhance(1.08)
        frame = ImageEnhance.Contrast(frame).enhance(1.04)
        frame.save(C.DIRS["render"] / src.name)

    srcs = sorted(C.DIRS["inbetween"].glob("*.png"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(render_one, srcs))
    log("6/8 上色打光", f"{len(srcs)} 帧（光罩预计算+线程池并行写盘）", t0)
    return len(srcs)


# ---------- 步骤 6：配音 + 音效 + BGM ----------

async def _tts(text, out):
    """edge-tts 带指数退避重试；外部服务不可用时落静音兜底，保证成片不断链。"""
    import asyncio
    sys.path.insert(0, str(Path(__file__).parent.parent / "videodemo" / "_deps"))
    import edge_tts
    last = None
    for attempt in range(3):
        try:
            await edge_tts.Communicate(text, C.VOICE).save(str(out))
            if Path(out).exists() and Path(out).stat().st_size > 100:
                return
            raise RuntimeError("empty TTS output")
        except Exception as exc:
            last = exc
            if attempt < 2:
                await asyncio.sleep(0.8 * (2 ** attempt))
    # 降级：ffmpeg 生成等长静音 mp3（不中断整条流水线）
    dur = max(1.0, len(text) / 5.5)
    subprocess.run([str(C.FFMPEG), "-y", "-loglevel", "error", "-f", "lavfi",
                    "-i", f"anullsrc=r=24000:cl=mono", "-t", f"{dur:.2f}",
                    "-c:a", "libmp3lame", str(out)], check=True, capture_output=True)
    log("音频降级", f"edge-tts 失败({type(last).__name__})，落静音兜底 {dur:.1f}s")


def step_audio(script):
    t0 = time.time()*1000
    async def run():
        tasks = []
        for sc in script["scenes"]:
            out = C.DIRS["audio"] / f"voice_{sc['id']}.mp3"
            key = hashlib.md5(f"tts:{sc['narration']}".encode()).hexdigest()[:16]
            if not cache_get(key, ".mp3", out):
                tasks.append(_tts(sc["narration"], out))
        if tasks:
            await asyncio.gather(*tasks)  # 并行 TTS，提高速度
            for sc in script["scenes"]:
                out = C.DIRS["audio"] / f"voice_{sc['id']}.mp3"
                key = hashlib.md5(f"tts:{sc['narration']}".encode()).hexdigest()[:16]
                if not (C.DIRS["cache"] / f"{key}.mp3").exists():
                    cache_put(key, ".mp3", out)
        # 拼接旁白
        lst = C.DIRS["audio"] / "concat.txt"
        lst.write_text("".join(
            f"file '{C.DIRS['audio'] / f'voice_{sc['id']}.mp3'}'\n"
            for sc in script["scenes"]), encoding="utf-8")
        narration = C.DIRS["audio"] / "narration.mp3"
        subprocess.run([str(C.FFMPEG), "-y", "-f", "concat", "-safe", "0",
                        "-i", str(lst), "-c", "copy", str(narration)],
                       check=True, capture_output=True)
        return narration
    narration = asyncio.run(run())

    # 音效 + BGM：ffmpeg 内置合成（环境氛围 + 轻提示音）
    total = sum(sc["duration"] for sc in script["scenes"])
    bgm = C.DIRS["audio"] / "bgm.wav"
    subprocess.run([
        str(C.FFMPEG), "-y",
        "-f", "lavfi", "-i", f"sine=frequency=196:sample_rate=44100:duration={total}",
        "-f", "lavfi", "-i", f"sine=frequency=392:sample_rate=44100:duration={total}",
        "-filter_complex", "[0:a]volume=0.04[a];[1:a]volume=0.02,tremolo=f=0.4:d=0.7[b];[a][b]amix=inputs=2",
        "-c:a", "pcm_s16le", str(bgm)], check=True, capture_output=True)
    log("7/8 音频", f"配音 {len(script['scenes'])} 句 + BGM", t0)
    return narration, bgm


# ---------- 步骤 8：合成成片 ----------

def step_final(script, narration, bgm):
    t0 = time.time()*1000
    # 把所有帧按场景顺序拼成一个列表
    lst = C.DIRS["final"] / "frames.txt"
    lines = []
    for sc in script["scenes"]:
        n = max(2, int(sc["duration"] * C.FPS))
        for i in range(n):
            lines.append(f"file '{C.DIRS['render'] / f'{sc['id']}_{i:04d}.png'}'")
            lines.append(f"duration {1/C.FPS}")
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")

    total = sum(sc["duration"] for sc in script["scenes"])
    out = C.DIRS["final"] / "anime.mp4"
    enc = _paths.video_encoder()
    enc_args = (
        ["-c:v", enc, "-b:v", "1200k", "-maxrate", "1800k", "-bufsize", "2400k"]
        if enc == "h264_amf"
        else ["-c:v", enc, "-preset", "veryfast", "-crf", "21"]
    )
    cmd = [
        str(C.FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
        "-i", str(narration), "-i", str(bgm),
        "-filter_complex", "[2:a]volume=0.35[bgm];[1:a][bgm]amix=inputs=2[a]",
        "-map", "0:v", "-map", "[a]",
        "-vf", "eq=contrast=1.05:saturation=1.08,vignette=PI/8",
        "-t", str(total),
        *enc_args,
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
        str(out),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    # 封面
    cover = C.DIRS["final"] / "cover.png"
    subprocess.run([str(C.FFMPEG), "-y", "-i", str(out), "-vf", "select=eq(n\\,50)",
                    "-frames:v", "1", "-update", "1", str(cover)],
                   check=True, capture_output=True)
    log("8/8 合成", f"成片 {out.name}", t0)
    return out


# ---------- 全流程 ----------

def run(idea, script_path=None):
    t0 = time.time()
    log("START", f"用户想法: {idea}")
    if script_path:
        ext = json.loads(Path(script_path).read_text(encoding="utf-8"))
        raw_style = ext.get("style", "")
        # draw.py 的 STYLE_TAGS 只接受固定风格键；RAG 剧本的 style 可能是自由描述，
        # 映射到合法键并保留原始描述供后续扩展
        valid_style = raw_style if raw_style in D.STYLE_TAGS else D.style_of(idea)
        script = {"idea": idea, "style": valid_style, "style_desc": raw_style,
                  "sources": ext.get("sources", []),
                  "scenes": ext["scenes"]}
        log("剧本", f"外部剧本 {script_path}（{len(script['scenes'])} 幕，风格={valid_style}，跳过模板生成）")
    else:
        script = step_script(idea)
    step_character(idea, script["style"])
    step_storyboard(script)
    kmap = step_keyframe(script)
    step_inbetween(script, kmap)
    step_render(script)
    narration, bgm = step_audio(script)
    out = step_final(script, narration, bgm)
    print(f"\n完成: {out} | 总耗时 {time.time()-t0:.1f}s", flush=True)
    return out


if __name__ == "__main__":
    args = sys.argv[1:]
    _script_path = None
    if "--script" in args:
        _i = args.index("--script")
        _script_path = args[_i + 1]
        args = args[:_i] + args[_i + 2:]
    idea = args[0] if args else "一个关于夏天的治愈校园故事"
    run(idea, script_path=_script_path)
