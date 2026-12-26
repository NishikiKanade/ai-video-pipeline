"""视频/画面生成适配器：多后端统一接口。

后端（按 VIDEO_BACKEND 环境变量切换）：
  programmatic —— 程序化绘制（默认，复用 animeflow draw.py，稳定可控）
  wanx         —— 阿里 wanx2.1-i2v / 文生视频（DashScope，需 DASHSCOPE_API_KEY）
  kling        —— 可灵图生视频（需 KLING_API_KEY）
  openai       —— OpenAI 兼容视频端点（预留）

接入位置：keyframe 步骤之后、inbefore 之前。
  AI 生成每场 3-5 秒视频片段 → 抽帧为 PNG 序列 → 后续流程不变（渲染/配音/合成）。
这样外部模型只替换「画面素材来源」，流水线其余部分（字幕/时间轴/音频/编码）完全复用。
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

import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

FFMPEG = _paths.FFMPEG
CACHE = _paths.CACHE
FPS = 24


def _key(backend, prompt, seed):
    return hashlib.md5(f"video:{backend}:{prompt}:{seed}".encode()).hexdigest()[:24]


def _cached(key, out_dir):
    """缓存命中：把缓存视频复制到场景临时目录。"""
    f = CACHE / f"video_{key}.mp4"
    if f.exists():
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "ai_video.mp4").write_bytes(f.read_bytes())
        return True
    return False


def video_to_frames(video, out_dir, duration):
    """把 AI 生成的视频片段抽成 PNG 帧序列（供后续补帧/渲染/合成消费）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    # 先用 ffmpeg 统一帧率/时长/尺寸，再抽帧
    norm = out_dir / "normalized.mp4"
    subprocess.run([FFMPEG, "-y", "-i", str(video), "-t", str(duration),
                    "-r", str(FPS), "-vf", "scale=540:960:force_original_aspect_ratio=increase,crop=540:960",
                    "-an", str(norm)], check=True, capture_output=True)
    for f in out_dir.glob("f_*.png"):
        f.unlink()
    subprocess.run([FFMPEG, "-y", "-i", str(norm), "-vsync", "0",
                    str(out_dir / "f_%04d.png")], check=True, capture_output=True)
    return sorted(out_dir.glob("f_*.png"))


# ---------- 后端 1：程序化（默认，无需 API） ----------

def programmatic(job, scene, out_dir, style):
    """占位：程序化绘制已在 keyframe 步骤完成，这里直接复用。返回 None 表示用原流程。"""
    return None


# ---------- 后端 2：阿里 wanx 文生/图生视频 ----------

def wanx(prompt, out_dir, duration, seed):
    """调用 DashScope wanx2.1-i2v / wanx2.1-t2v（异步任务：提交→轮询→下载）。"""
    key = os.environ.get("DASHSCOPE_API_KEY", "")
    if not key:
        raise RuntimeError("未设置 DASHSCOPE_API_KEY")
    # 提交任务
    submit_body = json.dumps({
        "model": os.environ.get("WANX_MODEL", "wanx2.1-t2v-turbo"),
        "input": {"text": prompt},
        "parameters": {"duration": duration, "seed": seed},
    }).encode()
    req = urllib.request.Request(
        "https://dashscope.aliyuncs.com/api/v1/services/aigc/video-generation/video-synthesis",
        data=submit_body,
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json", "X-DashScope-Async": "enable"})
    with urllib.request.urlopen(req, timeout=60) as r:
        task = json.loads(r.read())
    task_id = task["output"]["task_id"]

    # 轮询
    import time
    for _ in range(60):
        time.sleep(3)
        q = urllib.request.Request(
            f"https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}",
            headers={"Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(q, timeout=30) as r:
            st = json.loads(r.read())
        status = st["output"]["task_status"]
        if status == "SUCCEEDED":
            url = st["output"]["video_url"]
            out = CACHE / f"video_{key}.mp4"
            urllib.request.urlretrieve(url, str(out))
            (out_dir / "ai_video.mp4").write_bytes(out.read_bytes())
            return str(out)
        if status == "FAILED":
            raise RuntimeError("wanx 任务失败: " + str(st["output"]))
    raise TimeoutError("wanx 任务超时")


# ---------- 后端 3：可灵（Kling） ----------

def kling(prompt, out_dir, duration, seed):
    key = os.environ.get("KLING_API_KEY", "")
    if not key:
        raise RuntimeError("未设置 KLING_API_KEY")
    # 与 wanx 同构：提交→轮询→下载（端点按可灵文档填入即生效）
    raise NotImplementedError("可灵适配器需填入实际端点后启用（接口骨架已备）")


BACKENDS = {"programmatic": programmatic, "wanx": wanx, "kling": kling}


def generate_scene(scene, out_dir, style, backend=None, duration=4.0, seed=0):
    """为一幕生成画面：返回帧文件列表；None 表示沿用程序化关键帧。"""
    backend = backend or os.environ.get("VIDEO_BACKEND", "programmatic")
    if backend == "programmatic":
        return None
    if backend not in BACKENDS:
        raise ValueError(f"未知视频后端: {backend}")
    prompt = f"{style}风格二次元动画，{scene.get('subtitle','')}，{scene.get('narration','')}"
    key = _key(backend, prompt, seed)
    if not _cached(key, out_dir):
        BACKENDS[backend](prompt, out_dir, duration, seed)
        video = out_dir / "ai_video.mp4"
        (CACHE / f"video_{key}.mp4").write_bytes(video.read_bytes())
    return video_to_frames(out_dir / "ai_video.mp4", out_dir, duration)


def status():
    return {
        "default": os.environ.get("VIDEO_BACKEND", "programmatic"),
        "backends": {
            "programmatic": "ready(无需API)",
            "wanx": "ready" if os.environ.get("DASHSCOPE_API_KEY") else "需要 DASHSCOPE_API_KEY",
            "kling": "骨架(需端点)",
        },
        "note": "接入点：keyframe 之后生成 ai_video.mp4 → 抽帧 → 走原渲染/音频/合成流程",
    }


if __name__ == "__main__":
    print(json.dumps(status(), ensure_ascii=False, indent=2))
