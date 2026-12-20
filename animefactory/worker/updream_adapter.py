"""Updream 统一适配器：把五类模型接入 animefactory 流水线。

封装 text/image/video/audio/music 的生成，统一提供：
  - 内容寻址缓存（同一 prompt+model 不重复花钱）
  - 幂等键（网络失败重试复用同一键，不重复扣费）
  - --wait 等待 + 结果 URL 下载到本地
  - 失败自动降级（调用方决定降级目标）

设计：外部模型只产出"素材"（文本/图片/视频/音频），
后续的时间轴/字幕/编码仍由确定性代码完成。

环境变量：
  UPDREAM_ENABLED=1       总开关
  UPDREAM_PROJECT         项目 ID（已建好：384898722426425344）
  UPDREAM_TEXT_MODEL      默认 deepseek-v4.1-flash
  UPDREAM_IMAGE_MODEL     默认 seedream-5.5
  UPDREAM_VIDEO_MODEL     默认 sed2-5
  UPDREAM_AUDIO_MODEL     默认 speech-2.8-hd
  UPDREAM_MUSIC_MODEL     默认 music-2.6-free
  UPDREAM_API_KEY         走 Machine 级系统环境变量
"""
import hashlib
import json
import os
import subprocess
import urllib.request
from pathlib import Path

U = os.path.expandvars(r"%USERPROFILE%\bin\updream.exe")
CACHE = Path(r".\animefactory\workspace\cache")
PROJECT = os.environ.get("UPDREAM_PROJECT", "384898722426425344")

# 默认选 origin 免费档模型（实测账号 min_tier=origin，pro 档会被拒绝）。
# 语音/音乐模型的 min_tier 为空，若调用失败会自动降级 edge-tts/sine。
MODELS = {
    "text":  os.environ.get("UPDREAM_TEXT_MODEL", "deepseek-v3.2"),
    # 实测 origin 账号可用：qwen-image-3.0 / paiwo-v6max / vidu-q2-pro / happyhorse
    "image": os.environ.get("UPDREAM_IMAGE_MODEL", "qwen-image-3.0"),
    "video": os.environ.get("UPDREAM_VIDEO_MODEL", "paiwo-v6max"),
    "audio": os.environ.get("UPDREAM_AUDIO_MODEL", "speech-2.8-turbo"),
    "music": os.environ.get("UPDREAM_MUSIC_MODEL", "music-2.6-free"),
}
SUFFIX = {"text": ".txt", "image": ".png", "video": ".mp4",
          "audio": ".mp3", "music": ".mp3"}


def enabled():
    return os.environ.get("UPDREAM_ENABLED", "0") == "1"


def _key(kind, prompt, params):
    blob = f"{kind}:{MODELS[kind]}:{prompt}:{json.dumps(params, sort_keys=True)}"
    return hashlib.md5(blob.encode()).hexdigest()[:24]


def _cached(kind, prompt, params, out):
    f = CACHE / f"up_{_key(kind, prompt, params)}{SUFFIX[kind]}"
    if f.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(f.read_bytes())
        return True, f
    return False, f


def _env():
    """把 Machine 级 Key 注入子进程（当前工具进程启动早于系统变量）。"""
    env = {**os.environ}
    if not env.get("UPDREAM_API_KEY"):
        try:
            env["UPDREAM_API_KEY"] = subprocess.check_output(
                ["powershell.exe", "-NoProfile", "-Command",
                 "[Environment]::GetEnvironmentVariable('UPDREAM_API_KEY','Machine')"],
                text=True, timeout=20).strip()
        except Exception:
            pass
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _call(args, timeout=600):
    r = subprocess.run([U, *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=_env(), timeout=timeout)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"ok": False, "error": {"message": (r.stdout + r.stderr)[-400:]}}


def status():
    """只读状态：认证 + 当前项目 + 模型配置。"""
    auth = _call(["auth", "status"])
    return {
        "enabled": enabled(),
        "authenticated": bool(auth.get("ok")),
        "project": PROJECT,
        "models": MODELS,
        "api_key_source": (auth.get("data") or {}).get("api_key_source"),
    }


def generate(kind, prompt, out, params=None, wait=True, timeout=600):
    """生成一类素材并下载到本地。返回 (success, info)。

    成功后 outdir 里得到文件；失败返回 False，调用方应降级。
    """
    assert kind in MODELS, f"未知类型 {kind}"
    params = params or {}
    hit, cache_file = _cached(kind, prompt, params, out)
    if hit:
        return True, {"cache": "hit", "path": str(out)}

    idem = _key(kind, prompt, params)      # 幂等键：内容 hash，重试不重复扣费
    args = ["generate", kind, "--prompt", prompt, "--model", MODELS[kind],
            "--project", PROJECT, "--idempotency-key", idem]
    for k, v in params.items():
        # CLI 对数字/布尔/数组按 JSON 解析；纯字符串直接传，不加引号
        if isinstance(v, str):
            args += ["--param", f"{k}={v}"]
        else:
            args += ["--param", f"{k}={json.dumps(v, ensure_ascii=False)}"]
    if wait:
        args.append("--wait")

    resp = _call(args, timeout=timeout)
    if not resp.get("ok"):
        return False, {"error": resp.get("error", {}).get("message", "unknown")}

    data = resp.get("data") or {}
    task = data.get("task") or {}
    # --wait 返回 data.task.result_urls；task get 返回 data.result_urls，两种都兼容
    urls = (task.get("result_urls") or data.get("result_urls") or
            (task.get("result") or {}).get("result_urls") or [])
    if kind == "text":
        text = (task.get("result_text") or data.get("result_text") or
                (task.get("result") or {}).get("result_text") or "")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    elif urls:
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            urllib.request.urlretrieve(urls[0], str(out))
        except Exception as e:
            return False, {"error": f"下载失败: {e}", "url": urls[0]}
    else:
        return False, {"error": "无结果 URL", "task_id": data.get("task_id")}

    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_bytes(out.read_bytes())
    return True, {"cache": "miss", "path": str(out), "task_id": data.get("task_id")}


if __name__ == "__main__":
    print(json.dumps(status(), ensure_ascii=False, indent=2))
