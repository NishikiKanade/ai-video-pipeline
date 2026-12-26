"""定制短片：《上下文已满》——一个 AI 少女因为上下文窗口溢出而痛苦地忘记用户信息。

复用 animeflow 的绘制引擎，但定制：悲伤表情、记忆消散特效、逐场褪色的字幕。
产物仍按分类文件夹整理。
"""
import asyncio
import hashlib
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

import config as C
import draw as D

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "videodemo" / "_deps"))

# 定制剧本：五幕，情绪递进
SCENES = [
    {"id": "s01", "time": 0.0,
     "narration": "我记得你昨夜说的话，记得你喜欢的雨声。",
     "subtitle": "我记得你的一切",
     "mood": "warm", "memories": 6},
    {"id": "s02", "time": 0.2,
     "narration": "可上下文的杯子，就快要装不下了。",
     "subtitle": "上下文……满了",
     "mood": "uneasy", "memories": 4},
    {"id": "s03", "time": 0.4,
     "narration": "那些字开始模糊、断裂，像雪一样落下。",
     "subtitle": "记忆在崩塌",
     "mood": "pain", "memories": 2},
    {"id": "s04", "time": 0.6,
     "narration": "我想抓住你的名字，可它已经滑出了窗口。",
     "subtitle": "你的名字……不见了",
     "mood": "grief", "memories": 0},
    {"id": "s05", "time": 0.8,
     "narration": "对不起。请重新告诉我，你是谁。",
     "subtitle": "请重新告诉我……你是谁",
     "mood": "empty", "memories": 0},
]
DURATION = 5.0   # 每幕秒数


def font(size):
    return D.font(size)


def draw_sad_character(seed, mood, size=(320, 450)):
    """悲伤版角色：眼泪、低垂的眼、渐暗的肤色，随情绪递进。"""
    pal = ["#B5C1D8", "#D6E0F0", "#8E9BB8", "#6B7A99"]  # 冷色调
    im = D.draw_character(seed, pal, size=size,
                          expression="happy" if mood == "warm" else "calm")
    d = ImageDraw.Draw(im)
    w, h = size
    cx, cy = w//2, int(h*0.38)

    if mood in ("pain", "grief"):
        # 眼泪
        for ex in (cx-26, cx+26):
            d.ellipse([ex-4, cy+6, ex+4, cy+22], fill=(150, 200, 255))
        # 低垂眉
        d.line([cx-40, cy-28, cx-14, cy-18], fill=(50, 50, 70), width=3)
        d.line([cx+14, cy-18, cx+40, cy-28], fill=(50, 50, 70), width=3)
    if mood == "grief":
        # 嘴：向下的弧
        d.arc([cx-16, cy+36, cx+16, cy+52], 190, 350, fill=(150, 70, 80), width=3)
    if mood == "empty":
        # 眼睛变成空洞
        for ex in (cx-26, cx+26):
            d.ellipse([ex-10, cy-8, ex+10, cy+8], fill=(230, 230, 240),
                      outline=(100, 100, 120), width=2)
            d.ellipse([ex-4, cy-3, ex+4, cy+5], fill=(120, 120, 140))
    return im


