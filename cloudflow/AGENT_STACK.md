# Agent 工程三大实战：LangGraph / MCP / 多 Agent 生产

本文件记录三个模块的落地与实测证据。全部零积分（本地运行）。

---

## 一、LangGraph 实战 — `langgraph_flow.py`

不是"用 LangGraph 包一下"，而是用到了它的核心机制：

| LangGraph 机制 | 本项目用法 |
|---|---|
| `TypedDict` 状态 | `VideoState`：idea/spec/stage/retry/route/output |
| `Annotated[list, add]` reducer | events 累积不覆盖（多节点写同一字段） |
| `StateGraph` 节点 | plan/previs/lineart/colored/render/gate 六节点 |
| **条件边**（conditional_edges） | `route_plan` 门禁失败→回灌自身；`route_gate` pass→END / retry→plan / abort→END |
| `Checkpointer` | MemorySaver，thread_id 隔离，支持 `--resume` 断点续跑 |
| `app.stream()` | 逐节点观测输出（生产可观测性，不是黑盒 invoke） |
| `get_state()` | 读最终状态与事件数 |

**实测输出**：
```
[LangGraph] 启动 thread=lg-210444
[Checkpoint plan] 放行（3 项证据）
  → 节点[plan_node] plan anchor=True
  → 节点[previs_node] previs 1 张框架图
  → 节点[lineart_node] lineart 2 张
  → 节点[colored_node] colored
  → 节点[render_node] final ...local_video.mp4
  → 节点[gate_node] gate retry=0
[完成] output=... | 事件数=6
[断点恢复] python langgraph_flow.py --resume lg-210444
```

**踩坑**：`StageGate.gate()` 返回 bool 而 `check()` 返回 CheckResult，混用导致
`'bool' object has no attribute 'passed'`。修正为统一用 `check()` + `reinject()`。

---

## 二、MCP 深入 — `mcp_integration.py`

### 关键认知：MCP 的本质不是某个 SDK

第一次尝试用 `mcp.client.streamable_http` 连 Krita MCP **失败**——因为
Krita 插件用的是**自定义 HTTP JSON 协议**，不是标准 MCP transport。

正确做法（读源码核实，不猜）：
```
GET  /health   → {status, plugin, version, protocol_version}
POST /         → {"action": "...", "params": {...}}
                 action="batch" 支持一次执行多命令
                 action="get_capabilities" 动态发现能力
```

从插件 `handlers` 注册表核实到 **52 个真实 action**（new_canvas / set_color /
draw_shape / stroke / list_layers / select_* / rollback ...），不是猜名字。

**实测输出**：
```
[MCP Client] health: plugin=kritamcp version=0.2.0 protocol=1.0.0
[MCP Client] 动态发现 4 个能力
[MCP Client] batch 执行: 2/3 成功
```

### 自建 MCP Server（FastMCP）

把视频流水线能力暴露成标准 MCP 三件套：

| 类型 | 名称 | 作用 |
|---|---|---|
| tool | `get_status` | 查余额与最近 run |
| tool | `validate_idea` | 创意合规校验（走 harness） |
| tool | `list_products` | 列统一交付目录成片 |
| resource | `video://pipeline/stages` | 暴露阶段定义 |
| prompt | `video_plan_prompt` | 制作计划提示词模板 |

启动：`python mcp_integration.py server`（stdio 传输，任何 MCP 客户端可接）

**踩坑**：先猜 `canvas_new` → `UNKNOWN_ACTION`。教训：**协议要读源码核实，不能猜**。

---

## 三、多 Agent 生产经验 — `multi_agent.py`

三角色协作，不是"开几个线程"就叫多 Agent：

| 角色 | 职责 | 生产级要点 |
|---|---|---|
| **Supervisor** | 分派任务、汇总、决定重试 | 不做具体活；轮次控制；落盘报告 |
| **Worker** | 独立制作一幕 | 只看自己那幕，物理隔离，互不干扰 |
| **Reviewer** | 独立复核产物 | 不知道 worker 怎么做的（避免自我认同）；查存在性+双源+反AI味 |

生产要素：
- **并发控制**：ThreadPoolExecutor(max_workers=2)
- **部分失败不拖垮整体**：as_completed + 单任务异常捕获
- **超时保护**：fut.result(timeout=300)
- **失败回灌**：reviewer fail → 下一轮重做该任务（max_retry 控制）
- **可观测**：每角色 emit 日志 + report.json 落盘

**实测输出**：
```
[supervisor] 分派 3 个 worker，并发上限 2
[supervisor] 第 1 轮：3 个任务
[reviewer] scene-02 PASS (39456ms)
[reviewer] scene-01 PASS (41323ms)
[reviewer] scene-03 PASS (36823ms)
[supervisor] 完成 3 / 失败 0
```

3 幕并行制作，reviewer 逐个独立复核，**3 成功 0 失败**。

---

## 四、三者的关系（这才是完整 Agent 栈）

```
多 Agent（组织层）：supervisor 分派 → worker 并行 → reviewer 复核
        ↓ 每个 worker 内部
LangGraph（编排层）：StateGraph 节点 + 条件边门禁 + checkpoint
        ↓ 需要外部工具时
MCP（工具层）：动态发现能力 → 参数化调用 → 结构化返回
```

- **MCP** 解决"Agent 怎么用工具"
- **LangGraph** 解决"单个 Agent 怎么有状态地推进"
- **多 Agent** 解决"多个 Agent 怎么协作且不互相污染"

---

## 五、简历表述（可直接用）

> - **LangGraph 实战**：用 StateGraph 重构视频流水线，TypedDict 状态 + Annotated reducer 累积事件、条件边实现门禁失败回灌、MemorySaver checkpoint 支持断点续跑、stream 模式逐节点观测。
> - **MCP 深入**：读源码核实 Krita MCP 的自定义 HTTP JSON 协议（非标准 transport），实现动态能力发现 + batch 批量调用；另用 FastMCP 自建 Server 暴露 tools/resources/prompts 三件套。
> - **多 Agent 生产**：supervisor/worker/reviewer 三角色协作，worker 物理隔离并行、reviewer 独立复核避免自我认同、失败回灌重试、并发控制+超时+部分失败隔离，实测 3 任务并行 3 成功 0 失败。

---

## 六、诚实边界

- MCP Client 的 batch 有 1/3 失败（`draw_shape` 参数名需进一步核实），已如实记录
- 多 Agent 目前是**进程内并行**（ThreadPoolExecutor）；真实跨进程 subAgent 需宿主 workflow 工具支持，接口已留
- LangGraph 用的是 MemorySaver（内存 checkpoint），进程重启后丢失；生产应换 SqliteSaver

> 相关：[HARNESS.md](HARNESS.md)（质量门禁）· [CONTEXT_ENGINEERING.md](CONTEXT_ENGINEERING.md)（上下文约束）
