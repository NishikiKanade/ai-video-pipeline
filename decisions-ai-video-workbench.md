# 决策记录：AI 视频工作台工业级升级

> 日期：2026-12-26
> 状态：Phase 0 已定方案并落地基线

## 已确认约束

| 项 | 值 |
|---|---|
| 目标项目 | `.` 全部四个子项目：videodemo / animeflow / animefactory / cloudflow |
| 使用地区 | 中国大陆（Docker Hub 需配置可用镜像） |
| 运行环境 | WSL 2 Ubuntu 24.04，12 vCPU / 7.4 GiB RAM，无 N 卡，纯 CPU |
| 预算 | 0 额外成本，本地开源栈 |
| 用户 | 本机单人，本地浏览器访问，无登录 |
| 阶段 | 先 Phase 0：可运行基线 + 架构文档与决策记录 |

## 实机核验事实

- Blender 4.5.18 LTS 在 WSL 无头运行成功；320×180 实测：Workbench 0.85s，Cycles CPU 4 samples 1.15s，EEVEE Next 软件渲染 72s。因此默认渲染引擎选 **Workbench → Cycles CPU**，EEVEE 仅作为可选高画质档。
- Docker Engine 29.10.2 + Compose v5.8.1 已安装；`docker.io` 直连超时，配置 `https://docker.1ms.run` 与 `https://docker.m.daocloud.io` 镜像后镜像可拉取。
- 已拉取镜像：`postgres:16-alpine`、`redis:7-alpine`、`jaegertracing/all-in-one:1.76.0`、`grafana/grafana:11.5.0`、`python:3.12-slim`。
- 四个项目源码已复制到 `~/work/ai-video-workbench`；Python 编译通过，Java 21 编译通过。

## 方案（按 boring technology 排序）

### 方案 A：PostgreSQL + Redis + OpenTelemetry/Jaeger + FastAPI 监控 + Blender 容器（推荐）

- 技术栈：
  - 编排与数据：Docker Compose、PostgreSQL 16（WAL + 事务 + 版本迁移 Alembic）、Redis 7（缓存/幂等锁）
  - 渲染：Blender 4.5 LTS 无头 Python 脚本（Workbench/Cycles CPU），ffmpeg 封装
  - 追踪：OpenTelemetry Python SDK + OTLP → Jaeger 1.76；轻量监控 FastAPI + 静态 HTML/SSE
  - 测试：pytest + 固定评测集；CI：本地 GitHub Actions 或 GitLab CI（将来可用）
- 为什么适合：全部是成熟、单人可维护的组件；PostgreSQL 一份数据库即可覆盖任务状态、trace 摘要、记忆、RAG 元数据和版本控制，减少中间件数量。
- 开发难度 / 维护成本：中低；一条 `docker compose up` 启动，只有 4–5 个容器。
- 目标地区能否顺利使用：能，镜像走国内可用 mirror；无境外依赖。
- 你得自己管的东西：`.env` 中的密钥、Docker 镜像源、PostgreSQL 备份、Blender 渲染 CPU 配额。
- 主要风险：CPU 渲染慢；EEVEE 在无 GPU 下不可用；Docker 镜像源可能变动。

### 方案 B：PostgreSQL + pgvector + Qdrant 双向量库 + 完整 ELK/Prometheus 栈

- 技术栈：在方案 A 上增加 Qdrant、Prometheus、Loki、Tempo、Grafana 全栈。
- 为什么适合：数据量或并发增长后需要独立向量检索与完整日志指标体系。
- 开发难度 / 维护成本：高；单人维护 8+ 容器，资源占用大，远超当前 7.4 GiB 内存。
- 目标地区能否顺利使用：能，但镜像拉取与升级工作量更大。
- 你得自己管的东西：方案 A 全部 + 向量库索引参数 + 日志保留策略 + 告警规则。
- 主要风险：过度工程，Phase 0 阶段收益低。

### 方案 C：不容器化，直接在 WSL 裸机跑脚本

- 技术栈：系统 Python/Java + apt 安装 PostgreSQL/Redis。
- 为什么适合：最快迁移，但组件隔离、依赖版本与一键回滚能力弱。
- 开发难度 / 维护成本：前期低、后期高。
- 目标地区能否顺利使用：能。
- 你得自己管的东西：所有系统服务、端口冲突、Python 依赖污染。
- 主要风险：无法满足用户要求的「每个组件 Docker 隔离」。

## 推荐：方案 A

起决定作用的理由：**纯 CPU、0 预算、单人维护下，PostgreSQL + Redis + Jaeger + Compose 用最少中间件覆盖了状态持久化、缓存、追踪、隔离与回滚，先把闭环跑通，再按阶段扩展 RAG 与监控能力。**

## 分阶段路线图

| 阶段 | 目标 | 验收标准 |
|---|---|---|
| Phase 0（本轮） | WSL 迁移、Docker 最小闭环、Blender 渲染 MVP、OTel trace 骨架、决策文档 | 四个项目编译/运行；Compose 起 PG/Redis/Jaeger/Grafana；Blender 产出 PNG→MP4；pytest 通过 |
| Phase 1 | 组件容器化与全流程降级 | api/worker/render 各自镜像；渲染失败降级 Workbench→Cycles→静态帧；trace 覆盖每节点 |
| Phase 2 | 轻量 Web 监控台 | 实时展示 trace 状态、副产品状态、节点状态；按 run_id 归因 |
| Phase 3 | 轻量 RAG + 检索增强 | PG pgvector 或本地嵌入；多路召回 + 重排；RAG 缓存；上下文缓存；记忆过期 |
| Phase 4 | 评测集与 CI/CD | 固定数据集自动回归；提示词/工具版本对比；自动回滚策略 |
| Phase 5 | 长期记忆与反馈沉淀 | 用户修改意见结构化入库、TTL/衰减、可回放 |

## 仍会改变推荐的待定问题

无。后续若引入 GPU 或多人协作，再重新评估方案 B。
