"""cloudflow — 全程调用远程 API 生成视频的工作流。

本地只做：编排、缓存、ffmpeg 拼接封装、交付。
画面/剧本/语音/音乐全部由 Updream 云端模型生成（无本地绘图/渲染）。

设计要点：
1. 预算守卫：每步前查余额，低于 MIN_CREDITS 停止，防止积分失控
2. 可用模型白名单：只用实测通过的 origin 档模型
3. 内容寻址缓存：同 prompt 不重复调用（省钱）
4. 断点续跑：每步产物落盘，重跑自动复用
5. 失败降级：某步失败时跳过，不拖垮整片

用法：
  python cloud_pipeline.py "一个夏日祭的二次元故事"
  python cloud_pipeline.py --steps 2 "..."   # 只做2幕，控制成本
  python cloud_pipeline.py --dry-run "..."   # 只规划不调用（不花钱）
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "workspace"
CACHE = ROOT / "cache"
STATE = ROOT / "state"
DELIVER = Path(r".\视频产物")
FFMPEG = r"D:\ffmpeg-9.0.2-essentials_build\bin\ffmpeg.exe"
FFPROBE = r"D:\ffmpeg-9.0.2-essentials_build\bin\ffprobe.exe"
UPDREAM_EXE = os.path.expandvars(r"%USERPROFILE%\bin\updream.exe")
PROJECT = "384898722426425344"
MIN_CREDITS = 60                    # 余额低于此值停止（预算守卫）

# 实测 origin 账号可用的模型白名单
MODELS = {
    "text": "deepseek-v3.2",
    "image": "qwen-image-3.0",       # 实测可用，支持 9:16
    "video": "paiwo-v6max",          # 实测可用（PixVerse V6 Max）
    "video_alt": "happyhorse",       # 备选，实测可用
    "audio": "speech-2.8-turbo",     # 实测生成失败，会自动降级 edge-tts
    "music": "music-2.6-free",
}
for d in (WORK / "script", WORK / "image", WORK / "video", WORK / "audio",
          WORK / "final", CACHE, STATE, DELIVER / "成片" / "cloudflow",
          DELIVER / "中间素材" / "cloudflow"):
    d.mkdir(parents=True, exist_ok=True)


def env():
    e = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if not e.get("UPDREAM_API_KEY"):
        e["UPDREAM_API_KEY"] = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command",
             "[Environment]::GetEnvironmentVariable('UPDREAM_API_KEY','Machine')"],
            text=True, timeout=20).strip()
    return e


def cli(args, timeout=600):
    r = subprocess.run([UPDREAM_EXE, *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env(), timeout=timeout)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"ok": False, "error": {"message": (r.stdout + r.stderr)[-300:]}}


def balance():
    d = cli(["auth", "status"])
    try:
        return int((d.get("data") or {}).get("credits", {}).get("balance_credits", 0))
    except Exception:
        return 0


def guard(label):
    b = balance()
    print(f"  [预算] {label} 前余额={b}", flush=True)
    if b < MIN_CREDITS:
        raise RuntimeError(f"积分不足（{b} < {MIN_CREDITS}），停止以避免透支")
    return b


def cache_key(kind, prompt, params):
    return hashlib.md5(f"{kind}:{MODELS.get(kind,'')}:{prompt}:"
                       f"{json.dumps(params, sort_keys=True)}".encode()).hexdigest()[:20]


def generate(kind, prompt, out, params=None, timeout=600, model=None):
    """云端生成并下载；命中缓存直接复用。返回 (ok, info)。"""
    params = params or {}
    key = cache_key(kind, prompt, params) if not model else hashlib.md5(
        f"{model}:{prompt}".encode()).hexdigest()[:20]
    cached = CACHE / f"{key}{out.suffix}"
    if cached.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cached, out)
        return True, {"cache": "hit"}

    args = ["generate", kind, "--project", PROJECT, "--model", model or MODELS[kind],
            "--prompt", prompt, "--idempotency-key", key, "--wait",
            "--wait-timeout", f"{timeout}s"]
    for k, v in params.items():
        args += ["--param", f"{k}={v}" if isinstance(v, str)
                 else f"{k}={json.dumps(v)}"]
    d = cli(args, timeout=timeout + 60)
    if not d.get("ok"):
        return False, {"error": (d.get("error") or {}).get("message", "unknown")}

    data = d.get("data") or {}
    task = data.get("task") or {}
    urls = task.get("result_urls") or data.get("result_urls") or []
    out.parent.mkdir(parents=True, exist_ok=True)
    if kind == "text":
        text = task.get("result_text") or data.get("result_text") or \
               (task.get("result") or {}).get("result_text", "")
        out.write_text(text, encoding="utf-8")
    elif urls:
        import urllib.request
        try:
            urllib.request.urlretrieve(urls[0], str(out))
        except Exception as e:
            return False, {"error": f"下载失败 {e}"}
    else:
        return False, {"error": "无结果"}
    shutil.copy2(out, cached)
    return True, {"cache": "miss", "task_id": data.get("task_id")}


def log(stage, msg):
    print(f"[{stage}] {msg}", flush=True)


def step_script(idea, n, dry, retry_errors=None):
    """★ 上下文工程：先生成结构化分镜表，再构建受约束 spec，校验不过则回灌重试。"""
    import context as CTX
    out = WORK / "script" / "script.json"
    if out.exists() and not retry_errors:
        log("1 剧本", f"复用已有剧本（{n}幕）")
        return json.loads(out.read_text(encoding="utf-8"))
    if dry:
        log("1 剧本", "[dry-run] 将生成分镜表 + 构建 spec + 校验")
        scenes = [{"id": f"s{i+1:02d}", "narration": f"第{i+1}幕旁白",
                   "subtitle": f"字幕{i+1}", "visual": "画面描述",
                   "shot_type": "中景", "camera_move": "缓慢推近",
                   "lighting": "柔和自然光", "motion": "轻微动作"}
                  for i in range(n)]
        return CTX.build_spec(idea, "治愈", scenes)
    guard("剧本")

    # 上下文提示词：把交付标准写进 prompt（结构化分镜表 + 字段约束）
    err_hint = f"\n上一版不合格，必须修正：{retry_errors}" if retry_errors else ""
    prompt = (f"为二次元治愈风格短视频写{n}幕结构化分镜表，主题：{idea}。{err_hint}\n"
              "每幕必须包含全部字段，严格只输出JSON：\n"
              '{"scenes":[{"narration":"旁白≤30字","subtitle":"短字幕≤16字",'
              '"visual":"画面：角色外观+场景+光线+构图",'
              '"shot_type":"远景|全景|中景|近景|特写",'
              '"camera_move":"固定|缓慢推近|缓慢拉远|水平平移|跟随",'
              '"lighting":"光影描述","motion":"动作描述"}]}')
    tmp = WORK / "script" / "llm.txt"
    ok, info = generate("text", prompt, tmp, timeout=180)

    if ok:
        try:
            raw = tmp.read_text(encoding="utf-8").strip().strip("`")
            raw = raw.replace("json", "", 1).strip()
            parsed = json.loads(raw)
            scenes = []
            for i, s in enumerate(parsed.get("scenes", [])[:n]):
                scenes.append({
                    "id": f"s{i+1:02d}",
                    "narration": s.get("narration", "")[:30],
                    "subtitle": s.get("subtitle", "")[:16],
                    "visual": s.get("visual", "")[:200],
                    "shot_type": s.get("shot_type", "中景"),
                    "camera_move": s.get("camera_move", "缓慢推近"),
                    "lighting": s.get("lighting", "柔和自然光"),
                    "motion": s.get("motion", "轻微动作"),
                })
        except Exception as e:
            ok, scenes = False, []
            log("1 剧本", f"解析失败: {e}")
    if not ok:
        log("1 剧本", f"云端失败({str(info)[:50]})，降级本地模板")
        scenes = [{"id": f"s{i+1:02d}", "narration": f"{idea}。第{i+1}幕。",
                   "subtitle": f"第{i+1}幕", "visual": f"第{i+1}幕画面",
                   "shot_type": "中景", "camera_move": "缓慢推近",
                   "lighting": "柔和自然光", "motion": "轻微动作"}
                  for i in range(n)]

    spec = CTX.build_spec(idea, "治愈", scenes)
    errors = CTX.validate_spec(spec)
    if errors:
        log("1 剧本", f"校验失败 {len(errors)} 项: {errors[:2]}")
        if retry_errors is None:
            # 回灌重试一次（把错误写进 prompt）
            return step_script(idea, n, dry, retry_errors=errors[:5])
    CTX.save(spec)
    out.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    log("1 剧本", f"{len(scenes)}幕，spec校验={'通过' if not errors else '带警告'}，"
                  f"backend={'cloud' if ok else 'local'}")
    return spec


def step_images(script, dry):
    """每幕生成一张分镜图（云端 image）。"""
    outs = []
    for sc in script["scenes"]:
        out = WORK / "image" / f"{sc['id']}.png"
        outs.append(out)
        if out.exists():
            log("2 图片", f"{sc['id']} 复用已有")
            continue
        if dry:
            log("2 图片", f"[dry-run] {sc['id']} 将调用 image 模型")
            continue
        guard(f"图片 {sc['id']}")
        # ★ 从 spec 构建：风格锚 + 角色稳定描述（逐字复制，不简写）+ 景别/光影
        import context as CTX
        prompt = CTX.image_prompt(script, sc)
        ok, info = generate("image", prompt, out, params={"ratio": "9:16"}, timeout=300)
        log("2 图片", f"{sc['id']} {'OK' if ok else '失败:' + str(info)[:60]}")
    return outs


def upload_asset(path, name):
    """上传本地素材到 Updream，返回可用于生成引用的 URL。不花积分。"""
    cache = CACHE / f"asset_{hashlib.md5((str(path) + name).encode()).hexdigest()[:16]}.txt"
    if cache.exists():
        return cache.read_text(encoding="utf-8").strip()
    d = cli(["asset", "upload", str(path), "--type", "image",
             "--name", name, "--project", PROJECT], timeout=180)
    if not d.get("ok"):
        return None
    data = d.get("data") or {}
    url = (data.get("asset") or {}).get("url") or data.get("url")
    if url:
        cache.write_text(url, encoding="utf-8")
    return url


def motion_prompt(sc, spec=None):
    """视频 prompt 只描述动作/运镜——画面内容由首帧分镜图决定。
    这样剧本→分镜→视频三者用同一视觉，消除割裂感。"""
    import context as CTX
    spec = spec or CTX.load() or {}
    # ★ 用 spec 的运镜词表约束，强调首帧角色锁定（防止跨镜头漂移）
    return CTX.video_prompt(spec, sc)


def step_videos(script, dry):
    """★ 图生视频：上传分镜图作首帧，视频从分镜画面长出来（消除割裂感）。"""
    outs = []
    for i, sc in enumerate(script["scenes"]):
        out = WORK / "video" / f"{sc['id']}.mp4"
        outs.append(out)
        if out.exists():
            log("3 视频", f"{sc['id']} 复用已有")
            continue
        if dry:
            log("3 视频", f"[dry-run] {sc['id']} 将以分镜图为首帧生成")
            continue
        guard(f"视频 {sc['id']}")
        img = WORK / "image" / f"{sc['id']}.png"
        prompt = motion_prompt(sc, script)
        ok, info = False, {}

        # 优先图生视频：上传分镜图 → image_to_video
        if img.exists():
            url = upload_asset(img, f"{sc['id']}_ storyboard.png".replace(" ", ""))
            if url:
                log("3 视频", f"{sc['id']} 已上传分镜图，图生视频")
                params = {"duration": 4, "aspect_ratio": "9:16", "resolution": "720p",
                          "image": url}
                ok, info = generate("video", prompt, out, params=params,
                                    timeout=600, model=MODELS["video"])
                if not ok:
                    ok, info = generate("video", prompt, out, params=params,
                                        timeout=600, model=MODELS["video_alt"])

        # 降级 1：纯文生视频（不带首帧）
        if not ok:
            log("3 视频", f"{sc['id']} 图生视频失败({str(info)[:40]})，试文生视频")
            ok, info = generate("video", prompt, out,
                                params={"duration": 4, "aspect_ratio": "9:16",
                                        "resolution": "720p"},
                                timeout=600, model=MODELS["video"])

        # 降级 2：分镜图静态视频（本地，不花积分）
        if not ok and img.exists():
            subprocess.run([FFMPEG, "-y", "-loop", "1", "-i", str(img), "-t", "4",
                            "-r", "24", "-vf", "scale=540:960", "-pix_fmt", "yuv420p",
                            str(out)], check=True, capture_output=True)
            log("3 视频", f"{sc['id']} 降级为分镜图静态视频")
        else:
            log("3 视频", f"{sc['id']} {'图生视频 OK' if ok else '跳过'}")
    return outs


def step_audio(script, dry):
    """云端配音（失败降级 edge-tts）+ 云音乐（失败降级静音）。"""
    voices = []
    for sc in script["scenes"]:
        out = WORK / "audio" / f"{sc['id']}.mp3"
        voices.append(out)
        if out.exists():
            continue
        if dry:
            continue
        guard(f"配音 {sc['id']}")
        ok, info = generate("audio", sc["narration"], out, timeout=300)
        if not ok:
            # 降级 edge-tts（走 videodemo 的依赖）
            sys.path.insert(0, r".\videodemo\_deps")
            import asyncio
            import edge_tts
            asyncio.run(edge_tts.Communicate(sc["narration"], "zh-CN-XiaoxiaoNeural").save(str(out)))
            log("4 配音", f"{sc['id']} 降级 edge-tts")
        else:
            log("4 配音", f"{sc['id']} 云端 OK")
    return voices


def align_to_audio(video, audio, out):
    """按配音真实时长调整视频长度（音画对齐）。
    ★ 只在 0.7~1.4 倍内慢放/加速，超出则裁剪或冻结末帧——避免画面失真。"""
    vdur = probe_dur(video)
    adur = probe_dur(audio)
    if not vdur or not adur:
        shutil.copy2(video, out)
        return out
    ratio = adur / vdur
    if 0.7 <= ratio <= 1.4:
        # 小范围调速：画面自然
        cmd = [FFMPEG, "-y", "-i", str(video), "-vf", f"setpts={ratio:.4f}*PTS", "-an"]
    elif ratio > 1.4:
        # 配音远长于画面：保留原速，末帧冻结补齐（tpad）
        pad = adur - vdur
        cmd = [FFMPEG, "-y", "-i", str(video),
               "-vf", f"tpad=stop_mode=clone:stop_duration={pad:.2f}", "-an"]
    else:
        # 配音远短于画面：裁剪画面
        cmd = [FFMPEG, "-y", "-i", str(video), "-t", f"{adur:.2f}", "-an"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)
    return out


def probe_dur(p):
    r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def step_compose(script, dry=False, with_video=True):
    """本地轻量封装：视频片段拼接 + 旁白混音 + 调色（不渲染画面）。"""
    if dry:
        log("5 合成", "[dry-run] 将拼接云端片段")
        return None
    if with_video:
        valid = [v for v in step_videos(script, False) if v.exists()]
    else:
        # 跳过视频：用云端分镜图本地生成静态视频（不花积分）
        valid = []
        for sc in script["scenes"]:
            img = WORK / "image" / f"{sc['id']}.png"
            out = WORK / "video" / f"{sc['id']}_static.mp4"
            if img.exists() and not out.exists():
                subprocess.run([FFMPEG, "-y", "-loop", "1", "-i", str(img), "-t", "4",
                                "-r", "24", "-vf", "scale=540:960", "-pix_fmt", "yuv420p",
                                str(out)], check=True, capture_output=True)
            if out.exists():
                valid.append(out)
    if not valid:
        log("5 合成", "无可用视频片段，终止")
        return None
    # ★ 字幕烧录：每幕烧自己的字幕，保证画面/字幕/旁白三者对齐。
    # 用 ASS 字幕（libass）而非 drawtext——本机 ffmpeg 缺 fontconfig，drawtext 会报错。
    def make_ass(text, path):
        safe = text.replace("\n", " ").replace("{", "").replace("}", "")
        path.write_text(
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 720\nPlayResY: 1280\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
            "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,Microsoft YaHei,44,&H00FFFFFF,&H00000000,&H80000000,"
            "-1,0,0,0,100,100,0,0,3,2,0,2,20,20,90,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, "
            "MarginV, Effect, Text\n"
            f"Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,{safe}\n",
            encoding="utf-8")

    subtitled = []
    for idx, v in enumerate(valid):
        sc = script["scenes"][min(idx, len(script["scenes"]) - 1)]
        ass = WORK / "final" / f"sub_{idx:02d}.ass"
        make_ass(sc.get("subtitle", "")[:16], ass)
        ass_path = str(ass).replace("\\", "/").replace(":", r"\\:")
        # ★ 先按配音真实时长对齐（音画同步），再烧字幕
        voice = WORK / "audio" / f"{sc['id']}.mp3"
        src = v
        if voice.exists():
            aligned = WORK / "final" / f"aligned_{idx:02d}.mp4"
            align_to_audio(v, voice, aligned)
            src = aligned
        sv = WORK / "final" / f"sub_{idx:02d}.mp4"
        vf = (f"ass={ass_path},eq=contrast=1.05:saturation=1.05,vignette=PI/8")
        subprocess.run([FFMPEG, "-y", "-i", str(src), "-vf", vf, "-an",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                        "-pix_fmt", "yuv420p", str(sv)], check=True, capture_output=True)
        subtitled.append(sv)
    valid = subtitled

    lst = WORK / "final" / "concat.txt"
    lines = []
    durations = []
    for v in valid:
        d = probe_dur(v) or 4.0
        durations.append(d)
        lines += [f"file '{v}'", f"duration {d:.3f}"]
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # 旁白
    voices = [a for a in step_audio(script, False) if a.exists()]
    narration = WORK / "audio" / "narration.mp3"
    if voices:
        vl = WORK / "audio" / "vlist.txt"
        vl.write_text("".join(f"file '{v}'\n" for v in voices), encoding="utf-8")
        subprocess.run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(vl),
                        "-c", "copy", str(narration)], check=True, capture_output=True)
    out = WORK / "final" / "cloud_video.mp4"
    cmd = [FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(lst)]
    if narration.exists():
        cmd += ["-i", str(narration), "-filter_complex", "[1:a]volume=1.0[a]", "-map", "0:v", "-map", "[a]"]
    cmd += ["-t", str(sum(durations)), "-c:v", "copy",
            "-c:a", "aac", "-b:a", "128k", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)

    # 交付到统一目录
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = DELIVER / "成片" / "cloudflow" / f"cloud_{run_id}.mp4"
    shutil.copy2(out, dst)
    shutil.copy2(out, DELIVER / "成片" / "cloudflow" / "latest.mp4")
    (STATE / "last_run.json").write_text(
        json.dumps({"run_id": run_id, "output": str(dst),
                    "scenes": len(script["scenes"]), "balance_after": balance()},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    log("5 合成", f"完成 -> {dst}")
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("idea", nargs="?", default="一个夏日祭的二次元治愈故事")
    ap.add_argument("--steps", type=int, default=4, help="幕数（每幕=1图+1视频，控制成本）")
    ap.add_argument("--dry-run", action="store_true", help="只规划不调用（不花钱）")
    ap.add_argument("--skip-video", action="store_true", help="跳过视频生成，只出图+配音")
    args = ap.parse_args()

    print(f"cloudflow — 云端视频工作流 | 想法: {args.idea} | 幕数: {args.steps}")
    if not args.dry_run:
        print(f"当前余额: {balance()} 积分 | 预算守卫阈值: {MIN_CREDITS}")
    script = step_script(args.idea, args.steps, args.dry_run)
    step_images(script, args.dry_run)
    if not args.skip_video:
        step_videos(script, args.dry_run)
    step_audio(script, args.dry_run)
    out = step_compose(script, args.dry_run, with_video=not args.skip_video)
    print(f"\n{'[dry-run] 规划完成' if args.dry_run else '完成: ' + str(out)}")


if __name__ == "__main__":
    main()
