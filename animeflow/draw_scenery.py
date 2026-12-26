"""animeflow.draw_scenery — 「夏日烟花少女海边」纯 Pillow 程序化作画模块。

接口契约（供流水线/导演模块调用）：
    has_support(scene) -> bool
        scene 含 visual.location / visual.elements 时 True
    paint_frame(scene, frame_idx, fps, W=540, H=960) -> PIL.Image (RGB)
        按帧号绘制该幕完整画面；同 (scene.id, frame_idx, fps, W, H) 逐字节一致
    paint_character_sheet(W=540, H=960) -> PIL.Image (RGB)
        「夏铃」正面立绘人设图（含背影小图与色板）

帧间动画：烟花升起→绽放→消散（beat 驱动）、海浪相位、星星/光斑/水面波光闪烁、
仙女棒火星、相机缓推/平移（整幅画面随帧偏移，overscan+裁切实现）。
性能：单帧 <0.4s @540x960（numpy 渐变 + 半分辨率辉光层 + 布局 lru_cache）。
"""
from __future__ import annotations

import hashlib
import math
import random
import re
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

try:  # 复用 animeflow 配置的中文字体（同目录约定；不强制依赖）
    from config import FONT as _FONT_PATH
except Exception:
    _FONT_PATH = None

__all__ = ["has_support", "paint_frame", "paint_character_sheet"]

# ---------------------------------------------------------------- 调色板
HAIR_B, HAIR_S, HAIR_H = (44, 58, 122), (28, 38, 92), (112, 140, 214)
RIBBON = (255, 111, 145)
SKIN, SKIN_S = (255, 226, 202), (238, 188, 168)
TOP, TOP_S = (248, 250, 255), (214, 224, 242)
BLUE, BLUE_S, BLUE_D = (63, 111, 209), (40, 74, 156), (26, 48, 112)
LINE = (54, 58, 98)
FW_COLORS = (
    ((255, 199, 108), (255, 238, 186)),   # 金
    ((255, 96, 120), (255, 196, 178)),    # 绯红
    ((224, 124, 226), (252, 198, 246)),   # 粉紫
    ((120, 205, 255), (214, 242, 255)),   # 水蓝
)
SKY_DUSK = ((0.00, (26, 17, 54)), (0.30, (72, 38, 92)), (0.55, (148, 60, 96)),
            (0.78, (255, 126, 95)), (0.92, (255, 156, 106)), (1.00, (255, 184, 107)))
SKY_NIGHT = ((0.00, (7, 9, 32)), (0.42, (18, 24, 62)), (0.74, (40, 50, 100)), (1.00, (84, 96, 148)))
SEA_DUSK = ((0.00, (206, 112, 96)), (0.16, (116, 74, 102)), (0.45, (52, 62, 108)), (1.00, (16, 34, 76)))
SEA_NIGHT = ((0.00, (84, 96, 140)), (0.20, (44, 62, 110)), (0.60, (27, 59, 111)), (1.00, (13, 28, 62)))
SAND_DUSK = ((0.00, (150, 118, 108)), (0.25, (196, 158, 128)), (1.00, (238, 208, 170)))
SAND_NIGHT = ((0.00, (52, 62, 96)), (0.30, (84, 92, 118)), (1.00, (118, 116, 136)))
MARGIN = 44  # overscan 边距（相机平移空间）


# ---------------------------------------------------------------- 小工具
def _clamp(v, a, b):
    return a if v < a else (b if v > b else v)


def _smooth(t):
    return t * t * (3.0 - 2.0 * t)


def _seed_of(key: str) -> int:
    return int.from_bytes(hashlib.md5(key.encode("utf-8")).digest()[:8], "big")


@lru_cache(maxsize=64)
def _font(px: int):
    if _FONT_PATH:
        try:
            return ImageFont.truetype(_FONT_PATH, px)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=px)
    except Exception:
        return ImageFont.load_default()


def _vgradient(stops, n):
    pos = np.array([p for p, _ in stops], dtype=np.float64)
    cols = np.array([c for _, c in stops], dtype=np.float64)
    ts = np.linspace(0.0, 1.0, max(1, int(n)))
    out = np.empty((max(1, int(n)), 3), np.float64)
    for ch in range(3):
        out[:, ch] = np.interp(ts, pos, cols[:, ch])
    return out


def _norm_tokens(els):
    if els is None:
        return ()
    if isinstance(els, str):
        parts = re.split(r"[,,，、\s]+", els)
    elif isinstance(els, (list, tuple)):
        parts = [str(x) for x in els]
    else:
        parts = [str(els)]
    return tuple(t.strip().lower() for t in parts if t.strip())


def _beat_str(b):
    if b is None:
        return ""
    if isinstance(b, dict):
        return " ".join(str(v) for v in b.values())
    if isinstance(b, (list, tuple)):
        return " ".join(str(v) for v in b)
    return str(b)


def _cam_kind(s: str):
    s = (s or "").lower()
    if not s:
        return "zoom_in"
    if any(k in s for k in ("固定", "静止", "static", "none")):
        return "static"
    if any(k in s for k in ("拉", "远", "后", "pull", "out", "zoom_out")):
        return "zoom_out"
    if any(k in s for k in ("推", "近", "push", "zoom_in")):
        return "zoom_in"
    if any(k in s for k in ("左", "left")):
        return "pan_left"
    if any(k in s for k in ("右", "right")):
        return "pan_right"
    if any(k in s for k in ("上", "up", "tilt_up")):
        return "pan_up"
    if any(k in s for k in ("下", "down", "tilt_down")):
        return "pan_down"
    if "pan" in s:
        return "pan_left"
    return "zoom_in"


def _cam_parse(spec):
    if isinstance(spec, dict):
        mv = str(spec.get("motion") or spec.get("type") or spec.get("move") or "push_in")
        try:
            z = abs(float(spec.get("zoom", 0.08)))
        except Exception:
            z = 0.08
        pd = spec.get("pan") or (0, 0)
        try:
            pdx, pdy = float(pd[0]), float(pd[1])
        except Exception:
            pdx = pdy = 0.0
        return _cam_kind(mv), z, pdx, pdy
    return _cam_kind(str(spec or "")), 0.08, 0.0, 0.0


def _cam_state(kind, zamt, pdx, pdy, p):
    e = _smooth(_clamp(p, 0.0, 1.0))
    z = 1.0
    if kind == "zoom_in":
        z = 1.0 + max(0.0, zamt) * e
    elif kind == "zoom_out":
        z = 1.0 + max(0.0, zamt) * (1.0 - e)
    px = py = 0.0
    if kind == "pan_left":
        px = -36.0 * e
    elif kind == "pan_right":
        px = 36.0 * e
    elif kind == "pan_up":
        py = -25.0 * e
    elif kind == "pan_down":
        py = 25.0 * e
    px += pdx * e
    py += pdy * e
    return z, px, py


