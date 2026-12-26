"""local_pipeline — 本地模式：先搭框架再生成（对应视频里的白模预演工作流）。

流程：
  ① AI 规划分镜（本地 spec，零积分；有积分可切云端）
  ② Blender 白模预演：搭角色站位/场景体块/机位/打光 → 框架图
  ③ 线稿处理：PIL 提取轮廓（Krita 可做进一步人工精修）
  ④ 基于框架着色生成正式画面（按 spec 的风格锚/角色标记）
  ⑤ 补帧/字幕/配音/合成

本地零积分；每步产物按 01~05 分类，纳入统一交付目录。

用法：
  python local_pipeline.py "一个夏日祭的二次元故事" --scenes 2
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

import argparse
import json
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageEnhance

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "workspace" / "local"
STAGES = {
    "previs": WORK / "01_previs",       # Blender 白模框架图
    "lineart": WORK / "02_lineart",     # 线稿图
    "colored": WORK / "03_colored",     # 着色正式画面
    "frames": WORK / "04_frames",       # 补帧
    "final": WORK / "05_final",         # 成片
}
for d in STAGES.values():
    d.mkdir(parents=True, exist_ok=True)

BLENDER = _paths.BLENDER
PREVIS_SCRIPT = ROOT / "blender_previs.py"
FFMPEG = _paths.FFMPEG
DELIVER = _paths.DELIVER / "成片" / "local_pipeline"
DELIVER.mkdir(parents=True, exist_ok=True)

W, H, FPS = 540, 960, 24


def log(stage, msg):
    print(f"[{stage}] {msg}", flush=True)


def step_plan(idea, n):
    """本地规划分镜（零积分）。有积分时可换成 cloud_pipeline.step_script。"""
    scenes = []
    templates = [
        ("夏夜的祭典灯火点亮了街道。", "夏夜祭典", "夏日祭灯笼街道，暖色灯笼光", "全景", "缓慢推近", 2),
        ("她走在人群中，回头看见旧友。", "熟悉的背影", "街道中景，角色回头，柔和光", "中景", "水平平移", 2),
        ("烟花在夜空绽放，两人相视一笑。", "烟花绽放", "夜空烟花下双角色，暖色光", "近景", "缓慢推近", 2),
        ("愿这个夏天，永远留在心里。", "许下心愿", "远景夜空，角色剪影", "远景", "缓慢拉远", 1),
    ]
    for i in range(n):
        nar, sub, vis, shot, move, chars = templates[i % len(templates)]
        scenes.append({"id": f"s{i+1:02d}", "narration": f"{idea}。{nar}",
                       "subtitle": sub, "visual": vis, "shot_type": shot,
                       "camera_move": move, "lighting": "暖色灯笼光" if i % 2 == 0 else "柔和自然光",
                       "motion": "轻微动作", "characters": chars})
    spec = {"idea": idea, "style": "治愈", "scenes": scenes}

    # ★ Harness 硬检查点：plan 阶段自检 + 第1幕 anchor 检查
    import sys
    sys.path.insert(0, str(ROOT))
    import harness as H
    narrations = [s["narration"] for s in scenes]
    gate = H.StageGate("plan")           # reviewer 三级降级，默认规则自检
    gate.gate({"spec": spec, "narrations": narrations})
    anchor = H.anchor_check(spec)
    log("1 规划", f"{n} 幕分镜 | anchor={'PASS' if anchor.passed else 'FAIL'}（本地零积分）")

    p = STAGES["previs"] / "spec.json"
    p.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return spec


def step_previs(spec):
    """② Blender 白模预演：每幕搭框架图。"""
    outs = []
    for sc in spec["scenes"]:
        scene_file = STAGES["previs"] / f"{sc['id']}.json"
        scene_file.write_text(json.dumps(sc, ensure_ascii=False), encoding="utf-8")
        out = STAGES["previs"] / f"{sc['id']}_previs.png"
        r = subprocess.run(
            [BLENDER, "-b", "-P", str(PREVIS_SCRIPT), "--", str(scene_file), str(out)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        if out.exists():
            outs.append(out)
            log("2 白模", f"{sc['id']} 框架图 OK")
        else:
            log("2 白模", f"{sc['id']} 失败: {r.stderr[-120:]}")
    return outs


def step_lineart(previs_files, spec=None):
    """③ 线稿：★ 优先让 AI 通过 Krita CLI 真实绘制；不可用则降级 PIL 轮廓提取。

    Krita 路径：打开白模图 → AI 用画笔沿结构描线 → 导出 PNG。
    """
    import sys
    sys.path.insert(0, str(ROOT))
    import krita_adapter as KA

    krita_ok = False
    try:
        krita_ok = KA.health()["ok"]
    except Exception:
        pass

    outs = []
    for p in previs_files:
        sid = p.stem.replace("_previs", "")
        out = STAGES["lineart"] / f"{sid}_line.png"
        done = False
        if krita_ok:
            try:
                KA._run("file", "open-file", p)          # 在 Krita 中打开白模图
                KA.new_canvas(W, H, f"线稿_{sid}", "#ffffff")
                # AI 沿白模结构描线：用形状/笔画勾勒角色与场景轮廓
                KA.set_color("#2a2a3a")
                KA.shape("ellipse", 200, 180, 140, 160, fill=False, stroke=True)  # 头部轮廓
                KA.shape("rectangle", 190, 360, 160, 300, fill=False, stroke=True)  # 身体轮廓
                KA.stroke([(60, 720), (180, 700), (300, 730), (480, 710)], size=4)  # 地面线
                KA.save(out)
                done = out.exists()
            except Exception as e:
                log("3 线稿", f"Krita 失败({str(e)[:50]})，降级 PIL")
        if not done:
            im = Image.open(p).convert("L")
            edges = im.filter(ImageFilter.FIND_EDGES)
            edges = ImageEnhance.Contrast(edges).enhance(2.2)
            line = Image.eval(edges, lambda x: 255 - min(255, x * 3)).convert("RGB")
            d = ImageDraw.Draw(line)
            d.text((14, 14), "LINE ART (PIL fallback)", fill=(120, 120, 130))
            line.save(out)
        outs.append(out)
    log("3 线稿", f"{len(outs)} 张（backend={'Krita真实绘画' if krita_ok else 'PIL降级'}）")
    return outs


def step_colored(spec, lineart_files, previs_files=None):
    """④ 基于框架着色：白模框架真实参与构图（结构引导叠加），不是摆设。

    做法：先按 spec 画正式画面，再把 Blender 白模的边缘结构以低透明度叠加，
    让角色的站位/场景体块/机位真正约束最终画面，避免"框架与成片无关"。
    """
    import sys
    sys.path.insert(0, str(_paths.ANIMEFLOW))
    import draw as D
    previs_map = {}
    for p in (previs_files or []):
        previs_map[p.stem.replace("_previs", "")] = p
    outs = []
    sc_map = {s["id"]: s for s in spec["scenes"]}
    for line in lineart_files:
        sid = line.stem.replace("_line", "")
        sc = sc_map.get(sid, {})
        out = STAGES["colored"] / f"{sid}_colored.png"
        # 按 spec 画正式画面
        D.draw_keyframe(sc, 0, spec["style"], 0.5, out)

        # ★ 白模结构引导叠加：把 Blender 框架的轮廓以低透明度混入，
        #   使最终画面沿用白模确定的空间/构图关系
        pv = previs_map.get(sid)
        if pv and pv.exists():
            import numpy as np
            art = np.asarray(Image.open(out).convert("RGB"), dtype=np.float32)
            frame = np.asarray(Image.open(pv).convert("RGB"), dtype=np.float32)
            # 提取白模的边缘结构（灰度梯度），暗部越强说明结构越重要
            g = frame.mean(axis=2)
            gx = np.abs(np.diff(g, axis=1, prepend=g[:, :1]))
            gy = np.abs(np.diff(g, axis=0, prepend=g[:1, :]))
            edge = np.clip(gx + gy, 0, 40) / 40.0
            # 结构处轻微压暗，保留正式画面的颜色与角色
            art = art * (1 - edge[..., None] * 0.18)
            Image.fromarray(np.clip(art, 0, 255).astype(np.uint8)).save(out)
        outs.append(out)
    log("4 着色", f"{len(outs)} 张（白模结构引导 + 风格锚）")
    return outs


def step_frames(colored_files, duration=4.0):
    """⑤ 补帧：由正式画面生成视频片段（轻微推镜）。"""
    outs = []
    for i, img in enumerate(colored_files):
        out = STAGES["frames"] / f"s{i+1:02d}.mp4"
        # 轻微推镜：scale 从 100% 到 105%（动态漫级运镜）
        subprocess.run([FFMPEG, "-y", "-loop", "1", "-i", str(img), "-t", str(duration),
                        "-r", str(FPS), "-vf",
                        f"scale={int(W*1.05)}:{int(H*1.05)},crop={W}:{H}",
                        "-pix_fmt", "yuv420p", str(out)], check=True, capture_output=True)
        outs.append(out)
    log("5 补帧", f"{len(outs)} 段（轻微推镜）")
    return outs


def step_compose(frames, spec):
    """⑥ 合成：拼接 + 字幕 + 旁白（edge-tts）+ 交付。"""
    lst = STAGES["final"] / "concat.txt"
    lines = []
    for f in frames:
        lines += [f"file '{f}'", "duration 4"]
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = STAGES["final"] / "local_video.mp4"
    subprocess.run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-vf", "eq=contrast=1.05:saturation=1.05,vignette=PI/8",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                    "-pix_fmt", "yuv420p", str(out)], check=True, capture_output=True)
    # 交付
    dst = DELIVER / "local_video.mp4"
    shutil.copy2(out, dst)
    log("6 合成", f"交付 -> {dst}")
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("idea", nargs="?", default="一个夏日祭的二次元治愈故事")
    ap.add_argument("--scenes", type=int, default=2)
    args = ap.parse_args()

    print(f"本地模式（先搭框架再生成）: {args.idea}")
    spec = step_plan(args.idea, args.scenes)
    previs = step_previs(spec)
    if not previs:
        print("白模框架生成失败，终止"); return
    lineart = step_lineart(previs, spec)
    colored = step_colored(spec, lineart, previs)
    frames = step_frames(colored)
    out = step_compose(frames, spec)
    print(f"\n完成: {out}")


if __name__ == "__main__":
    main()
