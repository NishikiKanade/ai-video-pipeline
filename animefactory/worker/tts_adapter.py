"""语音合成适配器：多后端统一接口。

后端（按 TTS_BACKEND 环境变量切换）：
  edge      —— edge-tts 神经语音（默认，联网，快）
  sovits    —— 本机 GPT-SoVITS 音色克隆（离线，无 CUDA 时极慢，适合预生成缓存）
  openai    —— OpenAI 兼容 TTS API（填 OPENAI_API_KEY + OPENAI_BASE_URL 即用）

统一入口：synthesize(text, out_path, voice=None) -> backend_used
所有后端失败都抛异常，由调用方决定是否降级（流水线不中断）。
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

import asyncio
import hashlib
import os
import subprocess
import sys
from pathlib import Path

EDGE_DEPS = str(_paths.EDGE_DEPS)
SOVITS_SCRIPT = str(_paths.SOVITS_SCRIPT)
CACHE = _paths.CACHE


def _key(backend, text, voice):
    return hashlib.md5(f"tts:{backend}:{voice or ''}:{text}".encode()).hexdigest()[:24]


def _cached(key, suffix, out):
    f = CACHE / f"tts_{key}{suffix}"
    if f.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(f.read_bytes())
        return True
    return False


def _put_cache(key, suffix, out):
    (CACHE / f"tts_{key}{suffix}").write_bytes(Path(out).read_bytes())


# ---------- 后端 1：edge-tts ----------

async def _edge(text, out, voice):
    sys.path.insert(0, EDGE_DEPS)
    import edge_tts
    await edge_tts.Communicate(text, voice or "zh-CN-XiaoxiaoNeural").save(str(out))


def edge_tts(text, out, voice):
    key = _key("edge", text, voice)
    if _cached(key, ".mp3", out):
        return "edge(cache)"
    asyncio.run(_edge(text, out, voice))
    _put_cache(key, ".mp3", out)
    return "edge"


# ---------- 后端 2：GPT-SoVITS（本机） ----------

def sovits(text, out, voice=None):
    """本机 GPT-SoVITS：子进程调用 animeflow 的集成层（带缓存/超时）。"""
    key = _key("sovits", text, voice)
    if _cached(key, ".wav", out):
        return "sovits(cache)"
    # 直接调用 animeflow.sovits_voice.synth（在独立进程，避免 torch 污染主进程）
    code = f"""
import sys
sys.path.insert(0, str(_paths.ANIMEFLOW))
import sovits_voice
ok = sovits_voice.synth({text!r}, {str(out)!r}, timeout=1200)
print('OK' if ok else 'FAIL')
"""
    py = sys.executable
    r = subprocess.run([py, "-c", code], capture_output=True, text=True,
                       timeout=1300, encoding="utf-8", errors="replace")
    if "OK" not in r.stdout:
        raise RuntimeError("GPT-SoVITS 合成失败: " + r.stderr[-200:])
    _put_cache(key, ".wav", out)
    return "sovits"


# ---------- 后端 3：OpenAI 兼容 TTS API ----------

def openai_tts(text, out, voice=None):
    """任意 OpenAI 兼容 /tts 端点（填 key 即用，如 Azure/OpenAI/自建服务）。"""
    import urllib.request, json
    key = _key("openai", text, voice)
    if _cached(key, ".mp3", out):
        return "openai(cache)"
    api_key = os.environ.get("OPENAI_API_KEY", "")
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    if not api_key:
        raise RuntimeError("未设置 OPENAI_API_KEY")
    body = json.dumps({
        "model": os.environ.get("TTS_MODEL", "tts-1"),
        "input": text,
        "voice": voice or "alloy",
    }).encode()
    req = urllib.request.Request(
        base.rstrip("/") + "/audio/speech", data=body,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(resp.read())
    _put_cache(key, ".mp3", out)
    return "openai"


# ---------- 统一入口 ----------

BACKENDS = {"edge": edge_tts, "sovits": sovits, "openai": openai_tts}


def synthesize(text, out, voice=None, backend=None):
    backend = backend or os.environ.get("TTS_BACKEND", "edge")
    if backend not in BACKENDS:
        raise ValueError(f"未知 TTS 后端: {backend}，可选 {list(BACKENDS)}")
    return BACKENDS[backend](text, out, voice)


def status():
    out = {"default": os.environ.get("TTS_BACKEND", "edge"), "backends": {}}
    out["backends"]["edge"] = "ready(联网)"
    out["backends"]["openai"] = "ready" if os.environ.get("OPENAI_API_KEY") else "需要 OPENAI_API_KEY"
    try:
        r = subprocess.run([sys.executable, SOVITS_SCRIPT], capture_output=True,
                           text=True, timeout=60, encoding="utf-8", errors="replace")
        import json
        info = json.loads(r.stdout)
        out["backends"]["sovits"] = f"available={info['available']}, cuda={info['cuda']}"
    except Exception as e:
        out["backends"]["sovits"] = f"探测失败: {e}"
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(status(), ensure_ascii=False, indent=2))