# ---------------------------------------------------------------- 烟花时间轴
def _fw_mode_of(els, beat):
    if any(k in beat for k in ("消散", "落幕", "散尽", "fade", "余韵")) and \
            ("fireworks" in els or "fireworks_launch" in els):
        return "fade"
    if ("fireworks_launch" in els) or any(k in beat for k in ("升空", "升起", "发射", "launch", "rise")):
        return "launch"
    return "bloom"


def _fw_life(mode, p):
    """主烟花时间轴：返回 (state, q)。state ∈ off/rise/bloom/hold/fade"""
    p = _clamp(p, 0.0, 1.0)
    if mode == "launch":
        if p < 0.10:
            return ("off", 0.0)
        u = (p - 0.10) / 0.90
        if u < 0.30:
            return ("rise", u / 0.30)
        if u < 0.55:
            return ("bloom", (u - 0.30) / 0.25)
        if u < 0.80:
            return ("hold", (u - 0.55) / 0.25)
        return ("fade", (u - 0.80) / 0.20)
    if mode == "bloom":
        u = p / 0.94
        if u < 0.26:
            return ("bloom", u / 0.26)
        if u < 0.60:
            return ("hold", (u - 0.26) / 0.34)
        return ("fade", min(1.0, (u - 0.60) / 0.40))
    u = min(1.0, 0.44 + p * 1.15)  # fade：开场已在盛放中段
    if u < 0.60:
        return ("hold", (u - 0.44) / 0.16)
    return ("fade", (u - 0.60) / 0.40)


def _fw_life_loop(u):
    """背景小烟花循环"""
    if u < 0.18:
        return ("rise", u / 0.18)
    if u < 0.42:
        return ("bloom", (u - 0.18) / 0.24)
    if u < 0.64:
        return ("hold", (u - 0.42) / 0.22)
    return ("fade", (u - 0.64) / 0.36)


def _fw_shape(state, q, R):
    """→ (半径, 主alpha, 下坠px)"""
    if state == "rise":
        return 0.0, 0.0, 0.0
    if state == "bloom":
        e = 1.0 - (1.0 - q) ** 2.2
        return R * (0.30 + 0.70 * e), 1.0, 8 * q
    if state == "hold":
        return R * (1.0 + 0.05 * q), 0.94, 12 + 10 * q
    return R * (1.06 + 0.10 * q), (1.0 - q) ** 1.5, 24 + 46 * q


def _mk_fw(rng: random.Random, RW, RH, hz, big):
    ax = RW * (0.24 + rng.random() * 0.52)
    ay = hz * (0.16 + rng.random() * 0.30)
    R = (RH * (0.185 if big else 0.105)) * (0.85 + rng.random() * 0.30)
    ci = rng.randrange(len(FW_COLORS))
    nr = rng.randint(24, 32)
    rays = [(math.tau * i / nr + rng.random() * 0.05,
             0.72 + 0.28 * rng.random(),
             0.4 + 0.6 * rng.random()) for i in range(nr)]
    sparks = [(rng.random() * math.tau, 0.15 + 0.80 * rng.random(),
               rng.choice((1.0, 1.4, 1.8)), rng.random() * math.tau) for _ in range(40)]
    return {"ax": ax, "ay": ay, "R": R, "ci": ci, "rays": rays,
            "sparks": sparks, "sea_y": hz + 4}


@lru_cache(maxsize=64)
def _scene_layout(key, RW, RH, hz, mode, loc, has_shore):
    rng = random.Random(_seed_of(key))
    n_stars = 30 if mode == "dusk" else 110
    stars = [(rng.random() * RW, rng.random() * hz * 0.92,
              rng.choice((1.0, 1.3, 1.6, 2.2)), rng.random() * math.tau,
              rng.random()) for _ in range(n_stars)]
    clouds = []
    for _ in range(4):
        blobs = []
        for _ in range(5):
            blobs.append(((rng.random() - 0.5) * 90, (rng.random() - 0.5) * 14,
                          16 + rng.random() * 22, 9 + rng.random() * 7))
        clouds.append({"x0": rng.random() * (RW + 340), "y0": 0.10 + 0.30 * rng.random(),
                       "speed": 3 + 6 * rng.random(), "blobs": blobs})
    bokeh = [(rng.random() * RW, rng.random() * RH, 6 + rng.random() * 11,
              rng.randrange(len(FW_COLORS)), rng.random() * math.tau) for _ in range(14)]
    dashes = [(rng.random(), rng.random() ** 1.5, 4 + rng.random() * 15,
               1.5 + rng.random() * 3.5, rng.random() * math.tau) for _ in range(46)]
    fw_main = _mk_fw(rng, RW, RH, hz, big=True)
    fw_second = _mk_fw(rng, RW, RH, hz, big=False)
    if abs(fw_second["ax"] - fw_main["ax"]) < RW * 0.18:
        fw_second["ax"] = (fw_main["ax"] + RW * 0.30) % RW
    fw_bg = [_mk_fw(rng, RW, RH, hz, big=False) for _ in range(2)]
    sand = [(rng.random(), 1 - rng.random() ** 2, 2 + rng.random() * 3,
             rng.random() * math.tau) for _ in range(36)]
    return {"stars": stars, "clouds": clouds, "bokeh": bokeh, "dashes": dashes,
            "fw_main": fw_main, "fw_second": fw_second, "fw_bg": fw_bg,
            "sand": sand, "sun_x": RW * 0.70}


# ---------------------------------------------------------------- 天空/海面（numpy）
def _sky_sea_np(RW, RH, hz, mode, els, shore, frame, fps):
    img = np.empty((RH, RW, 3), np.uint8)
    sky = _vgradient(SKY_DUSK if mode == "dusk" else SKY_NIGHT, hz)
    img[:hz] = sky.astype(np.uint8)[:, None, :]
    wave_amp = 1.35 if "waves" in els else 1.0
    time_s = frame / max(1, fps)
    ybot = shore if shore else RH
    sea_n = max(1, ybot - hz)
    sea = _vgradient(SEA_DUSK if mode == "dusk" else SEA_NIGHT, sea_n)
    y = np.arange(sea_n, dtype=np.float64)
    ph = math.tau * time_s * 0.45
    band = np.sin(y * 0.42 + ph) * 0.5 + np.sin(y * 0.13 - ph * 0.7) * 0.5
    boost = np.clip(band - 0.35, 0.0, None) * 0.14 * wave_amp + 0.03
    sea = np.clip(sea * (1.0 + boost)[:, None], 0, 255)
    img[hz:hz + sea_n] = sea.astype(np.uint8)[:, None, :]
    if shore:
        sand = _vgradient(SAND_DUSK if mode == "dusk" else SAND_NIGHT, RH - shore)
        img[shore:] = sand.astype(np.uint8)[:, None, :]
    return img


def _horizon_line(d, RW, hz, mode):
    if mode == "dusk":
        d.line([(0, hz - 1), (RW, hz - 1)], fill=(255, 214, 170, 200), width=2)
        d.line([(0, hz - 3), (RW, hz - 3)], fill=(255, 200, 160, 60), width=2)
    else:
        d.line([(0, hz - 1), (RW, hz - 1)], fill=(150, 168, 214, 160), width=1)


