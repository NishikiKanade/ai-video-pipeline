# AI Video Workbench — 生产级多 Agent 视频流水线

Java 控制平面 + Python 执行平面 + Docker Compose，把"一句话创意"自动变成标准化成片。
统一 FastAPI 控制台驱动四条流水线，覆盖 DAG 编排、RAG、可观测、安全、评测与故障降级。

## 架构

```
浏览器 → FastAPI 统一控制台 (:8090)
          ├─ 4 条流水线后端（animeflow / cloudflow-local / videodemo-vflow / cloud-updream）
          ├─ PostgreSQL 16 + pgvector / Redis / Jaeger / Grafana (Docker Compose)
          └─ 阶段事件 → run_events → 实时网页状态 + 成片预览
```

## 核心能力

| 模块 | 实现 |
|---|---|
| 编排 | 8 步 DAG + CAS 乐观锁 + 令牌桶 + 事件溯源；LangGraph StateGraph + 条件边；多 Agent supervisor/worker/reviewer |
| 上下文工程 | `spec.json` 唯一真相源 + 风格锚 + 角色稳定标记 + Harness 四阶段检查点 + 三级 reviewer |
| RAG | 滑窗切分 + QC → pgvector IVFFlat → BM25 + 向量双路 RRF → 黄金集评测 |
| 可观测 | OTel → Jaeger，run_id 贯通日志/trace/指标，P50/P95 + 告警 + 帧看门狗 |
| 安全 | API Key scope、滑动窗口限流、注入/投毒防护、Token 预算、Loop 死循环检测、工具注册表 |
| 可靠性 | 幂等键 + 内容寻址缓存 + 三级故障降级矩阵 + 内容级质检（黑帧/静音/流） |

## 实测数据（12 核 Ubuntu）

| 指标 | 数据 |
|---|---|
| RAG recall@5 / recall@10 | **1.000 / 1.000**（34 黄金查询 / 21 语料 / 131 chunks） |
| RAG faithfulness（检索归因覆盖率） | **0.971**（37 组负对照校准，误报率 0%） |
| 并发压测（1/5/10/20） | 108 请求 **0 错误**；并发10 P95=233.94ms（SLO 300ms 达标）；并发20 P95=539ms（如实标注超标） |
| 故障注入（Redis/PG/渲染） | 三级全部按预期降级（1079 / 2554 / 2990 ms） |
| 幂等（10 同 key 并发） | distinct run_id=1，一致性 1.000（修复 SELECT-then-INSERT 竞态） |
| 质量门禁 | 黄金集 4/4；pytest **73 passed / 0 failed** |
| 成片通过率 | 10% → 80%（前后各 10 个视频人工核查） |

## 快速开始

```bash
sudo docker compose up -d --build
# 控制台 http://127.0.0.1:8090/
curl -X POST http://127.0.0.1:8090/render -H 'Content-Type: application/json' \
  -d '{"idea":"夏日祭灯笼街","engine":"BLENDER_WORKBENCH"}'
```

## 诚实边界

- 生产配置 RAG 重排为 identity：实测 flashrank 使 recall@5 从 1.000 降至 0.824、延迟 ×2.5，故主动舍弃
- 并发 20 时 P95=539ms 超出 300ms SLO（渲染 CPU 争抢 + 后端锁串行），单机单用户场景未引入任务队列
- 语义级内容质检（人物/字幕/水印）未实现，当前为阈值型黑帧/纯色/静音/流检测
- 本仓库不含 API key、运行日志、生成产物与第三方依赖；完整实测报告见 `docs/RESUME-METRICS.md` 与 `docs/RAG-REPORT.md`
