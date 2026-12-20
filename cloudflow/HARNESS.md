r"""Harness 方法论迁移 — 从 agentdemo/video 学来的质量门禁体系。

来源：D:\agentdemo\video（web-video-presentation Skill，
复刻 B站 BV1ypdgBCE9B code秘密花园《Harness 实践》）。
"""

# Harness 方法论迁移 — 让 Agent 按标准逐步交付

> 来源：`D:\agentdemo\video` 的 `web-video-presentation` Skill（四阶段 + 硬检查点 + 唯一真相源 + 三级自检）。
> 本项目把这套方法论迁移到 AI 视频生成流水线，新增 `harness.py` 门禁模块。

## 一、从源项目学到的 8 条方法论

| # | 源项目思想 | 本项目落地 |
|---|---|---|
| 1 | 四阶段 + 硬检查点（Plan/Audio 必须停） | `STAGES` 定义 plan/visual/audio/final，每阶段 `StageGate` 门禁 |
| 2 | 唯一真相源（narrations.ts 锁死 5 处一致） | `rule_reviewer` 校验 spec 场景数 = narrations 数 = audio/frames 数 |
| 3 | 独立 reviewer 三级降级 | `subagent_reviewer → llm_reviewer → rule_reviewer` |
| 4 | 双源原则（script 定节拍，article 定画面密度） | 校验每幕同时有 `narration` + `visual` |
| 5 | 反 AI 味检查 | `ANTI_AI_PATTERNS` 禁紫粉渐变/emoji滥用/假插画等 |
| 6 | 第 1 章强制 anchor | `anchor_check()` 检查第 1 幕 visual/narration/shot/lighting/characters 完整 |
| 7 | provider-agnostic | 已有适配器模式（Updream/edge/wanx/krita 多后端） |
| 8 | fail 必须先修完再汇报 | `StageGate.reinject()` 把 fail 项转成修正指令，拒绝放行 |

## 二、新增模块 harness.py

```python
import harness as H

# 1. 阶段门禁（硬检查点）
gate = H.StageGate("plan", reviewer="rule_reviewer")   # 或 llm_reviewer
passed = gate.gate({"spec": spec, "narrations": narrations})

# 2. 第1幕 anchor 检查
anchor = H.anchor_check(spec)

# 3. 三级 reviewer（自动降级）
H.rule_reviewer(stage, artifacts)       # Level 3：本地规则，永远可用
H.llm_reviewer(stage, artifacts)        # Level 2：云端 LLM 独立复核
H.subagent_reviewer(stage, artifacts)   # Level 1：独立 subAgent（本环境降级到 L2）

# 4. 失败回灌
gate.reinject(result)   # 生成修正指令，写到 state/plan_reinject.txt
```

## 三、实测验证（2026-11-28）

| 测试 | 结果 |
|---|---|
| plan 门禁正常产物 | ✅ 放行（3 项证据） |
| 唯一真相源破坏（narrations 缺条） | ✅ 拒绝放行 |
| 反 AI 味（紫粉渐变 + emoji） | ✅ 拒绝放行，命中 2 项 |
| 第 1 幕 anchor 检查 | ✅ PASS（场景 s01 / 全景） |
| **Level 2 LLM reviewer 真实调用** | ✅ 云端 DeepSeek 返回严格审查结论（拒绝"只传元信息不传产物"） |
| 三级降级链路 | ✅ L1→L2→L3 全部可用 |
| 审查日志落盘 | ✅ `state/harness/*_reviews.jsonl` 不可变记录 |
| 接入 local_pipeline | ✅ `[Checkpoint plan] 放行（3 项证据）+ anchor=PASS` |

## 四、与源项目的关键差异

| 维度 | 源项目（知识讲解视频） | 本项目（二次元/AI 视频） |
|---|---|---|
| 舞台 | 网页 1920×1080，step 驱动 | 视频帧序列，scene 驱动 |
| 唯一真相源 | narrations.ts（step 数） | spec.json（scene 数） |
| 画面来源 | CSS/React 内容驱动动画 | Blender 白模 + Krita 绘画 + AI 图生视频 |
| 音频 | 逐 step mp3 + 时间戳对齐 | 逐 scene mp3 + 音画对齐 |
| reviewer | 人工/agent 复核 script/outline/章节 | 规则 + 云端 LLM 复核 spec |

方法论相同，载体不同——这正是 Harness 思想的价值：**不绑定具体工具**。

## 五、简历加分点（新增）

> - 迁移 Agent Harness 方法论到视频流水线：四阶段硬检查点 + 唯一真相源校验 + 三级独立 reviewer（subAgent→LLM→规则自检）+ 反 AI 味门禁 + 首幕 anchor 强制验收，fail 项自动回灌修正后才放行，保证每步产物符合交付标准。

## 六、使用建议

- **日常本地跑**（零积分）：默认 `rule_reviewer`，秒级自检
- **重要交付前**：切 `llm_reviewer`，用云端模型做独立复核（花极少积分）
- **有多 Agent 能力时**：切 `subagent_reviewer`，最隔离的审查

```powershell
cd .\cloudflow
python local_pipeline.py "一个夏日祭的二次元治愈故事" --scenes 2
# 输出会看到 [Checkpoint plan] 放行/拒绝 + anchor=PASS
```

> 源项目：[D:\agentdemo\video\README.md](D:\agentdemo\video\README.md) · [B站原视频](https://www.bilibili.com/video/BV1ypdgBCE9B/) · [Skill 开源](https://github.com/ConardLi/garden-skills)