def _stars(d, stars, time_s, hz, mode):
    if mode == "dusk":
        for (x, y, sz, ph, br) in stars:
            tw = 0.55 + 0.45 * math.sin(time_s * 2.0 * br + ph * 6.0)
            a = int(90 * tw)
            d.ellipse([x - sz * 0.6, y - sz * 0.6, x + sz * 0.6, y + sz * 0.6],
                      fill=(230, 226, 255, a))
        return
    for (x, y, sz, ph, br) in stars:
        tw = 0.55 + 0.45 * math.sin(time_s * 2.4 * (0.5 + br) + ph * 6.0)
        a = int(210 * (0.35 + 0.65 * br) * tw)
        d.ellipse([x - sz * 0.7, y - sz * 0.7, x + sz * 0.7, y + sz * 0.7],
                  fill=(235, 238, 255, a))
        if sz >= 2.2:
            ln = sz * 2.6
            d.line([(x - ln, y), (x + ln, y)], fill=(235, 238, 255, int(a * 0.5)), width=1)
            d.line([(x, y - ln), (x, y + ln)], fill=(235, 238, 255, int(a * 0.5)), width=1)


def _clouds(d, clouds, RW, hz, mode, time_s):
    if mode == "dusk":
        top, under = (255, 150, 122, 118), (176, 90, 106, 112)
    else:
        top, under = (92, 104, 148, 100), (56, 62, 100, 100)
    for cl in clouds:
        x = (cl["x0"] + time_s * cl["speed"]) % (RW + 340) - 170
        cy = cl["y0"] * hz
        for (dx, dy, rx, ry) in cl["blobs"]:
            d.ellipse([x + dx - rx, cy + dy + 3 - ry, x + dx + rx, cy + dy + 3 + ry], fill=under)
        for (dx, dy, rx, ry) in cl["blobs"]:
            d.ellipse([x + dx - rx, cy + dy - ry, x + dx + rx, cy + dy + ry], fill=top)


def _sun_moon(d, gd, RW, hz, mode, els):
    if mode == "dusk":
        sx, sy = RW * 0.74, hz - 8
        _glow(gd, sx, sy, 300, (255, 170, 110), 34)
        _glow(gd, sx, sy, 150, (255, 190, 130), 62)
        _glow(gd, sx, sy, 66, (255, 214, 160), 90)
        d.ellipse([sx - 40, sy - 40, sx + 40, sy + 40], fill=(255, 232, 190, 235))
        d.ellipse([sx - 34, sy - 34, sx + 34, sy + 34], fill=(255, 244, 214, 235))
    else:
        mx, my = RW * 0.16, hz * 0.20
        _glow(gd, mx, my, 90, (210, 220, 255), 55)
        d.ellipse([mx - 24, my - 24, mx + 24, my + 24], fill=(228, 234, 255, 235))
        d.ellipse([mx - 24 + 9, my - 24 - 6, mx + 24 + 9, my + 24 - 6],
                  fill=(10, 14, 44, 235))  # 月牙咬口


