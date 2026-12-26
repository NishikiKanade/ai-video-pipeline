# videodemo — Agent 视频工作流平台

从「脚本契约 → 外部神经语音 → 真实时长时间轴 → **Blender 3D 背景** → 逐帧渲染 → 门禁 → **ffmpeg 调色** → 合成」的完整工程化流水线。
所有前面讨论的效率优化（缓存/事件溯源/持久化/Kahn 调度/令牌桶/熔断/CAS/并发/版本/清理/编码器择优）都已落地并验证。
**本机软件（Blender / ffmpeg / Krita）已接入各步骤提高成片质量。**

> **统一交付**：代表成片已归集到 `.\视频产物\成片\videodemo\`，全项目清单见该目录的 README.md。

## 两套入口

| 入口 | 说明 |
|---|---|
| `python render.py` | 单文件简易版（纯 2D，产出 `_workspace/out/demo.mp4`） |
| `python -m vflow.cli <命令>` | **平台版**（推荐，全优化 + 本机软件增强） |

## 快速开始（平台版）

```powershell
cd .\videodemo
$env:PYTHONIOENCODING='utf-8'   # 可选：修复控制台中文乱码

# 查看 DAG（Kahn 分层，7 层，自动检测环）
python -m vflow.cli dag

# 提交单个视频（默认启用质量增强：Blender 背景 + ffmpeg 调色）
python -m vflow.cli submit --idea "向量数据库入门"

# 多视频并发（信号量控制并发度）
python -m vflow.cli submit-many --ideas "创意A" "创意B"

# 查看状态 / 事件链路 / 缓存命中率
python -m vflow.cli status
python -m vflow.cli events <run_id>
python -m vflow.cli cache <run_id>

# 验证成片流信息 / 清理过期产物 / 列出可用中文声音
python -m vflow.cli verify <run_id>
python -m vflow.cli cleanup
python -m vflow.cli voices
```

## 本机软件接入（提高成片质量）

| 步骤 | 本机软件 | 产出 | 提升 |
|---|---|---|---|
| `gen_assets` | **Blender 5.2.2** 无头渲染 | 3D 低多边形背景 PNG（540×960，Workbench 引擎，无需 GPU） | 画面有纵深感，不再是纯平面 |
| `render_frames` | PIL + numpy | 3D 背景 + 2D 信息图半透明叠加；字幕区深色蒙版 | 保留纵深，文字清晰 |
| `finalize` | **ffmpeg 9.0.2** 滤镜链 | `eq` 统一色调 + `unsharp` 锐化 + `vignette` 暗角 + `drawtext` 水印 + `lanczos` 超分 | 全部由 `presets.json` 驱动；**一次编码完成，不额外重编码** |
| `finalize` | ffmpeg **AMF** | H.264 硬件编码（显式 `-b:v 1200k`，AMF 不支持 CRF） | 合成快，文件 2.5MB |
| `make_cover` | ffmpeg 单帧导出 | 每 run 一张标准化封面 PNG（按预设 `cover_frame` 取帧） | 配套产出，封面风格统一 |
| 人工精修 | **Krita 5.2.13** | `krita_open_me.txt` 提示文件（GUI 程序，不阻塞流水线） | 可选：人工打开背景精修后覆盖，流水线自动采用 |

**标准化配置**：`presets.json` 集中管理画布/调色/水印/编码/封面参数，含 `vector_explainer`、`cinematic` 两套预设；`vflow/config.py` 的 `get_preset(name)` 切换。新增系列只需加一段预设，不改代码。

**质量开关**：`vflow/pipeline.py` 的 `USE_QUALITY = True/False`。关掉则纯 2D、无调色（最快）。

**失败降级**：Blender 渲染超时/失败 → 自动退回纯 2D 背景，流水线不中断。

## 本机工具探测结果

| 工具 | 路径 | 能力 |
|---|---|---|
| Blender | `D:\blender\blender.exe` | 5.2.2 LTS，Workbench 无头渲染 ✓（装了 blender-mcp-ultra 插件，端口 9877） |
| Krita | `C:\Program Files\Krita (x64)\bin\krita.exe` | 5.2.13，仅 GUI，无 CLI 无头滤镜能力 |
| Live2D | `D:\tools\Live2D Cubism 5.1\CubismEditor5.exe` | 5.1.03，GUI（未接入自动化） |
| ffmpeg | `D:\ffmpeg-9.0.2-essentials_build\bin\ffmpeg.exe` | 9.0.2，AMF 编码 + 全套调色滤镜 ✓ |

## 已验证结果（2026-11-27 本机实测）

| 优化项 | 验证结果 |
|---|---|
| **Blender 3D 背景** | 首次渲染 558KB PNG；第二次 **缓存命中**（`gen_assets cache_hit`），不重复渲染 |
| **画面质量** | 3D 纵深 + 2D 信息图叠加 + 字幕深色蒙版，抽帧目视确认无乱码、文字清晰 |
| **ffmpeg 调色 + 水印** | `finalize started {preset: vector_explainer}`；eq/unsharp/vignette/drawtext 一次编码完成，抽帧确认右下角水印清晰 |
| **标准化预设** | `presets.json` 驱动全部参数，含两套预设；切换 preset 不需改代码 |
| **封面产出** | 每 run 一张 `{run_id}_cover.png`（379KB），`make_cover completed` 事件记录 |
| **编码器择优** | 探测到 AMD AMF 可用，显式码率限制，成片 2.5MB（15.9s） |
| **Blender 背景缓存** | 第二次提交 `gen_assets cache_hit`，不重复渲染（省约 5s） |
| **外部神经语音** | edge-tts `zh-CN-XiaoxiaoNeural`，联网合成 |
| **缓存命中** | TTS 第三次同脚本 **4 hit / 0 miss，100%**；Blender 背景也命中 |
| **事件溯源** | 200+ 条事件，进度/门禁/缓存/资产/失败全链路可回放 |
| **SQLite/WAL 持久化** | 全部 run 落盘，24+ 条音频产物 |
| **门禁 + 失败回灌** | 非法脚本被拦截，给出 3 条具体 reasons |
| **多视频并发** | 2 run 并发提交，均成功出片 |
| **音画同步** | 按真实音频时长渲染，成片 15.89s ≈ 时间轴 15.912s |
| **版本控制 / 清理** | artifacts 带版本与 recipe；cleanup 分级保留期 |

## 目录结构

```
videodemo/
├── script.json          # 脚本契约层（场景/旁白/字幕/配色/时长）
├── render.py            # 简易版全流程（复用其绘制函数）
├── vflow/               # 平台包
│   ├── config.py        # 路径与参数集中配置
│   ├── store.py         # SQLite/WAL + 事件溯源 + CAS + 版本
│   ├── cache.py         # SHA256 内容寻址 + LRU + 布隆 + 磁盘缓存
│   ├── scheduler.py     # Kahn DAG / 令牌桶 / 熔断 / 空闲检测 / 工具锁
│   ├── gates.py         # 规则门禁 + 视觉抽检 + 编码器探测
│   ├── assets.py        # ★ 本机软件资产层：Blender 背景 + Krita 提示
│   ├── workers.py       # 7 个流水线节点（含调色滤镜链）
│   ├── pipeline.py      # 编排：门禁回灌 + 断点续跑 + 多 run 并发 + 质量开关
│   └── cli.py           # 命令行入口
├── _assets/             # Blender 无头脚本 blender_bg.py
├── _deps/               # edge-tts 等本地依赖（pip --target）
└── _workspace/          # 所有中间文件总文件夹
    ├── _platform/       # pipeline.db + cache/
    ├── audio/           # 分句语音 + 拼接旁白
    ├── runs/<run_id>/   # timeline + assets(Blender背景) + frames + qc 报告 + krita 提示
    └── out/             # 成片 mp4 + 预览图
