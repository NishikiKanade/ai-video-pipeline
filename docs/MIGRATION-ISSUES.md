# Windows → WSL 迁移问题清单

> 快照时间：2026-12-26 08:05 (Asia/Shanghai)
> 快照作者：DSH 会话审计（与多个并行优化 agent 同时工作）
> 复核方式：`grep -rn 'r"[A-Z]:' --include='*.py'` 全量扫描（排除 `videodemo/_deps` vendored 库）+ 逐项实机验证
> ⚠️ 行号为快照时刻，其他 agent 改动后请以符号名 / 内容搜索定位，不要盲信行号。

---

## 0. 使用说明

本文档面向所有在该工作区工作的 agent 与人：

- **P0** = 流水线在 WSL 里直接跑不起来（文件不存在 / 路径解析失败）
- **P1** = 功能降级或隐性失败（有降级路径但主功能丢失，或需要额外打通）
- **P2** = 文档残留 / 工程规范问题，不影响运行

修复前请先读第 3 节的统一方案，**不要在 16 个文件里零散改路径**。

---

## 1. 环境现状（实机验证过）

### 1.1 WSL 已就绪 ✅

| 工具 | 版本 / 路径 | 备注 |
|---|---|---|
| Blender | 4.5.18 LTS，`/usr/local/bin/blender` | 无头可用，Workbench 0.85s / Cycles CPU 1.15s（320×180 实测） |
| ffmpeg | 6.1.1，`/usr/bin/ffmpeg` | ⚠️ Windows 侧原为 9.0.2，见 P1-4 版本差异 |
| JDK | openjdk 21.0.13.1（javac ✅） | 无 mvn/gradle，animefactory 是裸 javac 编译 |
| Python | 3.12.3 + 项目 `.venv` | fastapi/otel/pytest 等已装 |
| WSLg | `WAYLAND_DISPLAY=wayland-0` | Linux GUI 程序可开窗 |
| interop | `powershell.exe` / `cmd.exe` / `curl.exe` 在 WSL PATH 上 | 可直接执行 Windows exe（cwd 为 WSL 路径时会有 UNC 警告但能跑） |

WSL 内未装：inkscape / gimp / imagemagick / pwsh / mvn。

### 1.2 Windows 侧资产（未迁移但仍在，且可从 WSL 访问）

| 资产 | Windows 路径 | WSL 访问路径 | 验证状态 |
|---|---|---|---|
| Krita 5.2.13 | `C:\Program Files\Krita (x64)\bin\krita.exe` | `/mnt/c/Program Files/Krita (x64)/bin/krita.exe` | ✅ 存在 |
| kritamcp 插件服务 | krita.exe 自身监听 Windows `127.0.0.1:5678` | — | ✅ 活着：health 返回 `kritamcp v0.2.0, protocol 1.0.0` |
| krita-cli-master | `D:\krita-cli-master\.venv\Scripts\krita.exe` | `/mnt/d/krita-cli-master/.venv/Scripts/krita.exe` | ✅ **已实测**：interop 调用 `health` 成功 |
| updream.exe | `%USERPROFILE%\bin\updream.exe` | `/mnt/c/Users/jkuil/bin/updream.exe` | ✅ 存在 |
| GPT-SoVITS v2pro | `D:\gptvits\GPT-SoVITS\...`（Windows 专属 runtime） | `/mnt/d/gptvits/...` | ✅ 存在，但无 CUDA 意义不大 |
| `UPDREAM_API_KEY` | Windows **Machine 级**环境变量 | 仅经 powershell.exe interop 可读 | ⚠️ Docker 容器内拿不到 |

### 1.3 WSL 网络拓扑（关键约束）

- WSL2 为 **NAT 模式**（网关 `172.31.0.1`）：WSL 的 `127.0.0.1` 是自己的命名空间，**连不到 Windows 的 localhost 服务**
- 实测：WSL 内 `curl 127.0.0.1:5678` → 拒绝连接；`curl 172.31.0.1:5678` → 超时（插件只绑 Windows 回环）
- 两条打通方案：① `.wslconfig` 设 `networkingMode=mirrored` 后重启 WSL（`127.0.0.1` 互通，零代码改动）；② 不碰网络，全部经 interop 调 Windows exe（推荐，已验证可行）