def _reflection_column(d, x, hz, length, col, alpha, time_s, w0=22.0):
    if length <= 8 or alpha <= 4:
        return
    step = max(2, int(length) // 26)
    n = max(2, int(length) // step)
    for i in range(n):
        yy = hz + 3 + i * step
        fr = i / max(1, n - 1)
        wob = math.sin(yy * 0.11 + time_s * 2.6) * 3.0 + math.sin(yy * 0.05 - time_s * 2.1) * 3.0
        w = w0 * (1.0 - fr * 0.55) * (0.55 + 0.9 * math.sin(yy * 0.8 + i))
        a = int(alpha * (1.0 - fr) * (0.45 + 0.55 * abs(math.sin(yy * 0.5 + time_s * 3.0))))
        if a <= 3 or w < 1:
            continue
        d.line([(x + wob - w / 2, yy), (x + wob + w / 2, yy)], fill=(*col, min(255, a)), width=1)


def _sea_sparkles(d, dashes, RW, hz, ybot, mode, time_s, strength):
    if strength <= 0:
        return
    col = (255, 200, 152) if mode == "dusk" else (172, 202, 240)
    for (xf, yf, ln, w, ph) in dashes:
        yy = hz + (ybot - hz) * yf + 2
        if yy >= ybot - 1:
            continue
        a = int(strength * 130 * (0.25 + 0.75 * max(0.0, math.sin(time_s * 1.6 + ph))))
        if a <= 6:
            continue
        x = xf * RW + math.sin(time_s * 0.7 + ph * 2.0) * 5.0
        d.line([(x - ln / 2, yy), (x + ln / 2, yy)], fill=(*col, min(255, a)),
               width=max(1, int(w)))


# ---------------------------------------------------------------- 地面结构
def _pier(d, RW, RH, hz, mode, light_x, rim_col):
    vx = RW * 0.545
    bl, br = RW * 0.24, RW * 0.86
    tl, tr = vx - 13, vx + 13
    deck = (74, 52, 66, 244) if mode == "dusk" else (34, 39, 66, 246)
    seam = (50, 34, 46, 235) if mode == "dusk" else (23, 27, 50, 230)
    d.polygon([(tl, hz), (tr, hz), (br, RH + 8), (bl, RH + 8)], fill=deck)
    for i in range(1, 9):
        u = (i / 8) ** 2.2
        y = hz + (RH + 8 - hz) * u
        xl = tl + (bl - tl) * u
        xr = tr + (br - tr) * u
        d.line([(xl, y), (xr, y)], fill=seam, width=2 if i > 4 else 1)
    for f in (0.18, 0.34, 0.5, 0.66, 0.82):
        xb = bl + (br - bl) * f
        d.line([(xb, RH + 8), (vx + (xb - vx) * 0.05, hz)], fill=seam, width=1)
    for u in (0.34, 0.52, 0.68, 0.82):
        y = hz + (RH - hz) * u
        ph = (RH - hz) * 0.14 * (1 - u) + 18
        for xe in (tl + (bl - tl) * u, tr + (br - tr) * u):
            d.line([(xe, y), (xe, y - ph)], fill=deck, width=max(2, int(6 * u) + 1))
    for xe0, xe1 in ((tl, bl), (tr, br)):
        d.line([(xe0, hz), (xe1, RH + 8)], fill=(*rim_col, 130 if xe0 == tr else 60), width=2)


def _beach(d, RW, RH, shore, mode, time_s, rngf, layout):
    ph = time_s * 0.9 * math.tau * 0.15
    for k, a in ((0, 170), (6, 90)):
        pts = [(x, shore + math.sin(x * 0.045 + ph + k) * 3.2 + k)
               for x in range(0, RW + 8, 8)]
        d.line(pts, fill=(240, 246, 255, a), width=2 if k == 0 else 1)
    col = (255, 236, 200) if mode == "dusk" else (200, 216, 240)
    for (xf, yf, ln, ph) in layout["sand"]:
        yy = shore + 8 + (RH - shore - 10) * yf
        tw = max(0.0, math.sin(time_s * 2.0 + ph * 6.0))
        a = int(150 * tw)
        if a > 10:
            d.ellipse([xf * RW - 1.2, yy - 1.2, xf * RW + 1.2, yy + 1.2], fill=(*col, a))
    for gx in (RW * 0.08, RW * 0.93):
        for k in range(5):
            ang = -math.pi / 2 + (k - 2) * 0.26
            d.line([(gx, RH), (gx + math.cos(ang) * 24, RH + math.sin(ang) * 24)],
                   fill=(26, 30, 40, 190), width=2)


# ---------------------------------------------------------------- 辉光/光斑
def _glow(gd, x, y, r, col, a):
    if a <= 4 or r <= 2:
        return
    gd.ellipse([(x - r) / 2, (y - r) / 2, (x + r) / 2, (y + r) / 2],
               fill=(*col, max(6, min(255, int(a)))))


def _bokeh(gd, bokeh, RH, time_s):
    for (x0, y0, r, ci, ph) in bokeh:
        x = x0 + 14 * math.sin(time_s * 0.22 + ph)
        y = (y0 - 9 * time_s) % RH
        a = 30 * (0.45 + 0.55 * math.sin(time_s * 1.1 + ph))
        _glow(gd, x, y, r, FW_COLORS[ci][0], a)


# ---------------------------------------------------------------- 烟花绘制
def _paint_firework(d, gd, fw, state, q, frame, fps, amul=1.0, droop_mul=1.0):
    R = fw["R"]
    r, alpha, droop = _fw_shape(state, q, R)
    alpha *= amul
    if alpha <= 0.03:
        return 0.0
    ax, ay = fw["ax"], fw["ay"]
    col, lit = FW_COLORS[fw["ci"]]
    tip = tuple(int(c * 0.4 + 255 * 0.6) for c in col)
    _glow(gd, ax, ay, r * 1.35, col, int(26 * alpha))
    _glow(gd, ax, ay, r * 0.9, col, int(48 * alpha))
    _glow(gd, ax, ay, r * 0.42, (255, 240, 214), int(96 * alpha))
    if state == "rise":
        te = 1.0 - (1.0 - q) ** 1.7
        y = fw["sea_y"] + (ay - fw["sea_y"]) * te
        x = ax + math.sin(te * 9.0) * 2.5
        for j in range(1, 8):
            tj = q - j * 0.035
            if tj <= 0:
                break
            te2 = 1.0 - (1.0 - tj) ** 1.7
            yj = fw["sea_y"] + (ay - fw["sea_y"]) * te2
            xj = ax + math.sin(te2 * 9.0) * 2.5
            d.ellipse([xj - 2.2, yj - 2.2, xj + 2.2, yj + 2.2],
                      fill=(*col, int(150 * (1 - j / 8) * amul)))
        _glow(gd, x, y, 15, col, int(150 * amul))
        d.ellipse([x - 2.6, y - 2.6, x + 2.6, y + 2.6], fill=(255, 244, 214, int(235 * amul)))
        return 0.0
    drop = droop * droop_mul * (R / 170.0)
    a_main = int(215 * alpha)
    for (ang, ln_j, drop_j) in fw["rays"]:
        ca, sa = math.cos(ang), math.sin(ang)
        L = r * ln_j
        x1, y1 = ax + ca * r * 0.16, ay + sa * r * 0.16
        x2, y2 = ax + ca * L, ay + sa * L + drop * drop_j
        d.line([(x1, y1), (x2, y2)], fill=(*col, a_main), width=2)
        d.ellipse([x2 - 1.8, y2 - 1.8, x2 + 1.8, y2 + 1.8], fill=(*tip, a_main))
        for fr, po in ((0.45, 1), (0.68, -1), (0.87, 1)):
            px_ = x1 + (x2 - x1) * fr + po * sa * 1.5
            py_ = y1 + (y2 - y1) * fr - po * ca * 1.5 + drop * drop_j * fr * fr
            d.ellipse([px_ - 1.5, py_ - 1.5, px_ + 1.5, py_ + 1.5],
                      fill=(*lit, int(165 * alpha)))
    for (angf, rf, sz, twph) in fw["sparks"]:
        tw = 0.45 + 0.55 * math.sin(frame / max(1, fps) * 6.0 + twph)
        rr = r * rf
        px_ = ax + math.cos(angf) * rr
        py_ = ay + math.sin(angf) * rr + drop * (rf ** 2)
        d.ellipse([px_ - sz, py_ - sz, px_ + sz, py_ + sz], fill=(*lit, int(190 * alpha * tw)))
    cr = max(3.0, r * 0.10)
    d.line([(ax - cr, ay), (ax + cr, ay)], fill=(255, 248, 228, int(225 * alpha)), width=2)
    d.line([(ax, ay - cr), (ax, ay + cr)], fill=(255, 248, 228, int(225 * alpha)), width=2)
    d.ellipse([ax - 2.8, ay - 2.8, ax + 2.8, ay + 2.8], fill=(255, 252, 240, int(240 * alpha)))
    return alpha


# ---------------------------------------------------------------- 仙女棒
def _sparkler(d, gd, tipx, tipy, s, time_s, rngf, strength=1.0, ground_y=None):
    bx, by = tipx + 26 * s * 0.45, tipy + 26 * s * 0.89
    d.line([(bx, by), (tipx, tipy)], fill=(108, 80, 60, 240), width=max(2, int(2.6 * s)))
    _glow(gd, tipx, tipy, 30 * s, (255, 208, 128), int(125 * strength))
    _glow(gd, tipx, tipy, 72 * s, (255, 190, 110), int(48 * strength))
    ln = (6 + 2 * math.sin(time_s * 24)) * s
    for ang in (0.0, math.pi / 2):
        dx, dy = math.cos(ang) * ln, math.sin(ang) * ln
        d.line([(tipx - dx, tipy - dy), (tipx + dx, tipy + dy)],
               fill=(255, 246, 214, int(235 * strength)), width=max(1, int(1.6 * s)))
    d.ellipse([tipx - 2.2 * s, tipy - 2.2 * s, tipx + 2.2 * s, tipy + 2.2 * s],
              fill=(255, 252, 235, int(245 * strength)))
    for _ in range(int(16 * strength)):
        ang = rngf.random() * math.tau
        ln2 = (3 + rngf.random() * 7) * s
        a = int(200 * strength * (0.5 + rngf.random() * 0.5))
        d.line([(tipx, tipy), (tipx + math.cos(ang) * ln2, tipy + math.sin(ang) * ln2)],
               fill=(255, 216, 140, a), width=1)
    for _ in range(int(7 * strength)):
        age = rngf.random() * 0.55
        vx = (rngf.random() - 0.5) * 90 * s
        vy = -(30 + rngf.random() * 80) * s
        px_ = tipx + vx * age
        py_ = tipy + vy * age + 150 * s * age * age
        a = int(210 * strength * (1 - age / 0.6))
        r0 = 1.6 * (1 - age * 0.6)
        col = (255, 200, 120) if rngf.random() < 0.6 else (255, 130, 90)
        if a > 8:
            d.ellipse([px_ - r0, py_ - r0, px_ + r0, py_ + r0], fill=(*col, a))
    if ground_y:
        _glow(gd, tipx, ground_y, 92 * s, (255, 196, 120), int(46 * strength))


# ---------------------------------------------------------------- 少女（背影/回眸剪影）
def _girl_shapes(sway, raise_arm=False):
    """返回 [(shape, is_hair)]；shape: ("p", pts) / ("e", (cx,cy), rx, ry)"""
    S = []
    S.append(("p", [(-7.0, -30), (-2.6, -30), (-3.4, -4), (-7.4, -4)], False))
    S.append(("p", [(2.6, -30), (7.0, -30), (7.4, -4), (3.4, -4)], False))
    S.append(("e", (-5.0, -2.0), 3.0, 1.7, False))
    S.append(("e", (5.0, -2.0), 3.0, 1.7, False))
    S.append(("p", [(-9, -47), (9, -47), (16.5, -29), (-16.5, -29)], False))
    S.append(("p", [(-10.5, -69), (10.5, -69), (8.8, -47), (-8.8, -47)], False))
    S.append(("p", [(-10.5, -66), (-7.8, -66), (-11.8, -46), (-13.6, -47)], False))
    if raise_arm:
        S.append(("p", [(7.8, -66), (10.5, -66), (23.0, -77.5), (21.0, -80.5)], False))
    else:
        S.append(("p", [(7.8, -66), (10.5, -66), (13.6, -46), (11.2, -47)], False))
    S.append(("p", [(-2.8, -74), (2.8, -74), (2.8, -69), (-2.8, -69)], False))
    S.append(("e", (0, -88.5), 13.0, 12.0, True))
    S.append(("e", (0, -79), 10.5, 8.5, True))
    for side in (-1, 1):
        for i in range(6):
            t = i / 5
            off = sway * side * t * 0.5
            rr = 6.8 - 4.4 * t
            S.append(("e", (side * (11 + 6.5 * t) + off, -86 + 38 * t), rr, rr * 1.25, True))
    return S


def _girl_back(d, glow, cx, fy, gh, variant, mode, rim_col, time_s, sparkler, rngf):
    u = gh / 100.0
    sway = math.sin(time_s * 2.0) * 3.0 * (gh / 300.0)
    body = (46, 36, 62, 240) if mode == "dusk" else (26, 29, 52, 244)
    hair = (56, 46, 76, 242) if mode == "dusk" else (34, 40, 68, 246)
    rim = (*rim_col, 205)
    shapes = _girl_shapes(sway, raise_arm=sparkler)
    skin_night = (214, 186, 170, 255)

    def _draw(fill, dx=0.0, dy=0.0, only=None):
        for sh in shapes:
            if only is not None and sh[2] != only:
                continue
            if sh[0] == "p":
                pts = [(cx + (px + dx) * u, fy + (py + dy) * u) for (px, py) in sh[1]]
                d.polygon(pts, fill=fill)
            else:
                _, (x, y), rx, ry, _h = sh
                d.ellipse([cx + (x - rx + dx) * u, fy + (y - ry + dy) * u,
                           cx + (x + rx + dx) * u, fy + (y + ry + dy) * u], fill=fill)

    d.ellipse([cx - 16 * u, fy - 3 * u, cx + 16 * u, fy + 3 * u], fill=(10, 12, 20, 70))
    _draw(rim, 1.7, -1.1)          # 轮廓光（偏向光源一侧）
    _draw(body, 0.9, -0.55)        # 薄形状补一层，避免轮廓光吃掉细肢
    _draw(body)
    for sh in shapes:              # 头发用略亮色，和身体区分
        if sh[0] == "e" and sh[4]:
            _, (x, y), rx, ry, _h = sh
            d.ellipse([cx + (x - rx) * u, fy + (y - ry) * u,
                       cx + (x + rx) * u, fy + (y + ry) * u], fill=hair)
    for side in (-1, 1):
        d.polygon([(cx + side * 12.5 * u, fy - 92 * u), (cx + side * 16.5 * u, fy - 90.5 * u),
                   (cx + side * 13.2 * u, fy - 88.2 * u)], fill=(*RIBBON, 215))
        d.polygon([(cx + side * 16.8 * u, fy - 93.5 * u), (cx + side * 12.8 * u, fy - 91.2 * u),
                   (cx + side * 15.2 * u, fy - 88.8 * u)], fill=(*RIBBON, 215))
        d.ellipse([cx + (side * 14.2 - 1.6) * u, fy - 92.4 * u,
                   cx + (side * 14.2 + 1.6) * u, fy - 89.2 * u], fill=(*RIBBON, 230))
    _glow(glow, cx, fy - gh * 0.55, gh * 0.50, rim_col, 22)
    tip = None
    if variant == "smile":
        skin = (214, 186, 170, 255) if mode == "night" else (*SKIN, 255)
        d.ellipse([cx + (5.5 - 7.5) * u, fy - (87 + 9.0) * u,
                   cx + (5.5 + 7.5) * u, fy - (87 - 9.0) * u], fill=skin)
        d.ellipse([cx + (-2.5 - 12.0) * u, fy - (88.5 + 11.4) * u,
                   cx + (-2.5 + 12.0) * u, fy - (88.5 - 11.4) * u], fill=hair)
        for dxs in (3.0, 6.2):   # 发丝盖在露脸上，打散色块
            d.line([(cx + dxs * u, fy - 97.5 * u), (cx + (dxs + 1.4) * u, fy - 82.0 * u)],
                   fill=hair, width=max(1, int(u * 1.1)))
        d.arc([cx + (6.2 - 2.6) * u, fy - (86.8 + 2.8) * u,
               cx + (6.2 + 2.6) * u, fy - (86.8 - 2.8) * u], 300, 80,
              fill=(20, 22, 40, 255), width=2)
        d.ellipse([cx + (6.9 - 0.8) * u, fy - (86.6 + 0.8) * u,
                   cx + (6.9 + 0.8) * u, fy - (86.6 - 0.8) * u], fill=(255, 255, 255, 220))
        d.ellipse([cx + (7.2 - 1.5) * u, fy - (82.8 + 0.9) * u,
                   cx + (7.2 + 1.5) * u, fy - (82.8 - 0.9) * u], fill=(255, 140, 140, 100))
    if sparkler:
        hx, hy = cx + 22.75 * u, fy - 79.0 * u
        tip = (hx + 0.42 * 20 * u, hy - 0.91 * 20 * u)
        _sparkler(d, glow, tip[0], tip[1], gh / 300.0, time_s, rngf, 1.0, ground_y=fy)
    return tip


# ---------------------------------------------------------------- 少女正面立绘（人设图用）
def _girl_front(gh: int) -> Image.Image:
    u = gh / 100.0
    W, H = int(66 * u), int(110 * u)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, fy = W / 2, H - 4 * u
    lw = max(2, int(u * 0.55))

    def pts(arr):
        return [(cx + px * u, fy + py * u) for (px, py) in arr]

    def ell(x, y, rx, ry):
        return [cx + (x - rx) * u, fy + (y - ry) * u, cx + (x + rx) * u, fy + (y + ry) * u]

    # 双马尾（后层）
    for side in (-1, 1):
        for i in range(6):
            t = i / 5
            rr = (7.5 - 4.5 * t)
            x0 = side * (13 + 8.5 * t + 2.0 * t)
            y0 = -86 + 42 * t
            d.ellipse(ell(x0, y0, rr, rr * 1.3), fill=(*HAIR_B, 255))
            d.ellipse(ell(x0 + side * rr * 0.3, y0 + rr * 0.3, rr * 0.35, rr * 0.5),
                      fill=(*HAIR_H, 160))
    # 腿与鞋
    d.polygon(pts([(-6.2, -30), (-2.4, -30), (-3.0, -4.5), (-6.6, -4.5)]),
              fill=(*SKIN, 255), outline=(*LINE, 255), width=1)
    d.polygon(pts([(2.4, -30), (6.2, -30), (6.6, -4.5), (3.0, -4.5)]),
              fill=(*SKIN, 255), outline=(*LINE, 255), width=1)
    d.ellipse(ell(-4.7, -2.4, 3.3, 2.0), fill=(*BLUE_D, 255), outline=(*LINE, 255), width=1)
    d.ellipse(ell(4.7, -2.4, 3.3, 2.0), fill=(*BLUE_D, 255), outline=(*LINE, 255), width=1)
    # 裙
    d.polygon(pts([(-9.8, -47), (9.8, -47), (17, -28), (-17, -28)]),
              fill=(*BLUE, 255), outline=(*LINE, 255), width=lw)
    for x0 in (-12, -6, 0, 6, 12):
        d.line([(cx + x0 * 0.55 * u, fy - 47 * u), (cx + x0 * 1.35 * u, fy - 28 * u)],
               fill=(*BLUE_S, 255), width=1)
    d.polygon(pts([(-17, -30.6), (17, -30.6), (17, -28), (-17, -28)]), fill=(*BLUE_S, 255))
    # 手臂（右手上举持仙女棒）
    d.polygon(pts([(-14.6, -60), (-12.4, -59.5), (-12.0, -47.5), (-14.4, -47.8)]),
              fill=(*SKIN, 255), outline=(*LINE, 255), width=1)
    d.ellipse(ell(-13.2, -46.6, 2.5, 2.5), fill=(*SKIN, 255), outline=(*LINE, 255), width=1)
    d.polygon(pts([(12.4, -59.8), (14.8, -60.6), (23.6, -72.5), (21.4, -74.2)]),
              fill=(*SKIN, 255), outline=(*LINE, 255), width=1)
    # 身体（水手服）
    d.polygon(pts([(-11.2, -69), (11.2, -69), (9.2, -46.5), (-9.2, -46.5)]),
              fill=(*TOP, 255), outline=(*LINE, 255), width=lw)
    d.polygon(pts([(5.8, -69), (11.2, -69), (9.2, -46.5), (5.2, -46.5)]), fill=(*TOP_S, 255))
    d.line([(cx - 10.5 * u, fy - 68.5 * u), (cx, fy - 59.5 * u)],
           fill=(*BLUE, 255), width=max(2, int(u * 0.8)))
    d.line([(cx + 10.5 * u, fy - 68.5 * u), (cx, fy - 59.5 * u)],
           fill=(*BLUE, 255), width=max(2, int(u * 0.8)))
    d.polygon(pts([(-2.6, -59), (2.6, -59), (0, -55.2)]), fill=(*RIBBON, 255))
    d.polygon(pts([(-2.2, -58), (-0.6, -58), (-3.4, -49), (-4.8, -50.5)]),
              fill=(*RIBBON, 255), outline=(*LINE, 255), width=1)
    d.polygon(pts([(1.2, -58), (2.6, -58), (4.4, -48.5), (3.0, -47.5)]),
              fill=(*RIBBON, 235), outline=(*LINE, 255), width=1)
    # 袖口
    for side in (-1, 1):
        d.ellipse(ell(side * 12.6, -63.5, 5.6, 5.2), fill=(*TOP, 255),
                  outline=(*LINE, 255), width=1)
        d.arc(ell(side * 12.6, -63.5, 5.6, 5.2), 40, 140, fill=(*BLUE, 255), width=2)
    d.ellipse(ell(22.6, -73.4, 2.5, 2.5), fill=(*SKIN, 255), outline=(*LINE, 255), width=1)
    # 颈与头
    d.polygon(pts([(-2.7, -73.5), (2.7, -73.5), (2.7, -69), (-2.7, -69)]),
              fill=(*SKIN_S, 255))
    d.ellipse(ell(0, -88.5, 14.6, 13.2), fill=(*HAIR_B, 255))   # 后发
    d.ellipse(ell(0, -92.5, 13.5, 9.5), fill=(*HAIR_B, 255))
    d.ellipse(ell(0, -86.5, 12.3, 11.8), fill=(*SKIN, 255))     # 脸
    d.polygon(pts([(-4.4, -77.5), (4.4, -77.5), (0, -74.8)]), fill=(*SKIN, 255))
    # 五官
    for side in (-1, 1):
        ex, ey = side * 5.7, -84.8
        d.ellipse(ell(ex, ey, 3.7, 4.7), fill=(255, 255, 255, 255))
        d.ellipse(ell(ex, ey + 0.2, 2.9, 4.0), fill=(*EYE_D, 255))
        d.ellipse(ell(ex, ey + 1.3, 2.2, 1.9), fill=(*EYE_L, 255))
        d.ellipse(ell(ex, ey, 1.15, 1.75), fill=(10, 14, 40, 255))
        d.ellipse(ell(ex - 1.1, ey - 1.3, 1.25, 1.25), fill=(255, 255, 255, 255))
        d.ellipse(ell(ex + 0.9, ey + 1.1, 0.6, 0.6), fill=(255, 255, 255, 220))
        d.line([(cx + (ex - 3.9) * u, fy + (ey - 4.1) * u),
                (cx + (ex + 3.9) * u, fy + (ey - 4.1) * u)], fill=(*LINE, 255), width=lw)
        d.line([(cx + (ex + side * 3.9) * u, fy + (ey - 4.1) * u),
                (cx + (ex + side * 5.3) * u, fy + (ey - 4.9) * u)], fill=(*LINE, 255), width=1)
        d.arc(ell(ex, ey - 6.2, 3.4, 2.2), 200, 340, fill=(*LINE, 255), width=1)
    d.line([(cx + 0.2 * u, fy - 81.2 * u), (cx + 0.9 * u, fy - 80.6 * u)],
           fill=(210, 150, 140, 255), width=1)
    d.ellipse(ell(0, -77.3, 2.9, 2.0), fill=(168, 72, 88, 255))
    d.ellipse(ell(0, -76.7, 1.8, 1.0), fill=(228, 122, 134, 255))
    for side in (-1, 1):
        d.ellipse(ell(side * 8.6, -80.8, 2.7, 1.5), fill=(255, 138, 138, 95))
    # 刘海（盖在最上层）
    d.polygon(pts([(-13.5, -90), (-14.2, -84), (-10.5, -80.2), (-6.8, -82.2), (-3.2, -78.8),
                   (0.4, -81.4), (3.6, -78.6), (7.6, -81.2), (11.2, -80.4), (13.8, -84.8),
                   (14.0, -90), (9, -96), (-9, -96)]), fill=(*HAIR_B, 255),
              outline=(*LINE, 255), width=1)
    for side in (-1, 1):
        d.polygon(pts([(side * 13.8, -88), (side * 10.8, -87), (side * 11.8, -63),
                       (side * 14.4, -64.5)]), fill=(*HAIR_B, 255), outline=(*LINE, 255), width=1)
    d.arc(ell(2.2, -99.5, 3.0, 2.4), 160, 20, fill=(*HAIR_B, 255), width=2)  # 呆毛
    # 发饰
    for side in (-1, 1):
        d.polygon(pts([(side * 12.5, -92), (side * 16.5, -90.5), (side * 13.2, -88.2)]),
                  fill=(*RIBBON, 255), outline=(*LINE, 255), width=1)
        d.polygon(pts([(side * 16.8, -93.5), (side * 12.8, -91.2), (side * 15.2, -88.8)]),
                  fill=(*RIBBON, 255), outline=(*LINE, 255), width=1)
    # 刘海高光
    d.arc(ell(-2, -88, 9.5, 6.5), 200, 330, fill=(*HAIR_H, 210), width=2)
    # 仙女棒（含光晕）
    tipx, tipy = cx + 33.0 * u, fy - 92.5 * u
    hx, hy = cx + 22.6 * u, fy - 73.4 * u
    d.line([(hx, hy), (tipx, tipy)], fill=(126, 96, 74, 255), width=max(2, int(u * 0.7)))
    for rr, aa in ((26, 70), (14, 130), (7, 200)):
        d.ellipse(ell(tipx / u, tipy / u, rr / u * 0.0 + rr / u, rr / u), fill=(255, 214, 150, aa))
    rngs = random.Random(20260704)
    for _ in range(14):
        ang = rngs.random() * math.tau
        ln2 = (4 + rngs.random() * 8) * u
        d.line([(tipx, tipy), (tipx + math.cos(ang) * ln2, tipy + math.sin(ang) * ln2)],
               fill=(255, 222, 150, 220), width=1)
    d.ellipse([tipx - 2.6 * u, tipy - 2.6 * u, tipx + 2.6 * u, tipy + 2.6 * u],
              fill=(255, 252, 235, 255))
    return img


EYE_D, EYE_L = (36, 66, 150), (96, 152, 255)


# ---------------------------------------------------------------- 相机与后处理
def _crop_zoom(img, W, H, z, px, py):
    RW, RH = img.size
    cw, ch = W / z, H / z
    cx, cy = RW / 2 + px, RH / 2 + py
    l = _clamp(cx - cw / 2, 0, RW - cw)
    t = _clamp(cy - ch / 2, 0, RH - ch)
    box = (int(round(l)), int(round(t)), int(round(l + cw)), int(round(t + ch)))
    return img.crop(box).resize((W, H), Image.BILINEAR)


@lru_cache(maxsize=8)
def _post_arrays(W, H, vig_k, grain_amp):
    yv = np.linspace(0.0, 1.0, H)[:, None]
    xv = np.linspace(-1.0, 1.0, W)[None, :]
    dd = np.sqrt((xv * 0.92) ** 2 + ((yv * 2.0 - 1.0)) ** 2)
    vig = 1.0 - vig_k * np.clip((dd - 0.52) / 0.85, 0.0, 1.0) ** 1.7
    r = 1.0 + 0.055 * (1.0 - yv) - 0.02 * yv
    g = 1.0 + 0.015 * (1.0 - yv)
    b = 1.0 - 0.05 * (1.0 - yv) + 0.05 * yv
    grad = np.concatenate([r, g, b], axis=1)          # (H, 3)
    mult = (vig[..., None] * grad[:, None, :]).astype(np.float32)
    grain = np.random.default_rng(990712).integers(-grain_amp, grain_amp + 1,
                                                   (H, W, 3), dtype=np.int16)
    return mult, grain


def _apply_post(arr, W, H, frame_idx, vig_k=0.32, grain_amp=4):
    mult, grain = _post_arrays(W, H, vig_k, grain_amp)
    g = np.roll(np.roll(grain, frame_idx * 17 % H, axis=0), frame_idx * 29 % W, axis=1)
    out = arr.astype(np.int16)
    return np.clip(out * mult + g, 0, 255).astype(np.uint8)


# ---------------------------------------------------------------- 公共接口
def has_support(scene) -> bool:
    if not isinstance(scene, dict):
        return False
    v = scene.get("visual")
    if not isinstance(v, dict):
        return False
    return ("location" in v) or ("elements" in v)


def paint_frame(scene, frame_idx, fps, W=540, H=960):
    frame_idx = max(0, int(frame_idx))
    fps = max(1, int(fps or 24))
    W, H = int(W), int(H)
    scene = scene if isinstance(scene, dict) else {}
    vis = scene.get("visual") if isinstance(scene.get("visual"), dict) else {}
    els = _norm_tokens(vis.get("elements")) or ("dusk_sky", "sea", "pier",
                                                "girl_twin_tails", "girl_back_view")
    loc = str(vis.get("location", "pier")).lower()
    beat = _beat_str(vis.get("beat"))
    dusk = ("dusk_sky" in els) or ("night_sky" not in els and
                                   not (("fireworks" in els) or ("stars" in els)))
    mode = "dusk" if dusk else "night"
    fw_mode = _fw_mode_of(els, beat)
    variant = "smile" if (("girl_smile" in els) or
                          any(k in beat for k in ("回眸", "回头", "smile"))) else "back"
    with_sparkler = ("sparklers" in els) or ("sparkler_glow" in els)
    duration = _clamp(float(scene.get("duration") or 8.0), 2.0, 30.0)
    total = max(2, round(duration * fps))
    kind, zamt, pdx, pdy = _cam_parse(scene.get("camera", vis.get("camera")))
    p = _clamp(frame_idx / (total - 1), 0.0, 1.0)
    z, px, py = _cam_state(kind, zamt, pdx, pdy, p)

    M = MARGIN
    RW, RH = W + 2 * M, H + 2 * M
    hz = int(RH * (0.62 if loc == "pier" else 0.55))
    shore = int(RH * 0.80) if loc == "beach" else None
    key = f"{scene.get('id', 'x')}|{RW}x{RH}|{loc}|{mode}|{hz}|{','.join(els)}|{fw_mode}|{beat[:24]}"
    L = _scene_layout(key, RW, RH, hz, mode, loc, shore is not None)

    base = Image.fromarray(_sky_sea_np(RW, RH, hz, mode, els, shore, frame_idx, fps), "RGB")
    d = ImageDraw.Draw(base, "RGBA")
    glow2 = Image.new("RGBA", (max(1, RW // 2), max(1, RH // 2)), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow2, "RGBA")
    time_s = frame_idx / fps
    rngf = random.Random((_seed_of(key) ^ (frame_idx * 0x9E3779B1)) & 0xFFFFFFFFFFFFFFFF)

    _stars(d, L["stars"], time_s, hz, mode)
    _sun_moon(d, gd, RW, hz, mode, els)
    _clouds(d, L["clouds"], RW, hz, mode, time_s)
    _horizon_line(d, RW, hz, mode)
    ybot = shore if shore else RH
    sp_strength = 1.0 if ("sea_reflection" in els or "fireworks" in els or mode == "dusk") else 0.5
    _sea_sparkles(d, L["dashes"], RW, hz, ybot, mode, time_s, sp_strength)
    if mode == "dusk":
        _reflection_column(d, L["sun_x"], hz, int((RH - hz) * 0.46), (255, 186, 118),
                           150, time_s, w0=26.0)
    flash = 0.0
    if "fireworks" in els or "fireworks_launch" in els:
        main = L["fw_main"]
        st, q = _fw_life(fw_mode, p)
        alpha = _paint_firework(d, gd, main, st, q, frame_idx, fps)
        if st == "bloom" and q < 0.12:
            flash = max(flash, (1 - q / 0.12) * 0.085)
        if alpha > 0.03:
            _reflection_column(d, main["ax"], hz, int((RH - hz) * 0.50 * alpha),
                               tuple(int(c * 0.8) for c in FW_COLORS[main["ci"]][0]),
                               int(190 * alpha), time_s,
                               w0=20.0 * (main["R"] / (RH * 0.185)))
        if fw_mode != "fade":
            p2 = _clamp((p - 0.42) / 0.58, 0.0, 1.0) if fw_mode == "bloom" \
                else _clamp((p - 0.50) / 0.50, 0.0, 1.0)
            if p2 > 0:
                st2, q2 = _fw_life("bloom", p2)
                _paint_firework(d, gd, L["fw_second"], st2, q2, frame_idx, fps, droop_mul=0.8)
        for k, fwbg in enumerate(L["fw_bg"]):
            ubg = ((time_s + 1.3 + k * 2.6) % 5.2) / 5.2
            stb, qb = _fw_life_loop(ubg)
            _paint_firework(d, gd, fwbg, stb, qb, frame_idx, fps, amul=0.5, droop_mul=0.6)
    if loc == "pier":
        _pier(d, RW, RH, hz, mode, L["sun_x"],
              rim_col=(255, 176, 124) if mode == "dusk" else (170, 186, 226))
    else:
        _beach(d, RW, RH, shore, mode, time_s, rngf, L)
    gh = int(RH * (0.26 if loc == "pier" else 0.27))
    fy = int(hz + (RH - hz) * 0.45) if loc == "pier" else int(RH * 0.93)
    cx = int(RW * (0.50 if loc == "pier" else 0.58))
    rim = (255, 176, 124) if mode == "dusk" else \
        ((255, 198, 150) if "fireworks" in els else (152, 178, 222))
    _girl_back(d, gd, cx, fy, gh, variant, mode, rim, time_s, with_sparkler, rngf)
    _bokeh(gd, L["bokeh"], RH, time_s)

    glow2 = glow2.filter(ImageFilter.GaussianBlur(6)).resize((RW, RH), Image.BILINEAR)
    base.paste(glow2, (0, 0), glow2)
    if flash > 0:
        base = Image.blend(base, Image.new("RGB", base.size, (255, 243, 222)), flash)
    img = _crop_zoom(base, W, H, z, px, py)
    return Image.fromarray(_apply_post(np.asarray(img), W, H, frame_idx), "RGB")


def paint_character_sheet(W=540, H=960):
    W, H = int(W), int(H)
    base = Image.fromarray(
        _vgradient([(0.00, (255, 247, 238)), (0.55, (244, 238, 252)), (1.00, (214, 230, 250))],
                   H).astype(np.uint8)[None, :, :].repeat(W, axis=0).reshape(H, W, 3), "RGB")
    d = ImageDraw.Draw(base, "RGBA")
    rng = random.Random(20260704)
    # 光环与漂浮光点
    for (dx, dy, r, col, a) in ((0, -105, 208, (255, 238, 205), 88),
                                (0, -95, 150, (255, 224, 214, ), 66),
                                (0, -88, 95, (255, 216, 226), 52)):
        d.ellipse([W / 2 + dx - r, 420 + dy - r, W / 2 + dx + r, 420 + dy + r], fill=(*col, a))
    for _ in range(22):
        x, y = rng.random() * W, rng.random() * H * 0.6
        s = rng.choice((1.0, 1.5, 2.0))
        d.ellipse([x - s, y - s, x + s, y + s], fill=(255, 214, 170, 60))
    # 主立绘 + 背影小图
    d.ellipse([W / 2 - 92, 812, W / 2 + 92, 834], fill=(40, 52, 96, 45))
    fig = _girl_front(500)
    base.paste(fig, (int(W / 2 - fig.width / 2), 796 - fig.height), fig)
    _girl_back(d, ImageDraw.Draw(Image.new("RGBA", (1, 1))), W * 0.80, 900, 210,
               "back", "dusk", (255, 170, 110), 1.37, False, random.Random(42))
    d.ellipse([W * 0.80 - 44, 898, W * 0.80 + 44, 908], fill=(40, 52, 96, 35))
    d.text((W * 0.80, 912), "背影", font=_font(14), fill=(90, 104, 140, 255), anchor="ma")
    # 标题牌
    d.rounded_rectangle([24, 22, 252, 100], radius=16, fill=(255, 255, 255, 220),
                        outline=(*BLUE, 255), width=2)
    d.text((44, 32), "夏铃", font=_font(42), fill=(40, 52, 96, 255))
    d.text((46, 78), "XIALING · 夏日烟花少女 · 角色设定", font=_font(15),
           fill=(110, 124, 160, 255))
    # 色板
    chips = ((HAIR_B, "发"), (SKIN, "肤"), (TOP, "衣"), (BLUE, "裙"))
    for i, (col, lab) in enumerate(chips):
        x = 54 + i * 34
        d.ellipse([x - 12, 914, x + 12, 938], fill=(*col, 255), outline=(*LINE, 255), width=1)
        d.text((x, 942), lab, font=_font(12), fill=(90, 104, 140, 255), anchor="ma")
    d.text((W - 24, 946), "原创角色 · 程序化生成 · animeflow", font=_font(13),
           fill=(120, 132, 164, 255), anchor="rs")
    arr = _apply_post(np.asarray(base), W, H, 0, vig_k=0.16, grain_amp=3)
    return Image.fromarray(arr, "RGB")
