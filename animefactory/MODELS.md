# 外部模型接入指南 — 视频生成模型与语音合成模型

animefactory 默认用程序化绘制 + edge-tts 出片（约 20 秒）。
本文说明如何把**外部视频生成模型**和**外部语音合成模型**接进来，以及已经实测的降级机制。

---

## 1. 接入架构：只替换"素材来源"，不动流水线

```
                    ┌─ 程序化绘制（默认，稳定可控）
画面来源 ───────────┼─ wanx 文/图生视频（填 DASHSCOPE_API_KEY 即用）
                    └─ kling 图生视频（接口骨架）
                              │
                              ▼
                   抽帧为 PNG 序列（统一 540×960/24fps）
                              │
         ┌────────────────────┼────────────────────┐
         ▼                    ▼                    ▼
    render（打光调色）   audio（配音+BGM）    final（AMF编码+字幕+封面）
         └────────────────────┼────────────────────┘
                              ▼
                    流水线其余部分完全复用
```

**核心原则**：外部模型只负责产生"画面素材"或"语音素材"，
后续的时间轴对齐、字幕、调色、混音、编码全部由确定性代码完成——
这样既用上了外部模型的质量，又保留了工程的可控性。

---

## 2. 语音合成模型（tts_adapter.py）

### 2.1 三个后端

| 后端 | 环境变量 | 说明 | 本机状态 |
|---|---|---|---|
| `edge`（默认） | — | edge-tts 神经语音，联网，快 | ✅ 可用 |
| `sovits` | `TTS_BACKEND=sovits` | GPT-SoVITS 音色克隆，本机离线 | ⚠️ 可用但无 CUDA（单句 >13 分钟） |
| `openai` | `TTS_BACKEND=openai` + `OPENAI_API_KEY` | 任意 OpenAI 兼容 `/audio/speech` 端点 | 填 key 即用 |

### 2.2 使用方式

```powershell
# 默认 edge-tts
java ... animefactory.Factory submit "一个治愈的校园故事"

# 用 GPT-SoVITS 音色（本机：慢，建议先离线预生成到缓存）
$env:TTS_BACKEND='sovits'
java ... animefactory.Factory submit "..."

# 用外部 OpenAI 兼容 TTS（填 key 后）
$env:TTS_BACKEND='openai'
$env:OPENAI_API_KEY='sk-xxx'
$env:OPENAI_BASE_URL='https://api.openai.com/v1'   # 可换自建/兼容端点
$env:TTS_MODEL='tts-1'
java ... animefactory.Factory submit "..."
```

### 2.3 保障机制（实测）

- **内容 hash 缓存**：同一段文本 + 同一后端命中缓存直接复用，不重复调用
- **并行合成**：8 线程池并行，4 句配音总耗时约 4 秒
- **失败自动降级**：主后端失败 → 自动切 edge-tts，流水线不中断

**实测降级验证**：设置 `TTS_BACKEND=openai` 但不给 key，提交任务后：
- 状态 DONE、成片 2.36MB、总耗时 22.4 秒
- 事件日志记录 `TTS_FALLBACK s01: 未设置 OPENAI_API_KEY`
- 结论：外部后端不可用时系统仍稳定出片

---

## 3. 视频生成模型（video_adapter.py）

### 3.1 三个后端

| 后端 | 环境变量 | 说明 | 本机状态 |
|---|---|---|---|
| `programmatic`（默认） | — | 程序化绘制关键帧 + 插值 | ✅ 可用 |
| `wanx` | `VIDEO_BACKEND=wanx` + `DASHSCOPE_API_KEY` | 阿里 wanx2.1 文生/图生视频（异步任务：提交→轮询→下载） | 填 key 即用 |
| `kling` | `VIDEO_BACKEND=kling` + `KLING_API_KEY` | 可灵图生视频（接口骨架，需填实际端点） | 骨架 |

### 3.2 使用方式

```powershell
# 用 wanx 生成每幕视频（需 DASHSCOPE_API_KEY）
$env:VIDEO_BACKEND='wanx'
$env:DASHSCOPE_API_KEY='sk-xxx'
$env:WANX_MODEL='wanx2.1-t2v-turbo'   # 可选，默认此模型
java ... animefactory.Factory submit "一个热血的机甲冒险"
```

### 3.3 接入细节

- **接入点**：`keyframe` 之后、`inbetween` 之前
- **每幕生成 3–5 秒**视频（遵循"短镜头防漂移"原则）
- **自动抽帧**：AI 视频 → ffmpeg 统一分辨率/帧率 → PNG 序列 → 走原渲染流程
- **提示词**：自动由 `风格 + 字幕 + 旁白` 拼成
- **缓存**：按 `backend + prompt + seed` hash，命中不重复调用
- **失败降级**：模型调用失败 → 回退程序化关键帧插值

### 3.4 实测降级验证

设置 `VIDEO_BACKEND=wanx` 但不给 key，提交任务后：
- 状态 DONE、成片 2.35MB、总耗时 20.9 秒
- 每幕自动降级为程序化画面
- 结论：视频模型不可用时系统仍稳定出片

---

## 4. 适配器状态查询

```powershell
python worker\tts_adapter.py       # TTS 后端状态
python worker\video_adapter.py     # 视频后端状态
```

当前实测输出：

```
TTS:  default=edge | edge=ready(联网) | openai=需要 OPENAI_API_KEY | sovits=available=True,cuda=False
VIDEO: default=programmatic | programmatic=ready | wanx=需要 DASHSCOPE_API_KEY | kling=骨架
```

---

## 5. 关键设计决策

| 决策 | 原因 |
|---|---|
| 适配器模式统一接口 | 换模型不改流水线代码，只改环境变量 |
| 外部模型只产素材 | 可控性/可复现性由代码保证，避免扩散模型错位/字幕乱码 |
| 短镜头 3–5 秒 | 长视频漂移严重，业界标准做法 |
| 内容 hash 缓存 | 抽卡式生成很贵，重复生成必须缓存 |
| 失败自动降级 | 外部 API 不稳定，不能让整个流水线挂掉 |
| GPT-SoVITS 不默认启用 | 本机无 CUDA，CPU 单句 >13 分钟，硬接会拖垮体验 |

---

## 6. 填 key 后的验证清单

拿到真实 API key 后，按此顺序验证：

1. `python worker\tts_adapter.py` 确认后端显示 ready
2. 单句 TTS 调用 → 检查输出音频时长与内容
3. 提交单个视频 → 检查 audio 步骤事件里的 `backend=` 字段
4. 视频模型同理：先单幕生成 → 检查抽帧数量 → 再跑全流程
5. 对比质量：外部模型 vs 程序化，看画面/语音是否真的提升
6. 成本核算：按调用次数 × 单价，确认可接受

---

## 7. 诚实边界

- 当前环境没有配置视频/语音云 API key，外部模型路径是**接口写完 + 降级机制实测**，
  真实 API 调用需要你填入 key 后验证
- wanx 端点是按阿里云当前 API 结构写的，实际版本若变更需对照官方文档调整
- kling 只是接口骨架，需要填实际端点
- GPT-SoVITS 在本机（无 CUDA）不适合实时使用，适合离线预生成音色后缓存

> 配套：主文档 `README.md`，二次元流水线 `../animeflow/PROJECT.md`