---

## 2. 问题清单

### P0-1 硬编码盘符路径（36 处 / 16 文件）

| 文件 | 快照行号 | 写死内容 | 影响范围 |
|---|---|---|---|
| `animeflow/config.py` | 24–26 | ffmpeg/ffprobe → `D:\ffmpeg-9.0.2...`，blender → `D:\blender\blender.exe` | **animeflow 整条渲染/合成链** |
| `animeflow/sovits_voice.py` | 18–19 | `D:\gptvits\GPT-SoVITS\...` + `runtime\python.exe` | GPT-SoVITS 接入（有 edge-tts 降级） |
| `videodemo/render.py` | 31–32 | ffmpeg/ffprobe D: 盘 | 简易版入口 |
| `videodemo/render.py` | 38–41 | 字体候选全是 `C:\Windows\Fonts\msyh.ttc` 等 | 字幕渲染回退到「无字体可用」 |
| `videodemo/vflow/config.py` | 16–17 | ffmpeg/ffprobe D: 盘 | 平台版音视频步骤 |
| `videodemo/vflow/assets.py` | 15, 17 | blender → `D:\blender\blender.exe`，krita → `C:\Program Files\...` | Blender 背景节点挂（有降级），Krita 提示仍可生成 |
| `videodemo/vflow/workers.py` | 256 | 字体写成 `r"D\\:/TIAOCAO/...font.ttc"` 混合分隔符 | 水印 drawtext 失效；font.ttc 就在项目 `_assets/` 里 |
| `cloudflow/cloud_pipeline.py` | 32–35 | 交付目录 / ffmpeg / ffprobe / `%USERPROFILE%` | 云端流水线 |
| `cloudflow/local_pipeline.py` | 35, 37–38 | blender / ffmpeg / 交付目录 D: 盘 | 本地流水线 |
| `cloudflow/continuity.py` | 26–28 | ffmpeg/ffprobe/交付目录 | 连续性模块 |
| `cloudflow/postfx.py` | 27–28 | ffmpeg/ffprobe | 调色后处理 |
| `cloudflow/langgraph_flow.py` | 24 | `sys.path.insert(0, r"D:\TIAOCAO\...")` | langgraph 实验模块 |
| `cloudflow/krita_adapter.py` | 20 | `KRITA_CLI = r"D:\krita-cli-master\..."` | Krita 绘画（有 PIL 降级） |
| `animefactory/worker/deliver.py` | 18–19 | 归集目标 `.\视频产物` | **成片交付会写去不存在的盘**；工作区已有 `视频产物/` 目录 |
| `animefactory/worker/video_adapter.py` | 21–22 | ffmpeg + cache 目录 D: 盘 | 云视频生成 |
| `animefactory/worker/tts_adapter.py` | 18–20, 67 | edge deps / sovits 脚本 / cache（D: 盘）；67 行是 `r'D:\\TIAOCAO\\animeflow'` **双反斜杠路径，Windows 上也是错的** | TTS 步骤 |
| `animefactory/worker/python_worker.py` | 20, 25–26 | ANIMEFLOW 引用路径 / ffmpeg | 执行平面总入口 |
| `animefactory/worker/updream_adapter.py` | 29–30 | `%USERPROFILE%\bin\updream.exe` + cache | **所有云模型调用** |

### P0-2 `%USERPROFILE%` 展开失败 + 密钥注入方式

- Linux `os.path.expandvars` 不认 `%VAR%`，`%USERPROFILE%\bin\updream.exe` 原样保留为字面量 → `FileNotFoundError`
  （`updream_adapter.py:29`、`cloud_pipeline.py:35`；实测 exe 在 `/mnt/c/Users/jkuil/bin/updream.exe`）
