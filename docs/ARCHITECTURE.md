# AI 视频工作台工业级架构（Phase 0 基线）

## 1. 总览

```
                 ┌──────────────────────────────────────────┐
 浏览器 ────────▶ │ FastAPI 控制面 (8090)                     │
                 │  - 任务/节点状态  - OTel Trace  - 降级策略 │
                 └───────┬──────────┬───────────┬────────────┘
                         │          │           │
                 ┌───────▼──┐ ┌─────▼────┐ ┌────▼─────────┐
                 │PostgreSQL│ │  Redis   │ │ Jaeger+Grafana│
                 │ 16 (WAL) │ │ 缓存/锁  │ │ 16686 / 3000 │
                 └──────────┘ └──────────┘ └──────────────┘
                         │
                 ┌───────▼──────────────────────────────┐
                 │ Blender 4.5 LTS headless (CPU)       │
                 │ Workbench → Cycles CPU → 静态帧降级   │
                 │ + ffmpeg 封装 (H.264/AAC)            │
                 └──────────────────────────────────────┘
```

## 2. 组件隔离（Docker Compose）

| 服务 | 镜像 | 端口 | 职责 |
|---|---|---|---|
| postgres | postgres:16-alpine | 5432 | 任务/节点/副产品/trace 摘要/记忆/RAG 元数据 |
| redis | redis:7-alpine | 6379 | 内容寻址缓存、上下文缓存、幂等锁 |
| jaeger | jaegertracing/all-in-one:1.76.0 | 16686, 4317, 4318 | OTLP 链路追踪 |
| grafana | grafana/grafana:11.5.0 | 3000 | 指标与日志面板 |

Phase 1 将增加 `api`、`worker`、`renderer` 三个独立镜像，按 CPU 配额隔离；Blender 渲染任务通过 `render` 容器执行，避免污染控制面依赖。

## 3. 端到端可观测与归因

- 每次运行分配 `run_id`，作为 `trace_id` 的业务锚点。
- OTel span 层级：`render.run` → `script.generate` / `blender.previs` / `blender.render` / `ffmpeg.mux` / `gate.validate`。
- span 属性：`run_id`、`node`、`engine`、`degraded`、`artifact.path`、`cache.hit`、`prompt.version`、`tool.version`。
- Jaeger 查看单次全链路；PostgreSQL `run_events` 保存结构化节点/副产品状态，供轻量 Web 实时监控（Phase 2）消费。

## 4. 全流程降级策略

| 节点 | 主路径 | 降级 1 | 降级 2 | 兜底 |
|---|---|---|---|---|
| 脚本/分镜 | LLM 结构化输出 | 规则模板 | 预设剧本 | 固定样例 |
| 渲染 | Cycles CPU 低采样 | Workbench | 首帧 PNG 循环 | 占位图 + 错误归因 |
| 音频 | edge-tts / 本地 TTS | 静音轨 | — | 无音轨 MP4 |
| 存储 | PostgreSQL | SQLite 本地 | — | 内存态（仅调试） |
| 缓存 | Redis | 进程内 LRU | 禁用缓存 | — |

降级事件写入 OTel span（`degraded=true`）与 `run_events`，保证「可归因」。

## 5. 上下文、缓存与记忆（Phase 3+）

- **提示词前置增强**：按 spec 注入风格锚、角色稳定标记、安全区/画布常量、历史反馈摘要。
- **工具上下文配置**：按节点声明允许的工具集与参数 schema，减少模型可见 token。
- **多级缓存**：内容寻址缓存（sha256 tool+params）→ 上下文缓存（spec hash）→ RAG 检索缓存（query hash + TTL）。
- **多路召回与重排**：BM25（关键词）+ pgvector（语义）→ RRF 融合 → 轻量 cross-encoder/规则重排。
- **记忆过期**：用户修改意见与长期记忆带 `source`、`confidence`、`last_used_at`、`ttl`，定期衰减与归档。

## 6. 数据一致性与版本控制

- PostgreSQL WAL + 事务；表迁移由 Alembic 管理，每次升级可回滚。
- 写操作使用乐观锁 `version` 字段（CAS）：`UPDATE ... WHERE version = :expected`。
- 产物与配方按 `run_id` 版本化，存 SHA256 manifest；回滚 = 切换到指定 `run_id` 的配方与产物。
- 并发渲染由 Redis 分布式锁 + PostgreSQL 任务状态双保险。

## 7. 质量门禁与回归

- 固定评测集 `datasets/cases/*.json`：创意 → 期望 schema / 镜头数 / 时长 / 门禁结果。
- pytest 分层：单元测试（纯函数）→ 集成测试（Compose 服务）→ 渲染冒烟（Workbench 1 帧）→ 数据集回归。
- CI（Phase 4）：`pytest -q` → `alembic upgrade head` → 渲染冒烟 → 产物校验 → 失败阻断合并。

## 8. Phase 0 已验证事实

- WSL Ubuntu 24.04：12 vCPU / 7.4 GiB / 953 GiB 空闲，Docker 29.10.2 + Compose v5.8.1。
- Blender 4.5.18 LTS 无头渲染：Workbench 0.85s / Cycles CPU 1.15s / EEVEE Next 72s（320×180）。
- `cloudflow/blender_previs.py` 在 Blender 4.5 成功输出 540×960 PNG；ffmpeg 封装 24 帧 H.264 MP4 通过 ffprobe。
- Compose 四服务全部 Up；OTel trace 成功进入 Jaeger（`render.run` 与 `blender.previs` 可见）；pytest 4 passed。
