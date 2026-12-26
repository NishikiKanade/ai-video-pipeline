# AI 视频工作台 · 生产级架构与运维手册

> 目标：从单机演示升级为**标准生产级**服务（SLO 驱动、安全纵深、可观测、可回滚）。
> 配置单一来源：`core/prod_config.py`（`WORKBENCH_ENV=production` 启用强制策略）。
> 性能与质量的实测数字见 [RESUME-METRICS.md](RESUME-METRICS.md)。

## 1. 分层与开关

| 层 | 模块 | 生产默认 | 本地默认 |
|---|---|---|---|
| 鉴权/限流 | `core/security/auth.py` | API Key + scope + 60 req/min | 放行 |
| 注入/投毒防护 | `core/security/injection.py` | 输入检测 + RAG 数据隔离 + 语料可信度 | 开启（日志） |
| 预算管理 | `core/security/budget.py` | per-run 60k tokens / 日 5 USD | 开启计量，不阻断 |
| Loop 防死循环 | `core/security/loops.py` | 12 步 / 3 次重复 / n-gram 0.55 | 开启 |
| 工具注册表 | `core/tool_registry.py` | schema+超时+审计+幂等标记 | 开启 |
| 可观测 | `core/ops/observability.py` | JSON 日志 + P50/P95 + 告警判定 | 开启 |
| 备份 | `core/ops/backup.py` | pg_dump 定时 + 校验 | 手动 |
| 版本化缓存 | `core/ops/cache_versioned.py` | version+corpus+prompt 三维度键 | 开启 |
| 状态机/看门狗 | `core/ops/state_machine.py`, `watchdog.py` | 合法转移 + 帧停更 15min kill | 开启 |
| 人审闸 | `core/ops/hitl.py` | 渲染前剧本批准 | 可选 |
| 内容级检测 | `core/artifact_qc.py` | 抽帧+音视频流+黑帧/静音 | 开启 |
| 记忆压缩/skill 挖掘 | `core/ops/memory_compress.py`, `skill_miner.py` | 候选需人审 | 开启 |

## 2. 安全设计

- **鉴权**：`X-API-Key` / `Bearer`，`hmac.compare_digest` constant-time；read/submit/admin 三级 scope；Redis 滑动窗口限流降级内存
- **上下文防注入**：用户创意与系统指令结构化隔离；RAG 检索结果以「不可信数据」包裹；注入黄金集 ≥95% 拦截、误杀 <2%
- **向量库防投毒**：ingest 收敛到可信管道 + 对抗文本检测 + 来源可信度阈值 + 语料版本化可回滚
- **Token 预算**：逐 run 计量并分账（按 model），超限**降级模板**而非中断，对用户透明

## 3. 可靠性与可观测

- **全流程幂等**：API 层 `Idempotency-Key`；内容级 sha256 缓存；评测强制 bypass cache
- **故障降级矩阵**：PG→SQLite、Redis→LRU、Cycles→Workbench→占位图、Krita→PIL、云端→模板
- **状态机**：合法节点转移表 + 僵尸检测（running 超时无新事件）
- **看门狗**：帧文件 mtime 停更 >15min → kill + 一次重试；资源闸门（文件锁跨进程互斥）防 CPU 饿死
- **可观测**：run_id 贯通日志/trace/指标；OTel→Jaeger；actionable 告警（P95/错误率/磁盘/内存）

## 4. SLO 与错误预算（停止优化的机制）

| 指标 | 目标 | 错误预算/周期 |
|---|---|---|
| delivery_success_rate | 0.95 | 5 |
| api_p95_ms | 300 | 5 |
| rag_faithfulness | 0.85 | 3 |
| rag_recall_at_10 | 0.90 | 3 |
| injection_block_rate | 0.95 | 2 |
| idempotency_consistency | 1.00 | 0 |
| cache_version_consistency | 1.00 | 0 |

**判定规则**：预算未烧完 → 只修 P0；预算烧完 → 才把对应优化提上日程。新优化的唯一合法来源是监控与事故，不追想象中的需求。

## 5. 生产运维 Runbook

```bash
# 启动（生产环境变量）
export WORKBENCH_ENV=production WORKBENCH_API_KEY=...
sudo docker compose up -d --build

# 健康检查与状态
curl -H "X-API-Key: $WORKBENCH_API_KEY" http://127.0.0.1:8090/prod/status

# 备份与校验
.venv/bin/python -c "from core.ops.backup import backup_postgres, verify_backup; ..."

# 全量回归
bash scripts/ci.sh
.venv/bin/python -m pytest -q tests/
.venv/bin/python scripts/golden_regression.py
```

## 6. 明确不做（避免过度工程）

- 完全自主 ReAct：不可预测成本与错误级联，生产事故多来自「太自由」；保留结构化管道 + 局部受控 agent
- 多机分布式 / K8s：单机 12 核是明确天花板，编排复杂度远超收益
- 全栈 ELK/Prometheus：7.4 GiB 内存下维护成本大于收益，保留轻量指标+Jaeger