```

## 关键设计（对应《视频工作流搭建指南.md》）

| 铁律 | 落地位置 |
|---|---|
| AI 只产出脚本 JSON | `script.json` 契约层 + `write_script` 规则门禁 |
| 时间轴由真实音频时长反推 | `build_timeline` 用 ffprobe 测真实时长 |
| 流程控制权在代码 | `pipeline.py` 固定 7 层 DAG，Kahn 校验；不让 LLM 自由路由 |
| 质量靠可验证门禁 + 失败回灌 | `gates.py` + `qc_gate` fail → `write_script` 带 reasons 重试（≤3 次） |
| 本机软件提高质量 | Blender 3D 背景 + ffmpeg 调色 + AMF 编码；Krita 人工精修入口 |
| 中间文件集中管理 | 全部归 `_workspace/` |
| Java 八股迁移 | CAS 状态流转、令牌桶、LRU+布隆、Kahn 拓扑、生产者消费者 |

## 踩过并修复的 bug（决策日志）

1. **包名 `platform` 与标准库冲突** → 重命名为 `vflow`（否则 aiohttp 无法导入）
2. **SQLite 未 commit** → `db()` 上下文管理器加 `commit()/rollback()`（事件全丢）
3. **布隆过滤器误判跨 run 缓存** → 磁盘作为权威，bloom 只做快速否定提示
4. **缓存命中返回 bytes 而非路径** → 命中时也落场景 mp3 文件
5. **控制台 GBK 编码** → 去掉特殊字符 / `PYTHONIOENCODING=utf-8`
6. **Blender Vector 减法类型错误** → 用 `mathutils.Vector`
7. **3D 背景叠加后字幕被干扰** → 亮度阈值提高 + 字幕区深色蒙版
8. **成片从 1MB 暴涨到 37MB** → noise 颗粒不可压缩 + AMF 忽略 CRF；去掉 noise，AMF 改显式 `-b:v 1200k`，降到 2.6MB
9. **drawtext 字体路径转义** → Windows 盘符冒号在 ffmpeg 滤镜里需双反斜杠 `D\\:`；字体复制到项目内 `_assets/font.ttc`，实测确认

## 下一步（W1–W6 剩余）

- 接 LLM 自动生成/修正脚本（当前 `write_script` 是加载 + 规则校验，回灌原因已备好接口）
- 把 `check_visual` 换成真 VLM 审阅（rubric 逐项 yes/no + 校准）
- Live2D Cubism 角色动画（GUI 工具，需人工导出参数后接入）
- Remotion 字幕片头 / AI 生成画面

> 完整路线见 [视频工作流搭建指南.md](../视频工作流搭建指南.md)。
