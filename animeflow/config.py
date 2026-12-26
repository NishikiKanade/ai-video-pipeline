"""animeflow 配置：所有产物分类目录集中管理。"""

import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve()
for _p in (_ROOT, *_ROOT.parents):
    if (_p / "paths.py").exists():
        if str(_p) not in _sys.path:
            _sys.path.insert(0, str(_p))
        break
import paths as _paths

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "_workspace"

# 每一步的产物分类文件夹
DIRS = {
    "script":    WORK / "01_script",        # 剧本 JSON
    "character": WORK / "02_character",     # 人设图
    "storyboard": WORK / "03_storyboard",   # 分镜图
    "keyframe":  WORK / "04_keyframe",      # 关键帧原画
    "inbetween": WORK / "05_inbetween",     # 补帧中间帧
    "render":    WORK / "06_render",        # 上色打光渲染帧
    "audio":     WORK / "07_audio",         # 配音/音效/BGM
    "final":     WORK / "08_final",         # 成片
    "cache":     WORK / "_cache",           # 缓存
    "state":     WORK / "_state",           # 状态/事件
}
for d in DIRS.values():
    d.mkdir(parents=True, exist_ok=True)

FFMPEG = Path(_paths.FFMPEG)
FFPROBE = Path(_paths.FFPROBE)
BLENDER = Path(_paths.BLENDER)
FONT = ROOT / "assets" / "font.ttc"          # 由 videodemo 复制而来

W, H, FPS = 540, 960, 24
VOICE = "zh-CN-XiaoxiaoNeural"

# 风格标签库：从用户想法映射到绘制参数（原创生成，不临摹现成角色）
STYLE_TAGS = {
    "赛璐璐": {"palette": ["#FFB7B2", "#FFDAC1", "#E2F0CB", "#B5EAD7"], "shading": "cel"},
    "热血":   {"palette": ["#FF6B6B", "#FFD93D", "#4ECDC4", "#1A535C"], "shading": "bold"},
    "治愈":   {"palette": ["#F7C8D8", "#FFE5B4", "#C7CEEA", "#B5EAD7"], "shading": "soft"},
    "科幻":   {"palette": ["#2D1B4E", "#00D2FF", "#7B2CBF", "#3A0CA3"], "shading": "neon"},
    "悬疑":   {"palette": ["#2B2D42", "#5C4B51", "#8D6262", "#C9ADA7"], "shading": "dark"},
    "日常":   {"palette": ["#A8E6CF", "#DCEDC1", "#FFD3B6", "#FFAAA5"], "shading": "soft"},
}
DEFAULT_STYLE = "赛璐璐"
