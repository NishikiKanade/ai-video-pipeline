# Video Agent Monitor — 可观测性 Web 端

给视频 Agent 流水线加的监控端：读取流水线**真实运行数据**（事件溯源 / 运行状态 / 审查记录 / 多 Agent 报告），通过 REST API 提供给前端展示"Agent 全生命周期 + 性能状态"。

## 为什么需要它

Agent 执行链路长、不确定性高，光看日志很难定位问题。本项目把已有的不可变事件流（events 表带 `parent_event_id`）聚合成可观测视图：

- **全生命周期**：单次运行的事件时间线，可还原链路
- **性能状态**：任务成功率、事件类型分布、平均重试
- **多 Agent 看板**：worker 状态、reviewer 结论、失败回灌
- **质量门禁**：Harness 四阶段审查记录
- **健康检测**：数据源可用性

## 架构

```
Vue 前端 (index.html, CDN 引入，无需构建)
    │ REST
FastAPI (backend/app.py)
    │ 读
SQLite(pipeline.db) + JSONL(harness) + report.json(multi_agent)
```

## API

| 端点 | 说明 |
|---|---|
| `GET /api/health` | 服务 + 数据源健康状态 |
| `GET /api/runs` | 运行列表（状态/重试/输出） |
| `GET /api/events/{run_id}` | 单次运行事件时间线（payload 解析、parent 还原链路） |
| `GET /api/metrics` | 性能聚合：成功率、事件分布、缓存命中、平均重试 |
| `GET /api/agents` | 多 Agent 任务报告 |
| `GET /api/reviews` | Harness 门禁记录 |
| `GET /api/artifacts` | 产物清单（版本/状态） |

## 启动

```bash
# 后端（pip install fastapi uvicorn）
cd backend
uvicorn app:app --reload --port 8100

# 前端：直接用浏览器打开 frontend/index.html
# 或 python -m http.server 8080 --directory frontend
```

数据源默认指向本机工作台，可通过环境变量 `VIDEO_DATA_ROOT` 覆盖：

```bash
VIDEO_DATA_ROOT=/path/to/AI视频工作台 uvicorn app:app --port 8100
```

## 真实数据示例（本机验证）

```
health: database=ok, harness_logs=1, agent_report=true
metrics: runs=15, done=11, 成功率=73.33%, events=358, artifacts=122
         事件分布: cache_hit=62, cache_miss=9, completed=66, failed=4, qc_failed=1...
agents: 3 成功 0 失败（scene-01/02/03，耗时 36.8-41.3s）
```

## 诚实边界

- 这是监控骨架：后端读真实数据，前端是轻量演示页（Vue CDN，非生产级 SPA）
- 只读监控，不改动流水线数据
- 指标是基础聚合，未做时序数据库/Prometheus 等生产级方案