- 两处都靠 `powershell.exe` 读 Machine 级 `UPDREAM_API_KEY`（`updream_adapter.py:71`、`cloud_pipeline.py:58`）：
  - interop 下碰巧能跑，但 **Docker 容器里 powershell.exe 和该环境变量都不存在** → 必挂
  - 修法：密钥落 `.env`（加入 `.gitignore`），`UPDREAM_API_KEY` 用标准环境变量传递

### P1-1 调用了 WSL 不存在的工具 / 资产

| 依赖 | 现状 | 建议处理 |
|---|---|---|
| Krita + krita-cli + 5678 插件 | WSL 无安装；Windows 侧服务活着 | **不迁移**。改 `krita_adapter.py` 的 `KRITA_CLI` 为 `/mnt/d/...`（interop 已实测可用）；或长期方案换 Inkscape（见附录 A） |
| GPT-SoVITS v2pro | Windows 专属 runtime + 参考音频都在 `D:\gptvits` | 不迁（无 CUDA）。保留 edge-tts 降级即可 |
| Windows 字体（msyh 等） | WSL 无 `C:\Windows\Fonts` | 项目自带 `videodemo/_assets/font.ttc`，放进候选首位；WSL 也可 `apt install fonts-noto-cjk` |
| AMF 编码器（videodemo「编码器择优」） | WSL 无 GPU，AMF 枚举必失败 | 确认择优逻辑正确落到 libx264，不要让它报错中断 |
| mvn / gradle | 未安装 | animefactory 目前裸 javac 可跑；建议补一个 `build.sh` 固化编译命令 |

### P1-2 ffmpeg 版本差异（9.0.2 → 6.1.1）

- drawtext / ASS / libx264 等常用滤镜兼容，但原代码在 9.0.2 上验证过，6.1.1 缺 9.x 新滤镜时会有隐性差异
- 行动：跑一遍现有评测集（`datasets/cases/`）做渲染回归，别凭感觉判断兼容

### P1-3 网络拓扑：`127.0.0.1:5678` 不可达

- `cloudflow/mcp_integration.py:32` 直连 `http://127.0.0.1:5678`（kritamcp 私有协议）在 WSL NAT 下连不通
- 方案 A（推荐）：客户端逻辑改走 interop 调 krita-cli（已实测）；方案 B：`.wslconfig` 开 mirrored 网络（`mcp_integration.py` 零改动）

### P2-1 文档与目录残留

- 四个子项目 README 仍写 `cd D:\TIAOCAO\...` 与 `$env:PYTHONIOENCODING='utf-8'`（Linux 默认 UTF-8，不需要）
- `_install_scripts/` 整个目录是 Windows 时代安装器（`winreg`、`ctypes.windll`、`curl.exe`、`powershell.exe`），不参与流水线 → 建议移入 `_archive/` 归档，不修
- 决策/架构文档中 `D:\TIAOCAO` 表述更新为工作区路径

### 附：core 框架部署缺口（非迁移遗留，但会直接影响验收）

- `docker-compose.yml` 中 api/worker 用基础 `Dockerfile`（**不含 Blender**），只有 `Dockerfile.renderer` 含 Blender；而 `core/worker.py` 的 `claim()` 不区分任务类型 → 普通 worker 抢到渲染任务必失败，全部降级成占位图
- 修法二选一：① worker 镜像也装 Blender；② 队列按任务类型分流，渲染任务只由 renderer 服务消费
- 另：工作区**尚不是 git 仓库**（`git status` → fatal）。多个 agent 并行改动没有版本保护，建议尽快 `git init` + `.gitignore`（`.venv/`、`__pycache__/`、`.pytest_cache/`、`.env`、`phase0/out/`、`*_workspace/`、`.deps`）

---

## 3. 统一修复方案：建 `paths.py`，禁止零散改路径

新增 `core/paths.py`（或根目录 `paths.py`），所有 16 个文件统一引用，一次消灭 36+ 处硬编码：

