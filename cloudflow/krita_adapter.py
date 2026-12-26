
import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve()
for _p in (_ROOT, *_ROOT.parents):
    if (_p / "paths.py").exists():
        if str(_p) not in _sys.path:
            _sys.path.insert(0, str(_p))
        break
import paths as _paths

r"""krita_adapter — 让 AI 通过 CLI 操作 Krita 真实绘画（零积分）。

本机已装：
  - Krita 5.2.13（C:\Program Files\Krita (x64)\bin\krita.exe）
  - krita-cli-master（D:\krita-cli-master\.venv\Scripts\krita.exe，插件已在 5678 端口运行）

用法（Python）：
  import krita_adapter as KA
  KA.health()                        # 检查连接
  KA.draw_character_sheet(spec, out) # AI 画角色设定图
  KA.draw_storyboard(scenes, out)    # AI 画分镜图

设计：把"AI 想画什么"翻译成 Krita CLI 的形状/颜色/线条命令序列，
由 Krita 真实绘制并导出 PNG —— 不是 PIL 模拟。
"""
import subprocess
import sys
from pathlib import Path

KRITA_CLI = _paths.KRITA_CLI
ROOT = Path(__file__).resolve().parent


def _run(*args):
    r = subprocess.run([KRITA_CLI, *[str(a) for a in args]], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=120)
    return r.stdout.strip(), r.returncode


def health():
    out, code = _run("health")
    return {"ok": code == 0 and "running" in out.lower(), "detail": out}


def new_canvas(w=540, h=960, name="AI画布", bg="#f5f0e6"):
    return _run("canvas", "new-canvas", "-W", w, "-H", h, "-n", name, "-b", bg)


def set_color(hex_color):
    return _run("color", "set-color", hex_color)


def shape(kind, x, y, w=100, h=100, x2=None, y2=None, fill=True, stroke=False):
    args = ["stroke", "draw-shape", kind, x, y, "-W", w, "-H", h]
    if x2 is not None:
        args += ["--x2", x2]
    if y2 is not None:
        args += ["--y2", y2]
    args += ["--fill"] if fill else ["--no-fill"]
    args += ["--stroke"] if stroke else ["--no-stroke"]
    return _run(*args)


def stroke(points, size=8, pressure=1.0):
    args = ["stroke", "stroke", *[f"{x},{y}" for x, y in points],
            "-s", size, "--pressure", pressure]
    return _run(*args)


def save(path):
    return _run("canvas", "save", path)


def clear(color="#f5f0e6"):
    return _run("canvas", "clear", color)


def draw_character_sheet(spec, out):
    """AI 画角色设定图：用形状组合出角色（头发/脸/眼/服装/配饰）。"""
    new_canvas(540, 960, "角色设定", "#eef2f7")
    hair = "#3a2e2a"; skin = "#f3c9a5"; cloth = "#5b7fa6"
    eye = "#2a2a3a"

    # 服装（身体）
    set_color(cloth); shape("rectangle", 170, 470, 200, 330)
    # 头发（后层）
    set_color(hair); shape("ellipse", 160, 180, 220, 280)
    # 脸
    set_color(skin); shape("ellipse", 190, 230, 160, 190)
    # 刘海
    set_color(hair); shape("ellipse", 185, 205, 170, 90)
    # 眼睛
    set_color(eye)
    shape("ellipse", 225, 300, 24, 32)
    shape("ellipse", 295, 300, 24, 32)
    # 嘴
    shape("ellipse", 262, 355, 16, 6)
    # 发饰
    set_color("#e0a96d"); shape("ellipse", 330, 195, 26, 26)
    # 腰带
    set_color("#f5f0e6"); shape("rectangle", 170, 560, 200, 24)

    return save(out)


def draw_storyboard(scenes, out):
    """AI 画四格分镜：每格用形状表示角色/场景，Krita 真实绘制。"""
    new_canvas(540, 960, "分镜", "#ffffff")
    colors = ["#e8d5b5", "#b5d8e8", "#e8b5c8", "#c8e8b5"]
    for i, sc in enumerate(scenes[:4]):
        col, row = i % 2, i // 2
        x0, y0 = 30 + col * 260, 40 + row * 450
        # 画格背景
        set_color(colors[i]); shape("rectangle", x0, y0, 240, 400)
        # 角色简形
        set_color("#4a6fa5")
        shape("rectangle", x0 + 90, y0 + 180, 60, 130)
        set_color("#f0c8a0")
        shape("ellipse", x0 + 92, y0 + 90, 56, 70)
        # 格线
        set_color("#333333")
        shape("rectangle", x0, y0, 240, 400, fill=False, stroke=True)
    return save(out)


if __name__ == "__main__":
    import json
    print(json.dumps(health(), ensure_ascii=False, indent=2))
