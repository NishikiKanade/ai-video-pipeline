#!/usr/bin/env bash
# blender3d 后端全流程：渲染 270 帧 → 配音/BGM/字幕合成 → 交付目录
# 用法: bash full_pipeline.sh <run_id> [idea]
set -euo pipefail
cd "$(dirname "$0")/.."

RUN_ID="${1:?usage: full_pipeline.sh <run_id> [idea]}"
IDEA="${2:-夏日烟花少女海边}"
FRAMES="/tmp/blender_frames_${RUN_ID}"
OUT_DIR="$(python3 -c 'from pathlib import Path; print(Path(__file__).resolve().parent.parent.parent / "视频产物/成片/blender3d")')" 2>/dev/null || OUT_DIR="$(pwd)/视频产物/成片/blender3d"
PY="${PYTHON_BIN:-.venv/bin/python}"
[ -x "$PY" ] || PY="python3"
mkdir -p "$OUT_DIR"

echo "[blender3d] 1/3 渲染 270 帧 (Cycles 24 samples + OIDN)..."
blender -b -P blender_video/build_and_render.py -- \
    --render --idea "$IDEA" --engine cycles --res 540x960 --samples 24 --out "$FRAMES"

echo "[blender3d] 2/3 配音/BGM/字幕合成..."
FINAL="$OUT_DIR/${RUN_ID}.mp4"
"$PY" blender_video/audio_mux.py --frames "$FRAMES" --out "$FINAL" --run-id "$RUN_ID" --idea "$IDEA"

echo "[blender3d] 3/3 完成: $FINAL"