```python
"""统一路径与工具解析层：Windows 原路径全部经此映射到 WSL。"""
import os
import shutil
import subprocess
from pathlib import Path

# 工作区根（不依赖 cwd，不依赖环境变量）
WORKSPACE = Path(__file__).resolve().parent          # 若放 core/ 下则改 parents[1]
DELIVER = WORKSPACE / "视频产物"                      # 原 .\视频产物

def _which(*names: str, win_paths: tuple[str, ...] = ()) -> str:
    """WSL 原生优先 → 环境变量覆盖 → Windows exe interop 兜底。"""
    env = os.getenv("WORKBENCH_TOOL_OVERRIDE")
    if env:
        return env
    for n in names:
        if p := shutil.which(n):
            return p
    for wp in win_paths:                              # /mnt/c、/mnt/d 形式
        if Path(wp).exists():
            return wp
    raise FileNotFoundError(f"tool not found: {names} / {win_paths}")

FFMPEG  = _which("ffmpeg")
FFPROBE = _which("ffprobe")
BLENDER = _which("blender")
KRITA_CLI = _which("krita",
                    win_paths=("/mnt/d/krita-cli-master/.venv/Scripts/krita.exe",))

def run_winexe(exe: str, *args, timeout=600) -> subprocess.CompletedProcess:
    """经 interop 跑 Windows exe；cwd 设为 Windows 盘规避 UNC 警告。"""
    return subprocess.run([exe, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          cwd="/mnt/c", timeout=timeout)

# 字体：项目自带优先，其次系统 Noto CJK
FONT_CANDIDATES = [
    str(WORKSPACE / "videodemo/_assets/font.ttc"),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]
FONT = next((p for p in FONT_CANDIDATES if Path(p).exists()), FONT_CANDIDATES[0])
```

要点：

1. **工具名优先于绝对路径**：WSL 里 blender/ffmpeg 都在 PATH 上，`shutil.which` 一把过，Docker 容器里同样成立
2. **Windows 资产显式列 `/mnt/...` 兜底**：仅在 WSL 环境生效，容器里自动跳过
3. **ffmpeg drawtext 字体在 Linux 无盘符冒号转义问题**，直接传 POSIX 路径即可，`vflow/workers.py:256` 的 `D\\:/` 怪写法删除
4. 密钥：`export UPDREAM_API_KEY=...` 写进 `.env`，代码只读 `os.environ`，删掉 powershell 取数逻辑

## 4. 修复核对清单

- [ ] 建 `core/paths.py`（第 3 节方案），16 个文件替换引用，`python -m compileall` + pytest 验证
- [ ] `deliver.py` 归集目标改为 `WORKSPACE / "视频产物"`；各 CACHE 目录改工作区相对路径
- [ ] `updream_adapter.py` / `cloud_pipeline.py`：updream.exe 走 `_which`（含 `/mnt/c/Users/jkuil/bin/` 兜底）
- [ ] `UPDREAM_API_KEY` 落 `.env` + `.gitignore`；删除 powershell.exe 读 Machine 环境变量逻辑
- [ ] `render.py` 字体候选首位加 `_assets/font.ttc`；`workers.py:256` 改用 `paths.FONT`
- [ ] `krita_adapter.py` KRITA_CLI 改 interop 路径（或切 Inkscape，见附录 A）
- [ ] `sovits_voice.py` 标记为「Windows-only，默认走 edge-tts」，不再尝试探测
- [ ] 验证 videodemo 编码器择优在无 AMF 环境落到 libx264
- [ ] ffmpeg 6.1.1 回归：跑 `datasets/cases/` 评测集
- [ ] compose：解决 api/worker 镜像无 Blender 的问题（装上或按能力分流队列）
- [ ] `git init` + `.gitignore`；`_install_scripts/` 移入 `_archive/`
- [ ] 四个 README 的快速开始改为 WSL 命令
- [ ] （可选长期）Inkscape 替代 Krita 自动绘画 + FastMCP 包装，见附录 A

---

## 附录 A：Krita 的 Linux 替代选型（已讨论结论）

项目里 Krita 承担两个角色，替代方案不同：

