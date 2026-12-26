"""GPT-SoVITS 音色后端（可选/异步/缓存/降级）。

本机探测结果：GPT-SoVITS v2pro 已安装（D:\\gptvits\\...），但无 CUDA 加速时
单次合成 >13 分钟，不适合同步阻塞流水线。因此设计：

  - 默认后端 = edge-tts（快，20 秒出片）
  - GPT-SoVITS = 可选后端，用离线 CLI 异步合成，产物按内容 hash 缓存
  - 能力探测失败/超时 → 自动降级 edge-tts，流水线不中断

如果你是独显机器，把 USE_SOVITS=True 且 CUDA 可用，就能用专属音色（如三月七）。
"""
import hashlib
import os
import sys as _sys
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve()
for _p in (_ROOT, *_ROOT.parents):
    if (_p / 'paths.py').exists():
        _sys.path.insert(0, str(_p))
        break
import paths as _paths
import subprocess
import sys
from pathlib import Path

BASE = Path("/mnt/d/gptvits/GPT-SoVITS/GPT-SoVITS-v2pro-20250604")  # Windows-only runtime; default falls back to edge-tts
PY = BASE / "runtime" / "python.exe"
CLI = BASE / "GPT_SoVITS" / "inference_cli.py"
REF_DIR = BASE / "三月七参考音频"
PRETRAIN = BASE / "GPT_SoVITS" / "pretrained_models"

GPT_MODEL = PRETRAIN / "s1bert25hz-2kh-longer-epoch=68e-step=50232.ckpt"
SOVITS_MODEL = PRETRAIN / "s2G488k.pth"
# 三月七【难过】参考音频（glob 匹配，避免文件名编码差异）
_ref = next(REF_DIR.glob("*难过*.wav"), None) if REF_DIR.exists() else None
REF_AUDIO = _ref or (REF_DIR / "missing.wav")
REF_TEXT = "剩下的礼物，该送去哪儿呢……"

CACHE = Path(__file__).resolve().parent / "_workspace" / "_cache"


def available():
    """能力探测：文件齐全 + runtime 可用。"""
    ok = all(p.exists() for p in [PY, CLI, GPT_MODEL, SOVITS_MODEL, REF_AUDIO])
    return ok


def cuda_available():
    """检测 runtime 是否有 CUDA（无 CUDA 时合成极慢，不建议同步使用）。"""
    try:
        r = subprocess.run([str(PY), "-c", "import torch;print(int(torch.cuda.is_available()))"],
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip() == "1"
    except Exception:
        return False


def synth(text, out_path, timeout=1200):
    """用 GPT-SoVITS 合成一句语音。成功返回 True，失败返回 False（调用方降级）。
    out_path 为 wav 文件。产物按内容 hash 缓存。"""
    if not available():
        return False
    key = hashlib.md5(f"sovits:{REF_AUDIO.name}:{text}".encode()).hexdigest()[:16]
    cached = CACHE / f"sovits_{key}.wav"
    if cached.exists():
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(cached.read_bytes())
        return True

    tmpdir = CACHE / f"sovits_tmp_{key}"
    tmpdir.mkdir(parents=True, exist_ok=True)
    ref_txt = tmpdir / "ref.txt"
    tgt_txt = tmpdir / "target.txt"
    ref_txt.write_text(REF_TEXT, encoding="utf-8")
    tgt_txt.write_text(text, encoding="utf-8")

    cmd = [str(PY), "-u", str(CLI),
           "--gpt_model", str(GPT_MODEL),
           "--sovits_model", str(SOVITS_MODEL),
           "--ref_audio", str(REF_AUDIO),
           "--ref_text", str(ref_txt),
           "--ref_language", "中文",
           "--target_text", str(tgt_txt),
           "--target_language", "中文",
           "--output_path", str(tmpdir)]
    try:
        r = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
        result = tmpdir / "output.wav"
        if r.returncode == 0 and result.exists():
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(result.read_bytes())
            cached.write_bytes(result.read_bytes())
            return True
    except subprocess.TimeoutExpired:
        pass
    return False


def status():
    return {
        "available": available(),
        "cuda": cuda_available() if available() else False,
        "base": str(BASE),
        "note": "无 CUDA 时单句 >13 分钟，建议仅用于离线预生成并缓存",
    }


if __name__ == "__main__":
    import json
    print(json.dumps(status(), ensure_ascii=False, indent=2))
