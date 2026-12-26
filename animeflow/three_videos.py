"""一次生成 3 个不同种类的二次元视频。

三个主题对应三种风格：
  1. 治愈日常 —— 樱花下的约定（柔和粉绿）
  2. 热血科幻 —— 机甲少女的最后一战（高饱和撞色）
  3. 悬疑推理 —— 雨夜侦探（冷暗色调）

每个视频独立产物子目录：08_final/<slug>/，中间帧放 05/06 的 <slug>/ 子目录。
"""
import asyncio
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw

import config as C
import draw as D

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "videodemo" / "_deps"))

THEMES = [
    {
        "slug": "sakura_promise",
        "title": "樱花下的约定",
        "style": "治愈",
        "scenes": [
            ("樱花飘落的午后，我们在树下相遇。", "初次相遇", "warm"),
            ("你说，明年还要在这里见面。", "明年的约定", "warm"),
            ("风吹过，花瓣落满你的肩头。", "花瓣与风", "soft"),
            ("我会记得这个约定，一直记得。", "我会记得", "warm"),
        ],
        "voice": "zh-CN-XiaoxiaoNeural", "rate": "-5%",
    },
    {
        "slug": "mecha_last_battle",
        "title": "机甲少女的最后一战",
        "style": "热血",
        "scenes": [
            ("警报响了，城市上空裂开一道红光。", "最后的警报", "intense"),
            ("我握紧操纵杆，机甲的心跳与我同步。", "同步启动", "intense"),
            ("这一击，是为了所有人的明天。", "全力一击", "climax"),
            ("晨光升起，战斗终于结束了。", "黎明", "warm"),
        ],
        "voice": "zh-CN-YunxiNeural", "rate": "+5%",
    },
    {
        "slug": "rainy_detective",
        "title": "雨夜侦探",
        "style": "悬疑",
        "scenes": [
            ("雨夜里，一封没有署名的信送到我桌上。", "匿名信", "dark"),
            ("字迹陌生，却写着只有我知道的秘密。", "熟悉的秘密", "dark"),
            ("窗外的黑影一闪而过。", "窗外黑影", "tense"),
            ("真相，就藏在下一场雨里。", "下一场雨", "dark"),
        ],
        "voice": "zh-CN-YunjianNeural", "rate": "-10%",
    },
]
DUR = 4.0


def mood_palette(mood, style):
    if style == "治愈":
        base = {"warm": ((250, 225, 230), (255, 245, 220)),
                "soft": ((230, 240, 220), (200, 225, 210))}[mood]
    elif style == "热血":
        base = {"intense": ((120, 30, 40), (60, 20, 50)),
                "climax": ((200, 80, 30), (100, 20, 60)),
                "warm": ((255, 180, 100), (200, 120, 150))}[mood]
    else:
        base = {"dark": ((25, 28, 40), (15, 18, 30)),
                "tense": ((40, 35, 55), (20, 22, 38))}[mood]
    return base