1. **自动化 AI 绘画**（krita_adapter 的 canvas/color/shape/stroke → PNG）：**不需要 GUI，只需要可编程接口**
   → 首选 **Inkscape**（`apt install inkscape`）：原生 CLI 无头导出 PNG，adapter 的 shape API 与 SVG 元素 1:1 映射，无跨进程协议、无端口、Docker 可跑；ImageMagick 辅助合成/调色
2. **人工精修 GUI**：**GIMP**（apt 装，WSLg 开窗）；想继续用 Krita 笔刷引擎就照旧走 Windows Krita（interop 已验证）
3. **MCP 化**：项目已有 FastMCP 自建 Server 模式（`mcp_integration.py`），把 Inkscape CLI 包成标准 MCP server（`new_canvas/draw_shape/export_png`）即可，不再依赖 kritamcp 私有协议

---

## 附录 B：本次审计的实机验证记录

| # | 验证项 | 结果 |
|---|---|---|
| 1 | WSL `command -v krita` / flatpak / snap | 均无 → Krita 确实未迁入 WSL |
| 2 | `/mnt/c/Program Files/Krita (x64)/bin/krita.exe`、`/mnt/d/krita-cli-master` | 均存在 |
| 3 | WSL 内 `curl 127.0.0.1:5678` / `172.31.0.1:5678` | 拒绝连接 / 超时（NAT + 插件仅绑 Windows 回环） |
| 4 | Windows 侧（经 interop）`curl http://127.0.0.1:5678/health` | `{"status":"ok","plugin":"kritamcp","version":"0.2.0","protocol_version":"1.0.0"}` |
| 5 | WSL 直接执行 `/mnt/d/krita-cli-master/.venv/Scripts/krita.exe health` | 成功：`Krita is running. Plugin: kritamcp v0.2.0`（interop 可用） |
| 6 | WSL 内 `netstat`（经 interop）查 5678 监听者 | krita.exe（PID 12944，快照时刻）自身监听 |
| 7 | blender / ffmpeg / java 版本 | 4.5.18 LTS / 6.1.1 / openjdk 21.0.13.1 |

---

## 附录 C：端到端实测结论（2026-12-26 08:37，无付费云 API 环境）

`UPDREAM_ENABLED=0` 下三条本地链路全部实机跑通（12 vCPU / 无 GPU）：

| 链路 | 命令 | 结果 | 耗时 |
|---|---|---|---|
| animeflow 8 步 | `python anime_pipeline.py "<想法>"` | 540×960 H.264+AAC 16s 成片，含 edge-tts 配音+BGM | 22s |
| cloudflow 本地零积分 | `python local_pipeline.py` | Blender 白模 → **Krita 真实绘画线稿（interop 生效）** → 着色 → 交付 `视频产物/成片/local_pipeline/` | ~1min |
| videodemo 平台版 | `python -m vflow.cli submit --idea "<想法>"` | 7 层 DAG 全自动，H.264+AAC 15.9s 成片 | ~1min |

本轮新修复（§4 清单之外实测发现）：

1. `animeflow/anime_pipeline.py` 硬编码 `h264_amf` → 改用 `paths.video_encoder()` 探测，无 GPU 环境自动落 libx264（此前第 8 步合成必失败）
2. `requirements.txt` 补 `pillow` / `numpy` —— Windows 全局包迁移时丢失，曾致 animeflow 第 2 步、local_pipeline 第 4 步直接 ModuleNotFoundError
3. edge-tts 实测可用（免费但需联网）；Krita interop 实测可用（线稿 backend=Krita 真实绘画）

本地全自动模式的剩余限制（「AI 成分」边界）：

- 剧本 = 规则模板（animeflow/cloudflow 源码明确注释「无 LLM 时」）；绘图 = Pillow 程序化 + Blender 白模；**没有 LLM 剧本、AI 生图、AI 生视频** —— 这些全部依赖付费云，仅 `UPDREAM_ENABLED=1` 时启用
- `.env` 中 `UPDREAM_API_KEY` 仍保留（续费后把开关改 1 即可恢复云端能力），保持 0 时任何步骤都不会尝试调用
- `core/` 框架本身零云依赖可独立运行，但只产出单帧循环视频（无音频），定位是工业化骨架而非成片工具
