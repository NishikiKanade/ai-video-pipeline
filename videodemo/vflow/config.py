"""全局配置：所有路径与可调参数集中管理。"""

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

ROOT = Path(__file__).resolve().parent.parent          # videodemo/
WORKSPACE = ROOT / "_workspace"                       # 中间文件总文件夹
PLATFORM_DATA = WORKSPACE / "_platform"               # 平台数据（DB/事件/缓存）
DB_PATH = PLATFORM_DATA / "pipeline.db"

AUDIO_DIR = WORKSPACE / "audio"
FRAMES_DIR = WORKSPACE / "frames"
OUT_DIR = WORKSPACE / "out"
CACHE_DIR = PLATFORM_DATA / "cache"
RUNS_DIR = WORKSPACE / "runs"

FFMPEG = Path(_paths.FFMPEG)
FFPROBE = Path(_paths.FFPROBE)

VOICE = "zh-CN-XiaoxiaoNeural"
W, H, FPS = 540, 960, 24

# 标准化预设：从 presets.json 加载
PRESETS = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
DEFAULT_PRESET = "vector_explainer"


def get_preset(name=DEFAULT_PRESET):
    return PRESETS["presets"].get(name, PRESETS["presets"][DEFAULT_PRESET])

# 并发与限流
MAX_WORKERS = 2              # 同时处理的视频数（进程池）
API_RATE = 10                # 每分钟外部 API 调用上限（令牌桶）
MAX_RETRY = 3                # 门禁失败回灌上限
QC_SAMPLE_EVERY = 40         # VLM/视觉抽检间隔帧

# 清理策略（天）
KEEP_TMP_DAYS = 7
KEEP_ARTIFACT_DAYS = 30
KEEP_FINAL_DAYS = 365
KEEP_EVENT_DAYS = 90

for d in (WORKSPACE, PLATFORM_DATA, AUDIO_DIR, FRAMES_DIR, OUT_DIR,
          CACHE_DIR, RUNS_DIR):
    d.mkdir(parents=True, exist_ok=True)
