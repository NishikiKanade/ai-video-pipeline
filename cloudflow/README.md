# cloudflow — 全程云端视频工作流

本地只做编排和 ffmpeg 封装，**画面/剧本/语音全由远程 API 生成**。适合本机算力有限（无 N 卡）的场景。

## 与 animefactory 的区别

| 维度 | animefactory | cloudflow |
|---|---|---|
| 画面来源 | 本地程序化绘制（Pillow） | **云端 AI 模型生成** |
| 本地算力需求 | 中（逐帧渲染） | **极低**（只做 ffmpeg 拼接） |
| 成本 | 零 | 按积分消耗 |
| 控制平面 | Java（线程池/CAS/八股） | Python（轻量） |
| 产物质量 | 简笔画风格 | 真正 AI 美术图/视频 |

## 架构（★ 剧本→分镜→视频三者同源）

```
用户想法
  → [1] 云端 text: deepseek-v3.2      写剧本（每幕含 narration/subtitle/visual 画面描述）
  → [2] 云端 image: qwen-image-3.0    用 visual 描述生成分镜图
  → [3] 分镜图上传到 Updream 素材库 → 作为首帧 → 云端 video: paiwo-v6max 图生视频
         （prompt 只描述运镜/动作，画面内容由首帧决定，消除割裂感）
  → [4] 云端 audio: speech-2.8-turbo  配音（失败降级 edge-tts）
  → [5] 本地 ffmpeg：每幕烧录对应字幕（ASS 滤镜）→ 拼接 → 混音 → 调色
  → .\视频产物\成片\cloudflow\
```

**关键点**：剧本里的 `visual` 描述同时喂给分镜图生成；分镜图作为视频首帧；
字幕按幕烧录并与旁白时间对齐。三者用同一套视觉，不再割裂。

## 使用

```powershell
cd .\cloudflow
$env:PYTHONIOENCODING='utf-8'

# 只看规划（不花钱）
python cloud_pipeline.py "一个夏日祭的二次元治愈故事" --steps 2 --dry-run

# 1 幕视频（最低成本验证）
python cloud_pipeline.py "一个夏日祭的二次元治愈故事" --steps 1

# 只出图+配音，画面用静态图（省钱）
python cloud_pipeline.py "一个夏日祭的二次元治愈故事" --steps 2 --skip-video
```

## 预算守卫（核心安全机制）

- `MIN_CREDITS = 60`：每步调用前查余额，低于阈值直接停止
- 内容寻址缓存：同 prompt 不重复调用（命中直接读本地）
- 幂等键：网络失败重试复用同一 key，不重复扣费
- 实测消耗：1 幕（1 图 + 1 视频 + 1 配音）约 155 积分（余额 365→220）

## 实测结果（2026-11-28）

| 验证项 | 结果 |
|---|---|
| dry-run 规划 | ✅ 五步编排正确 |
| 云端剧本 | ✅ deepseek-v3.2 生成 1 幕剧本 |
| 云端图片 | ✅ qwen-image-3.0，支持 9:16，约 15 积分/张 |
| 云端视频 | ✅ paiwo-v6max，720×1280，画质为真正 AI 动画风格 |
| 云端配音 | ✅ speech-2.8-turbo 可用（本次账号上可用） |
| 成片 | ✅ 4 秒 / 720×1280 / H.264+AAC / 0.98MB |
| 自动交付 | ✅ 归集到 `视频产物\成片\cloudflow\cloud_*.mp4` 及 `latest.mp4` |
| 画面质量 | ✅ 抽帧确认：夏日祭灯笼/浴衣少年/金鱼摊，吉卜力风格 |

## 踩坑记录

1. `MODELS` 缺 audio/music key → `KeyError`，补齐白名单
2. `--skip-video` 未在 compose 中贯通 → 意外生成视频多花 140 积分；修复为 `with_video` 参数全链路传递
3. **drawtext 字幕烧录失败**：本机 ffmpeg 缺 fontconfig（`Fontconfig error: Cannot load default config file`），drawtext 加载字体必失败。改用 **ASS 字幕滤镜（libass）** 成功，中文正常显示
4. 图生视频参数：上传分镜图得 URL → `--param image=<url>`，配合 `operation=image_to_video`（实测 paiwo-v6max 支持）

## ★ 上下文工程约束（标准化交付）

用 `context.py` 把用户想法编译成受约束的 `spec.json`，让 AI 按步骤产出符合交付标准的成果：
- 风格锚 + 角色稳定标记逐字复制（解决画风/人物漂移）
- 结构化分镜表（景别/运镜/光影词表）+ 校验门禁 + 失败回灌
- 音画对齐（先配音再调画面，冻结末帧防失真）

详见 [CONTEXT_ENGINEERING.md](CONTEXT_ENGINEERING.md)。

## 多短片连贯拼接

用 `continuity.py` 把多个短片拼成更长的连续剧：尾帧锚定续写 + 前情提要卡 + 交叉溶解。
详见 [CONTINUITY.md](CONTINUITY.md)。本地验证产出 49.6 秒连续剧（5 段拼接）。

## ★ 本地模式：先搭框架再生成（零积分）

`local_pipeline.py` 按视频思路实现：AI 操作 Blender 搭白模框架（角色/场景/机位/打光）
→ 线稿 → 基于框架着色 → 补帧 → 合成。白模结构真实参与最终画面约束。
详见 [LOCAL_FRAMEWORK.md](LOCAL_FRAMEWORK.md)。实测 8 秒成片，零积分。

## Harness 方法论门禁（从 agentdemo/video 迁移）

`harness.py` 实现四阶段硬检查点 + 唯一真相源校验 + 三级独立 reviewer + 反 AI 味门禁 + 首幕 anchor。
详见 [HARNESS.md](HARNESS.md)。已接入 local_pipeline，实测 LLM reviewer 严格复核通过。

## ★ Agent 工程三大实战（LangGraph / MCP / 多 Agent）

- `langgraph_flow.py` — StateGraph 六节点 + reducer + 条件边门禁 + checkpoint + stream 观测
- `mcp_integration.py` — 真实 Krita MCP 原生协议客户端（动态发现+batch）+ FastMCP 自建 Server
- `multi_agent.py` — supervisor/worker/reviewer 三角色，3 任务并行 3 成功 0 失败

详见 [AGENT_STACK.md](AGENT_STACK.md)。全部零积分实测通过。

## 制作框架（等有积分再实测）

新增 `postfx.py`（音效轨/口型同步/缩略图总表）和 `planner.py`（预算规划/安全暂停/断点续跑），
全部本地实现零积分。当前余额 80 不够 3 集（预估 485），框架会安全暂停。
详见 [FRAMEWORK.md](FRAMEWORK.md)。

## 剩余工作

- 多幕视频的镜头衔接（目前每幕独立 4 秒，直接拼接）
- 字幕烧录（当前旁白是音频，画面无字幕）
- BGM 云端音乐生成（模型参数待确认）
- 接 Updream 的 timeline 节点做更专业的多镜头编排

> 模型可用性清单：`../videodemo/Updream可用模型实测.md`