def render_frame(theme, sc, t, out):
    style = theme["style"]
    top, bot = mood_palette(sc[2], style)
    im = D.gradient_bg((C.W, C.H), top, bot)
    d = ImageDraw.Draw(im)

    # 风格化背景元素
    if style == "治愈":
        for i in range(18):
            px = (i * 71 + int(t * 60)) % (C.W + 40) - 20
            py = (i * 97) % C.H
            d.ellipse([px, py, px + 8, py + 8], fill=(255, 200, 215))
    elif style == "热血":
        for k in range(10):
            d.line([(C.W//2, C.H//2), (k * 90, 0)], fill=(255, 120, 60), width=2)
    else:
        for k in range(60):
            px = (k * 37) % C.W
            py = (k * 53 + int(t * 200)) % C.H
            d.line([(px, py), (px - 4, py + 16)], fill=(90, 100, 130), width=1)

    # 角色
    pal = D.STYLE_TAGS[style]["palette"]
    ch = D.draw_character(D.seed_of(theme["slug"] + sc[0]), pal,
                          size=(320, 450), expression="happy" if style != "悬疑" else "calm")
    bob = int(10 * __import__("math").sin(t * 3))
    im.paste(ch, (C.W//2 - 160 + bob, C.H - 640), ch)

    # 字幕
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([25, C.H - 200, C.W - 25, C.H - 100], radius=14, fill=(10, 10, 22))
    txt = sc[1]
    d.text((C.W//2 - d.textlength(txt, font=D.font(30))//2, C.H - 165),
           txt, font=D.font(30), fill=(255, 255, 255))
    # 标题颜色按背景明暗适配（浅色背景用深色字，暗色背景用浅色字）
    title_color = (40, 40, 60) if style == "治愈" else (240, 240, 250)
    d.text((30, 40), f"{theme['title']} · {style}", font=D.font(20), fill=title_color)
    im.save(out)


async def tts(text, out, voice, rate):
    import edge_tts
    await edge_tts.Communicate(text, voice, rate=rate).save(str(out))


def make_one(theme):
    slug = theme["slug"]
    print(f"\n=== {theme['title']} ({theme['style']}) ===", flush=True)
    # 目录
    ib = C.DIRS["inbetween"] / slug; ib.mkdir(parents=True, exist_ok=True)
    rd = C.DIRS["render"] / slug; rd.mkdir(parents=True, exist_ok=True)
    au = C.DIRS["audio"] / slug; au.mkdir(parents=True, exist_ok=True)
    fn = C.DIRS["final"] / slug; fn.mkdir(parents=True, exist_ok=True)

    # 关键帧+补帧
    jobs = []
    for si, sc in enumerate(theme["scenes"]):
        kfs = []
        for k, t in enumerate([0.0, 1.0]):
            p = C.DIRS["keyframe"] / f"{slug}_{si}_{k}.png"
            render_frame(theme, sc, t, p)
            kfs.append(Image.open(p).convert("RGB"))
        n = int(DUR * C.FPS)
        for i in range(n):
            a = i / (n - 1)
            jobs.append((Image.blend(kfs[0], kfs[1], a), ib / f"{si}_{i:04d}.png"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda j: j[0].save(j[1]), jobs))
    print(f"  补帧 {len(jobs)} 帧", flush=True)

    # 调色渲染（简化：仅统一饱和，输出到独立子目录）
    def tone(src):
        from PIL import ImageEnhance
        im = Image.open(src).convert("RGB")
        im = ImageEnhance.Color(im).enhance(1.05)
        im.save(rd / src.name)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(tone, sorted(ib.glob("*.png"))))

    # 配音（并行）
    async def audios():
        tasks = [tts(sc[0], au / f"{i}.mp3", theme["voice"], theme["rate"])
                 for i, sc in enumerate(theme["scenes"])]
        await asyncio.gather(*tasks)
    asyncio.run(audios())
    lst = au / "concat.txt"
    lst.write_text("".join(f"file '{au / f'{i}.mp3'}'\n"
                           for i in range(len(theme["scenes"]))), encoding="utf-8")
    narration = au / "narration.mp3"
    subprocess.run([str(C.FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c", "copy", str(narration)], check=True, capture_output=True)

    # 帧列表
    fl = fn / "frames.txt"
    lines = []
    for si in range(len(theme["scenes"])):
        for i in range(int(DUR * C.FPS)):
            lines.append(f"file '{rd / f'{si}_{i:04d}.png'}'")
            lines.append(f"duration {1/C.FPS}")
    fl.write_text("\n".join(lines) + "\n", encoding="utf-8")

    total = DUR * len(theme["scenes"])
    out = fn / "video.mp4"
    subprocess.run([str(C.FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(fl),
                    "-i", str(narration),
                    "-vf", "eq=contrast=1.05:saturation=1.08,vignette=PI/8",
                    "-t", str(total), "-c:v", "h264_amf", "-b:v", "1200k",
                    "-maxrate", "1800k", "-bufsize", "2400k", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", str(out)],
                   check=True, capture_output=True)
    subprocess.run([str(C.FFMPEG), "-y", "-i", str(out), "-vf", "select=eq(n\\,50)",
                    "-frames:v", "1", "-update", "1", str(fn / "cover.png")],
                   check=True, capture_output=True)
    print(f"  完成: {out} ({total}s)", flush=True)
    return out


if __name__ == "__main__":
    print("生成 3 个不同种类的二次元视频", flush=True)
    results = [make_one(t) for t in THEMES]
    print("\n全部完成:", flush=True)
    for r in results:
        print(f"  {r}", flush=True)
