"""animeflow 程序化绘制原语：原创二次元角色/场景/分镜/关键帧。
所有绘制都是确定性的（seed 控制），不用任何现成 IP 素材。
"""
import hashlib
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from config import W, H, FONT, STYLE_TAGS, DEFAULT_STYLE


def font(size, bold=False):
    try:
        return ImageFont.truetype(str(FONT), size)
    except Exception:
        return ImageFont.load_default()


def seed_of(text):
    return int.from_bytes(hashlib.md5(text.encode()).digest()[:8], "big")


def rgb(hexs):
    h = hexs.lstrip("#")
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))


def style_of(text):
    """从用户想法中提取风格标签（关键词匹配，原创参数生成）。"""
    for k in STYLE_TAGS:
        if k in text:
            return k
    alt = {"燃": "热血", "战斗": "热血", "温柔": "治愈", "校园": "日常",
           "宇宙": "科幻", "机械": "科幻", "推理": "悬疑", "可爱": "治愈"}
    for k, v in alt.items():
        if k in text:
            return v
    return DEFAULT_STYLE


def gradient_bg(size, top, bottom):
    w, h = size
    im = Image.new("RGB", size)
    d = ImageDraw.Draw(im)
    for y in range(h):
        r = y / max(1, h - 1)
        c = tuple(int(top[i] * (1 - r) + bottom[i] * r) for i in range(3))
        d.line([(0, y), (w, y)], fill=c)
    return im


def draw_character(seed, palette, size=(300, 420), expression="calm"):
    """原创角色立绘：程序化生成发型/五官/服装，不同 seed 不同角色。"""
    rnd = random.Random(seed)
    w, h = size
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    hair = rgb(palette[0]); skin = (255, 224, 196); cloth = rgb(palette[2])
    accent = rgb(palette[3])

    # 身体（和服/制服轮廓）
    d.polygon([(w*0.2, h), (w*0.35, h*0.62), (w*0.65, h*0.62), (w*0.8, h)],
              fill=cloth, outline=(40, 40, 60), width=2)
    d.polygon([(w*0.5, h*0.62), (w*0.38, h), (w*0.62, h)], fill=accent)

    # 脸
    cx, cy = w//2, int(h*0.38)
    d.ellipse([cx-58, cy-70, cx+58, cy+70], fill=skin, outline=(60, 50, 50), width=2)

    # 眼睛（表情影响）
    eye_y = cy - 5
    for ex in (cx-26, cx+26):
        if expression == "happy":
            d.arc([ex-14, eye_y-12, ex+14, eye_y+12], 190, 350, fill=(40, 40, 60), width=3)
        else:
            d.ellipse([ex-12, eye_y-10, ex+12, eye_y+10], fill=(255, 255, 255),
                      outline=(40, 40, 60), width=2)
            d.ellipse([ex-5, eye_y-6, ex+5, eye_y+8], fill=(60, 80, 140))
            d.ellipse([ex-2, eye_y-3, ex+2, eye_y+2], fill=(255, 255, 255))
    # 嘴
    if expression == "happy":
        d.arc([cx-14, cy+24, cx+14, cy+40], 10, 170, fill=(180, 80, 90), width=3)
    else:
        d.line([cx-8, cy+30, cx+8, cy+30], fill=(180, 80, 90), width=2)

    # 头发（发型由 seed 决定）。关键：头顶只覆盖额头以上，五官区(cy-30~cy+50)留空
    hair_style = rnd.randint(0, 2)
    if hair_style == 0:     # 双马尾
        d.ellipse([cx-70, cy-100, cx+70, cy-42], fill=hair)
        d.ellipse([cx-105, cy-60, cx-65, cy+40], fill=hair)
        d.ellipse([cx+65, cy-60, cx+105, cy+40], fill=hair)
    elif hair_style == 1:   # 长发
        d.ellipse([cx-72, cy-100, cx+72, cy-42], fill=hair)
        d.polygon([(cx-72, cy-30), (cx-60, h*0.7), (cx-30, h*0.7), (cx-40, cy-30)], fill=hair)
        d.polygon([(cx+72, cy-30), (cx+60, h*0.7), (cx+30, h*0.7), (cx+40, cy-30)], fill=hair)
    else:                   # 短发
        d.ellipse([cx-68, cy-98, cx+68, cy-45], fill=hair)
        d.polygon([(cx-68, cy-45), (cx-85, cy+10), (cx-55, cy-30)], fill=hair)
        d.polygon([(cx+68, cy-45), (cx+85, cy+10), (cx+55, cy-30)], fill=hair)
    # 刘海（只到眉毛位置，不遮眼）
    d.polygon([(cx-60, cy-55), (cx+60, cy-55), (cx+45, cy-38), (cx+15, cy-48),
               (cx-15, cy-36), (cx-45, cy-46)], fill=hair)
    # 发饰
    d.ellipse([cx+40, cy-85, cx+58, cy-67], fill=accent, outline=(255,255,255), width=2)
    return im


