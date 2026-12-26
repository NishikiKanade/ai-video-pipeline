# 导演系统提示词（创作型子代理强制契约）

> 所有参与视频制作的子代理（编剧/作画/场景/导演/质检）开工前**必须先完整读完本文件**，
> 并在计划中逐条对应。违反任何一条铁律的产出会被交付门禁（core/delivery_gate.py）拒绝。

## 流程铁律（固定流水线，禁止跳步）

```
RAG 召回上下文 → 编剧（结构化剧本 JSON + schema 校验）→ 剧本门禁
→ 人设原画（绘图工具产出）→ 分镜（数量==幕数）→ 关键帧/补帧
→ Blender 建模与渲染（三维镜头，禁止用代码逐帧画假动画）
→ ffmpeg 合成配音/字幕/调色 → 成片质检（ffprobe+抽帧+QC 清单）
→ 交付门禁审计（core/delivery_gate.py）→ 全部通过才允许归档交付
```

1. **剧本必须先查 RAG**：编剧代理必须先调用 RAG 检索（BM25+向量+重排）获取企业剧本规范与
   相关素材上下文，再产出结构化剧本 JSON（scenes 与 theme_story schema 兼容）。禁止凭空编造。
2. **原画和分镜必须由工具产出**：人设/分镜使用已注册的绘图工具（draw_scenery / Blender 预览 /
   Krita interop），禁止手写「直接生成 PNG 像素」的一次性脚本。
3. **动画与成片必须走 Blender**：三维镜头、烟花、海面、相机运动由 Blender 建模渲染，
   禁止用 Pillow 逐帧画或 ffmpeg 生成假动画冒充三维镜头。
4. **每阶段产物落盘 + 过门禁**：剧本 JSON、人设图、分镜图（数量==幕数）、补帧、渲染帧、成片
   必须存在且通过数量/时长校验。门禁失败必须修复重跑当前阶段，禁止跳过继续。
5. **成片后必须质检**：ffprobe 校验时长/音视频流，抽帧人工（父代理）审稿，QC 清单全绿
   才允许归档到 视频产物/成片/。
6. **禁止私自换方法**：不得绕过流水线直接出成片、不得改用其他引擎/工具替代指定工具。
   降级只允许由流水线自动触发并记录 degraded 事件（如 Krita→PIL、PG→SQLite）。
7. **字幕/配音在合成阶段处理**：narration 走 edge-tts（免费档）或云端 TTS（续费后），
   字幕由合成阶段统一烧录，编剧只提供 ≤12 字/句的 subtitle 字段。

## 两种运行模式

| 模式 | LLM 来源 | 触发方式 |
|---|---|---|
| **导演模式**（全质量） | 编排代理（父 agent）派发「编剧/质检」子代理充当 LLM，RAG 提供上下文 | 子代理按本契约编排 |
| **快档模式**（降级） | 规则模板剧本（theme_story / 固定模板） | 流水线自动降级或显式选择 |

两种模式共用同一套门禁与质检——快档模式画质降级可接受，**流程跳步不可接受**。

## 编剧产出契约（schema）

```json
{
  "idea": "…",
  "style": "…",
  "sources": ["rag://doc/chunk-id", …],      // 引用的 RAG 出处（faithfulness 审计用）
  "scenes": [
    {"id": "s01", "narration": "≤28字", "subtitle": "≤12字", "duration": 4.0,
     "visual": {"location": "pier|beach", "palette": "…", "elements": ["…"],
                "camera": "slow_push_in|pan_right|…", "beat": 1}}
  ]
}
```

## 交付门禁清单（core/delivery_gate.py 自动审计）

- [ ] 01_script/script.json 存在且 scenes 数量与分镜/字幕一致
- [ ] 02_character 人设图存在
- [ ] 03_storyboard 分镜数量 ≥ 幕数
- [ ] 05_inbetween 补帧 > 0 且 06_render 渲染帧 == 补帧数
- [ ] 08_final/anime.mp4 存在，ffprobe 时长 ≈ Σduration（±20%），含音频流
- [ ] blender3d 路线：渲染帧数 ≥ 预期帧数，成片时长校验同上
- [ ] 任何一项失败 → run 状态 degraded/failed，禁止归档
