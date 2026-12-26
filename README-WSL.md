# AI 视频工作台 · WSL 快速开始

> 本工作区已迁移到 WSL Ubuntu 24.04，所有 Windows 绝对路径统一由 `paths.py` 解析。

## 环境

- Blender 4.5.18 LTS (`/usr/local/bin/blender`)，ffmpeg 6.1.1，OpenJDK 21，Python 3.12 (`.venv`)
- 配置密钥：复制 `.env.example` 为 `.env`，填入 `UPDREAM_API_KEY`（不要再依赖 Windows Machine 环境变量）

## 常用命令（WSL）

```bash
cd ~/work/ai-video-workbench

# 一键回归（编译 + pytest + Alembic + 数据集回归）
bash scripts/ci.sh

# Java 控制平面编译
./animefactory/build.sh

# 工业级控制面（Docker Compose）
sudo docker compose up -d
curl -X POST http://127.0.0.1:8090/render -H 'Content-Type: application/json' \
  -d '{"idea":"夏日祭灯笼街","engine":"BLENDER_WORKBENCH"}'

# 监控台 / 链路追踪
# http://127.0.0.1:8090/      实时监控
# http://127.0.0.1:16686      Jaeger
# http://127.0.0.1:3000       Grafana
```

## 路径与工具解析

所有 16 个迁移文件不再写死 `D:\...` / `C:\...` / `%USERPROFILE%`，统一引用根目录 `paths.py`：

- 优先 WSL PATH 上的原生 `ffmpeg/ffprobe/blender`
- 可用环境变量覆盖：`FFMPEG_BIN`、`FFPROBE_BIN`、`BLENDER_BIN`、`KRITA_CLI`、`UPDREAM_EXE`
- Windows 资产经 `/mnt/c`、`/mnt/d` 显式兜底（Krita CLI、updream.exe）
- 字体首位为项目自带 `videodemo/_assets/font.ttc`，不再使用 `C:\Windows\Fonts`
- `UPDREAM_API_KEY` 仅从 `.env` / 环境变量读取，容器与 WSL 一致

## 归档

`_install_scripts/` 是 Windows 时代安装器，已移入 `_archive/_install_scripts/`，不参与流水线。