def draw_character_sheet(text, out_path):
    """人设图：角色立绘 + 名称 + 风格标签 + 三视图姿态。"""
    style = style_of(text)
    pal = STYLE_TAGS[style]["palette"]
    seed = seed_of(text)
    im = gradient_bg((W, H), rgb(pal[1]), rgb(pal[3]))
    d = ImageDraw.Draw(im)

    d.text((30, 30), "角色设定 / CHARACTER SHEET", font=font(24, True), fill=(30, 30, 50))
    d.text((30, 62), f"风格: {style} | seed: {seed % 10000}", font=font(18), fill=(60, 60, 80))

    # 主立绘
    ch = draw_character(seed, pal, size=(300, 420), expression="calm")
    im.paste(ch, (W//2 - 150, 120), ch)

    # 表情小图（喜/惊）
    for i, (expr, label) in enumerate([("happy", "喜"), ("calm", "惊")]):
        c = draw_character(seed + i, pal, size=(110, 154), expression=expr)
        c = c.resize((110, 154))
        im.paste(c, (40 + i * 130, 560), c)
        d.text((80 + i * 130, 720), label, font=font(18), fill=(40, 40, 60))

    d.text((30, H - 60), "原创角色 · 程序化生成（不临摹任何现有作品）",
           font=font(16), fill=(90, 90, 110))
    im.save(out_path)
    return str(out_path), style


def draw_storyboard(scene, idx, style, out_path):
    """分镜图：四个画格， Thompson 式分镜草图（线稿 + 简单上色）。"""
    pal = STYLE_TAGS[style]["palette"]
    im = gradient_bg((W, H), rgb(pal[0]), rgb(pal[1]))
    d = ImageDraw.Draw(im)
    d.text((20, 18), f"分镜 STORYBOARD #{idx+1}", font=font(22, True), fill=(30, 30, 50))
    panels = [(20, 60, 260, 290), (280, 60, 520, 290),
              (20, 310, 260, 540), (280, 310, 520, 540)]
    for j, (x0, y0, x1, y1) in enumerate(panels):
        d.rectangle([x0, y0, x1, y1], fill=(250, 248, 240), outline=(40, 40, 60), width=3)
        cx, cy = (x0+x1)//2, (y0+y1)//2
        if j == 0:      # 远景：天空 + 地面
            d.rectangle([x0+5, y0+5, x1-5, cy], fill=rgb(pal[2]))
            d.rectangle([x0+5, cy, x1-5, y1-5], fill=rgb(pal[3]))
            d.ellipse([cx-20, cy-40, cx+20, cy], fill=(255, 255, 200))
        elif j == 1:    # 中景：角色
            ch = draw_character(seed_of(scene.get("narration", "")) + j, pal,
                                size=(120, 168), expression="happy")
            im.paste(ch, (cx-60, cy-80), ch)
        elif j == 2:    # 特写：眼睛
            d.ellipse([cx-45, cy-25, cx+45, cy+25], fill=(255, 255, 255),
                      outline=(40, 40, 60), width=2)
            d.ellipse([cx-15, cy-18, cx+15, cy+18], fill=rgb(pal[0]))
        else:           # 动作：速度线
            for k in range(8):
                d.line([(x0+10, y0+20+k*28), (x1-10, y0+10+k*28)],
                       fill=rgb(pal[0]), width=2)
        d.text((x0+8, y1-28), scene.get("subtitle", "")[:10],
               font=font(14), fill=(40, 40, 60))
    d.text((20, H - 40), f"场景: {scene.get('id','')} | {scene.get('narration','')[:20]}",
           font=font(16), fill=(40, 40, 60))
    im.save(out_path)
    return str(out_path)


def draw_fireworks(im, t, seed):
    """夏日祭夜空：确定性烟花绽放（t 控制绽放进度）。"""
    d = ImageDraw.Draw(im)
    import random
    rnd = random.Random(seed)
    colors = [(255, 130, 160), (255, 220, 120), (140, 200, 255),
              (200, 150, 255), (255, 180, 100)]
    for k in range(4):
        cx = 70 + rnd.randint(0, W - 140)
        cy = 90 + rnd.randint(0, 320)
        phase = (t * 0.8 + k * 0.27) % 1.0          # 每朵烟花独立绽放
        radius = int(6 + phase * 70)
        col = colors[k % len(colors)]
        if phase > 0.92:                            # 尾段淡出
            continue
        for a in range(0, 360, 20):
            rad = math.radians(a)
            ex = cx + int(radius * math.cos(rad))
            ey = cy + int(radius * math.sin(rad))
            d.line([(cx + int(radius*0.3)*math.cos(rad), cy + int(radius*0.3)*math.sin(rad)),
                    (ex, ey)], fill=col, width=2)
            d.ellipse([ex-2, ey-2, ex+2, ey+2], fill=(255, 255, 255))
    # 夜空中的星星
    for i in range(30):
        sx = rnd.randint(0, W); sy = rnd.randint(0, 400)
        d.point((sx, sy), fill=(220, 230, 255))
    # 远处祭典灯笼剪影
    for i in range(8):
        lx = i * 75 + 20
        d.ellipse([lx, H-300, lx+24, H-270], fill=(255, 160, 90))
        d.line([(lx+12, H-270), (lx+12, H-255)], fill=(120, 60, 40), width=2)


def draw_keyframe(scene, idx, style, t, out_path):
    """关键帧原画：角色 + 场景 + 光影，t 决定动作姿态。
    根据旁白关键词自动切换场景（夏日祭/烟花 → 夜空烟花）。"""
    narration = scene.get("narration", "")
    night = any(k in narration for k in ("烟花", "夏夜", "祭典", "夜空", "烟火"))
    pal = STYLE_TAGS[style]["palette"]
    if night:
        im = gradient_bg((W, H), (14, 18, 48), (45, 25, 70))
    else:
        im = gradient_bg((W, H), rgb(pal[1]), rgb(pal[3]))
    d = ImageDraw.Draw(im)

    if night:
        draw_fireworks(im, t, seed_of(narration))
    else:
        # 背景元素：远景建筑/云（确定性）
        for i in range(6):
            bx = (i * 110 + int(t * 40)) % (W + 100) - 50
            bh = 120 + (i % 3) * 60
            d.rectangle([bx, H - 260 - bh, bx + 80, H - 260],
                        fill=rgb(pal[2]), outline=(40, 40, 60), width=2)
        d.ellipse([W - 140, 80, W - 60, 160], fill=(255, 250, 210))

    # 角色：t 决定轻微位移（动作）
    bob = int(12 * math.sin(t * 2))
    ch = draw_character(seed_of(scene.get("narration", "")), pal,
                        size=(320, 450), expression="happy" if idx % 2 == 0 else "calm")
    im.paste(ch, (W//2 - 160 + bob, H - 500), ch)

    # 光影：赛璐璐阴影层
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    sd.polygon([(0, H), (W, H), (W, H - 180), (0, H - 260)], fill=(20, 20, 40, 60))
    im = Image.alpha_composite(im.convert("RGBA"), shade).convert("RGB")
    d = ImageDraw.Draw(im)

    # 字幕
    d.rounded_rectangle([30, H - 200, W - 30, H - 100], radius=14,
                        fill=(15, 15, 30))
    txt = scene.get("subtitle", "")
    d.text((W//2 - d.textlength(txt, font=font(30))//2, H - 165),
           txt, font=font(30), fill=(255, 255, 255))
    im.save(out_path)
    return str(out_path)
