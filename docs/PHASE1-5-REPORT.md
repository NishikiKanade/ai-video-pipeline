# Phase 1–5 落地验收报告

> 日期：2026-12-26
> 路径：WSL `~/work/ai-video-workbench`

## 总体验收

| 项 | 证据 |
|---|---|
| 容器隔离 | 7 个 Compose 服务全部 Up：postgres、redis、jaeger、grafana、api、worker、renderer |
| 渲染闭环 | `POST /render` → Redis 队列 → renderer 容器 Blender 4.5.18 Workbench 出 PNG → ffmpeg 出 H.264 MP4；run `4b2bd8813609` status=ok |
| 降级 | 渲染引擎阶梯 CYCLES→Workbench→静态占位帧；DB→SQLite、Redis→内存 LRU；事件表 `degraded` 标记 |
| Trace | Jaeger 服务列表含 `video-workbench-api/worker/renderer`；`run_id` 与 `trace_id` 对齐 |
| 监控台 | `GET /` 返回实时 HTML 监控页，3 秒刷新 run / 节点 / 副产品状态 |
| RAG | `/rag/docs` + `/rag/query`：词法 + 语义多路召回、RRF 融合、重排、查询缓存命中 |
| 记忆 | `/memory/feedback` 沉淀用户修改意见，`/memory/expire` 过期清理与置信度衰减 |
| 提示词增强 | `/prompt/preview` 注入画布常量、流程铁律、长期反馈、RAG 知识、工具上下文 |
| 数据层 | PostgreSQL WAL + CAS 乐观锁 + 索引 + Alembic `0001_initial` 迁移成功 |
| CI/CD | `bash scripts/ci.sh`：编译 → pytest 8 passed → Alembic upgrade → 数据集回归 2/2 pass_rate=1.0 |

## 关键入口

- 监控台与 API：<http://127.0.0.1:8090/>
- Jaeger：<http://127.0.0.1:16686>
- Grafana：<http://127.0.0.1:3000>
- 启动：`cd ~/work/ai-video-workbench && sudo docker compose up -d`
- 回归：`bash scripts/ci.sh`

## 已知边界

- 本次 RAG 嵌入为确定性哈希向量（零成本 CPU），后续可替换为本地 embedding 模型；检索通道接口已留好。
- `worker` 与 `renderer` 共享同一镜像代码，通过 `--renderer-only` 区分 CPU 配额与职责；Blender 仅安装进 renderer 镜像。
- 原始四个子项目的业务逻辑尚未全部改写为新 API，但已完整迁移并编译通过；新控制面作为统一工业级底座与它们并存，后续逐个子项目接入。
