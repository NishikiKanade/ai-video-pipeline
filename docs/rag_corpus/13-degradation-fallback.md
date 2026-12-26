# 异常与降级规范

> 依赖失败时的降级路径。降级必须记录 degraded 事件，禁止静默失败。

## TTS 降级

- edge-tts 调用失败（网络超时、声线不可用）→ 重试 2 次 → 仍失败则降级为
  「静音 + 字幕补偿」：保留 BGM，字幕完整烧录，run 记录 degraded=tts_silent。
- 禁止用播放器端 TTS 或录音冒充；降级后音频流仍必须存在（保留 BGM 轨）。

## 数据库降级

- PostgreSQL 不可达 → 自动降级 SQLite（SQLITE_FALLBACK_PATH），事件表结构不变。
- 降级期间 pgvector 检索不可用，RAG 退化为 BM25 单路召回 + 哈希向量，查询延迟上升需在
  响应中标注 degraded=vector_unavailable。
- PG 恢复后需要人工重放迁移，禁止自动双向同步（避免数据冲突）。

## 渲染降级

- CYCLES 渲染超时（单幕 > 180 秒）→ 降级 BLENDER_WORKBENCH（白模渲染），分辨率保持 540x960。
- 分辨率降级（960→540）只允许显式选择，不允许自动触发（用户对清晰度有明确预期）。

## 检索降级

- embedding 模型加载失败 → 降级哈希向量（core/rag.py 的 embed），维度降到 64，
  并在查询响应中标注 degraded=hash_embedding。
- 重排模型加载失败 → 跳过重排直接输出 RRF 融合结果，标注 degraded=rerank_skipped。
- 任何降级都不得改变黄金集评测指标的计算方式（评的是当前真实管线，不是理想管线）。
