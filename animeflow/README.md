# animeflow — 二次元视频流水线

一个命令把「用户想法」变成二次元风格视频。每一步产物按分类文件夹整理，全流程可复现、带缓存、速度优化。

> **统一交付**：代表成片已归集到 `.\视频产物\成片\animeflow\`，全项目清单见该目录的 README.md。

## 快速开始

```powershell
cd .\animeflow
$env:PYTHONIOENCODING='utf-8'
python anime_pipeline.py "一个关于夏天的治愈校园故事"
python anime_pipeline.py "热血科幻冒险：少年与机甲踏上宇宙征程"
python anime_pipeline.py "悬疑推理：雨夜的侦探与神秘信件"
```

## 流水线 8 步 + 产物文件夹

| 步骤 | 产物文件夹 | 内容 |
|---|---|---|
| 1 剧本 | `01_script/script.json` | 根据想法生成场景/旁白/字幕/风格 |
| 2 人设 | `02_character/character_sheet.png` | **原创**角色设定图（风格标签驱动，不临摹现成 IP） |
| 3 分镜 | `03_storyboard/sb_*.png` | 四格分镜草图 |
| 4 关键帧 | `04_keyframe/kf_*.png` | 每场 2 张关键帧原画 |
| 5 补帧 | `05_inbetween/*.png` | 关键帧间插值（线程池并行写盘） |
| 6 上色打光 | `06_render/*.png` | 暖光+冷补光+统一调色（独立步骤，产物独立） |
| 7 音频 | `07_audio/` | edge-tts 配音 + ffmpeg 合成 BGM |
| 8 合成 | `08_final/anime.mp4` + `cover.png` | H.264(AMF)+AAC 成片 + 封面 |

缓存：`_cache/`（人设/分镜/关键帧/TTS 按内容 hash 缓存，重跑命中）。

## 风格特化

`config.py` 的 `STYLE_TAGS` 定义风格 → 配色/明暗映射：
赛璐璐 / 热血 / 治愈 / 科幻 / 悬疑 / 日常。
从用户输入关键词自动匹配；也可扩展 alt 映射表。

## 速度优化（实测）

| 优化 | 效果 |
|---|---|
| 人设/分镜/关键帧/TTS 内容寻址缓存 | 重跑时秒级 → 毫秒级（例：人设 52ms→8ms） |
| 补帧线程池并行写盘 | 10.9s → **3.7s** |
| 光罩预计算 + 渲染并行写盘 | 27s → **11s** |
| 并行 TTS（`asyncio.gather`） | 4 句配音并行合成 |
| 全程总耗时（384 帧） | **约 20 秒** |

**踩坑记录**：曾误判瓶颈为计算，用 numpy 向量化反而从 44s 变 74s；实测定位瓶颈是 PNG 写盘（释放 GIL），改线程池并行后降到 20s。教训：优化前先实测定位瓶颈。

## GPT-SoVITS 音色后端（可选）

本机已装 GPT-SoVITS v2pro（`D:\gptvits\...\GPT-SoVITS-v2pro-20250604`），带三月七 7 种情绪参考音频。
**注意：GPT-SoVITS 是语音合成/音色克隆模型，不是视频模型**——它提升的是配音环节。

```powershell
python sovits_voice.py       # 能力探测：available/cuda
```

探测结果：`available=true, cuda=false`。本机无独显，CPU 推理单句 >13 分钟，
所以集成层设计为**可选异步后端**：默认 edge-tts 快速出片；需要专属音色时
后台跑 GPT-SoVITS 并按内容 hash 缓存复用；失败/超时自动降级 edge-tts。
独显机器上把 `USE_SOVITS=True` 即启用三月七音色，`sovits.synth()` 已实现缓存与超时保护。

## 三种风格视频批量生成

```powershell
python three_videos.py
```

一次生成 3 个不同种类的二次元视频（各 16 秒，产物在 `08_final/<slug>/`）：

| 视频 | 风格 | 视觉 | 配音 |
|---|---|---|---|
| 樱花下的约定 | 治愈 | 粉暖色 + 飘落花瓣 | 晓晓女声（温柔） |
| 机甲少女的最后一战 | 热血 | 红黑背景 + 放射速度线 | 云希少年音（激昂） |
| 雨夜侦探 | 悬疑 | 冷暗色调 + 雨丝 | 云健男声（低沉） |

实测：每个 16.0s、约 2.3MB，H.264(AMF)+AAC。标题颜色按背景明暗自动适配。

## 定制短片

```powershell
python sad_ai_story.py   # 《上下文已满》AI 少女的遗忘，25 秒五幕情绪递进
```

## 版权红线

**不抓取、不仿照网上现成作品的人物设定图**。人设是风格标签（配色/明暗）驱动的原创程序化绘制，产出物可商用。若要接外部图生模型，也应只提取风格关键词，不以现成角色为参考图照搬。

## 与 videodemo 平台的关系

- 独立项目，但复用 `videodemo/_deps/edge-tts` 与 ffmpeg/Blender 环境
- videodemo 侧重工程化平台（事件溯源/门禁/缓存/并发/版本）
- animeflow 侧重二次元特化（人设/分镜/原画/补帧/打光/配音一条龙）

## 扩展点

1. `step_script` 接 LLM：把模板化剧本换成 LLM 生成 + Pydantic 校验
2. `draw.py` 接图生模型：把程序化人设/原画换成 AI 生成（风格词驱动）
3. Live2D Cubism（本机 5.1，GUI）人工做角色动画后导出参数接入
4. BGM 换真实音乐生成模型（当前 ffmpeg sine 合成只是占位）