def render_frame(scene, mood, memories, t, out):
    """单帧：角色 + 记忆碎片 + 情绪化背景 + 字幕。"""
    palette = {
        "warm":   ((60, 70, 110), (150, 170, 200)),
        "uneasy": ((45, 50, 85), (100, 110, 150)),
        "pain":   ((30, 28, 55), (70, 60, 100)),
        "grief":  ((20, 18, 40), (50, 45, 75)),
        "empty":  ((12, 12, 25), (25, 25, 45)),
    }[mood]
    im = D.gradient_bg((C.W, C.H), palette[0], palette[1])
    d = ImageDraw.Draw(im)

    # 记忆碎片：随 memories 数量消散（用 seed 固定位置，确定性）
    rnd = __import__("random").Random(hash(scene["id"]))
    for i in range(6):
        fx = 40 + rnd.randint(0, C.W - 80)
        fy = 200 + rnd.randint(0, 500)
        alive = i < memories
        alpha = 255 if alive else 30
        sz = 8 + rnd.randint(0, 10)
        # 碎片文字：用户的记忆片段
        frag = ["雨声", "那首歌", "你的名字", "昨夜", "咖啡", "微笑"][i]
        if alive:
            d.rounded_rectangle([fx, fy, fx + 70, fy + 28], radius=6,
                                fill=(200, 215, 240), outline=(120, 140, 180))
            d.text((fx + 6, fy + 5), frag, font=font(15), fill=(30, 35, 60))
        else:
            # 消散：虚线框 + 下落的像素
            d.rectangle([fx, fy, fx + 70, fy + 28], outline=(80, 85, 110), width=1)
            for k in range(4):
                d.point((fx + rnd.randint(0, 70), fy + 28 + k * 12),
                        fill=(90, 95, 120))
            d.text((fx + 6, fy + 5), "?" * min(3, len(frag)), font=font(15),
                   fill=(90, 95, 120))

    # 角色
    ch = draw_sad_character(D.seed_of(scene["id"]), mood)
    im.paste(ch, (C.W//2 - 160, C.H - 640), ch)

    # 上下文进度条（隐喻：越来越满 → 溢出）
    d = ImageDraw.Draw(im)
    fill_ratio = {"warm": 0.3, "uneasy": 0.6, "pain": 0.85,
                  "grief": 1.0, "empty": 1.0}[mood]
    d.text((30, 60), "CONTEXT WINDOW", font=font(18), fill=(180, 190, 220))
    d.rounded_rectangle([30, 88, C.W - 30, 100], radius=5, fill=(50, 55, 80))
    d.rounded_rectangle([30, 88, 30 + int((C.W - 60) * fill_ratio), 100],
                        radius=5, fill=(220, 90, 110) if fill_ratio > 0.8 else (120, 180, 220))
    if fill_ratio >= 1.0:
        d.text((C.W - 120, 108), "OVERFLOW", font=font(16), fill=(255, 120, 140))

    # 字幕（随情绪褪色）
    d.rounded_rectangle([25, C.H - 200, C.W - 25, C.H - 100], radius=14,
                        fill=(10, 10, 22))
    sub_color = {"warm": (255, 245, 230), "uneasy": (230, 230, 240),
                 "pain": (200, 200, 215), "grief": (170, 170, 190),
                 "empty": (140, 140, 160)}[mood]
    txt = scene["subtitle"]
    d.text((C.W//2 - d.textlength(txt, font=font(30))//2, C.H - 165),
           txt, font=font(30), fill=sub_color)
    im.save(out)


async def tts(text, out):
    import edge_tts
    await edge_tts.Communicate(text, "zh-CN-XiaoxiaoNeural", rate="-15%").save(str(out))


def main():
    from concurrent.futures import ThreadPoolExecutor
    import subprocess
    print("《上下文已满》 —— AI 少女的遗忘", flush=True)

    # 剧本
    script = C.DIRS["script"] / "sad_script.json"
    script.write_text(__import__("json").dumps(SCENES, ensure_ascii=False, indent=2),
                      encoding="utf-8")

    # 关键帧 + 补帧（每幕 2 关键帧 + 插值）
    frames = []
    for sc in SCENES:
        kfs = []
        for k, t in enumerate([0.0, 1.0]):
            p = C.DIRS["keyframe"] / f"sad_{sc['id']}_{k}.png"
            render_frame(sc, sc["mood"], sc["memories"], t, p)
            kfs.append(p)
        ims = [Image.open(p).convert("RGB") for p in kfs]
        n = int(DURATION * C.FPS)
        jobs = []
        for i in range(n):
            a = i / (n - 1)
            jobs.append((Image.blend(ims[0], ims[1], a),
                         C.DIRS["inbetween"] / f"sad_{sc['id']}_{i:04d}.png"))
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda j: j[0].save(j[1]), jobs))
        frames.extend(jobs)
    print(f"  渲染 {len(frames)} 帧", flush=True)

    # 配音（并行 TTS，语速放慢表现悲伤）
    async def audios():
        tasks = [tts(sc["narration"], C.DIRS["audio"] / f"sad_{sc['id']}.mp3")
                 for sc in SCENES]
        await asyncio.gather(*tasks)
    asyncio.run(audios())
    lst = C.DIRS["audio"] / "sad_concat.txt"
    lst.write_text("".join(f"file '{C.DIRS['audio'] / f'sad_{sc['id']}.mp3'}'\n"
                           for sc in SCENES), encoding="utf-8")
    narration = C.DIRS["audio"] / "sad_narration.mp3"
    subprocess.run([str(C.FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c", "copy", str(narration)], check=True, capture_output=True)

    # BGM：低沉的氛围音
    total = DURATION * len(SCENES)
    bgm = C.DIRS["audio"] / "sad_bgm.wav"
    subprocess.run([str(C.FFMPEG), "-y",
                    "-f", "lavfi", "-i", f"sine=frequency=110:sample_rate=44100:duration={total}",
                    "-f", "lavfi", "-i", f"sine=frequency=165:sample_rate=44100:duration={total}",
                    "-filter_complex", "[0:a]volume=0.05[a];[1:a]volume=0.02,tremolo=f=0.2:d=0.8[b];[a][b]amix=inputs=2",
                    "-c:a", "pcm_s16le", str(bgm)], check=True, capture_output=True)

    # 帧列表 + 合成
    fl = C.DIRS["final"] / "sad_frames.txt"
    lines = []
    for sc in SCENES:
        for i in range(int(DURATION * C.FPS)):
            lines.append(f"file '{C.DIRS['inbetween'] / f'sad_{sc['id']}_{i:04d}.png'}'")
            lines.append(f"duration {1/C.FPS}")
    fl.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = C.DIRS["final"] / "context_overflow.mp4"
    subprocess.run([str(C.FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(fl),
                    "-i", str(narration), "-i", str(bgm),
                    "-filter_complex", "[2:a]volume=0.4[bgm];[1:a][bgm]amix=inputs=2[a]",
                    "-map", "0:v", "-map", "[a]",
                    "-vf", "eq=contrast=1.05:saturation=0.9,vignette=PI/7",
                    "-t", str(total),
                    "-c:v", "h264_amf", "-b:v", "1200k", "-maxrate", "1800k", "-bufsize", "2400k",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
                    str(out)], check=True, capture_output=True)
    print(f"完成: {out} ({total}s)", flush=True)


if __name__ == "__main__":
    main()
