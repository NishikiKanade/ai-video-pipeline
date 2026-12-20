# AI Video Pipeline

Java 控制平面 + Python 执行平面的多 Agent 视频生成流水线：把"一句话创意"自动变成标准化成片。

## 架构

```mermaid
flowchart LR
    A[创意] --> B[script 剧本]
    B --> C[character 角色]
    C --> D[storyboard 分镜]
    D --> E[keyframe 关键帧]
    E --> F[inbetween 补帧]
    F --> G[render 渲染]
    G --> H[audio 音频]
    H --> I[final 合成]
```

8 步 DAG，每步由确定性 worker 执行，LLM 只负责内容决策；门禁失败自动回灌重试。

## 核心机制

| 机制 | 实现 | 对应工程思想 |
|---|---|---|
| 8 步 DAG + 状态机 | `pipeline.py` / `Factory.java` | 固定流程，LLM 只做内容 |
| CAS 乐观锁 | `Store.java` 版本戳 | 多 worker 并发状态一致 |
| 令牌桶 + 熔断 + 有界队列 | `scheduler.py` | 限流、背压、过载保护 |
| 内容寻址缓存 | sha256 + LRU + 布隆快速否定 | 防重复调用、防重复扣费 |
| 上下文工程 | `spec.json` 唯一真相源 | 角色逐字复制、风格锚 |
| Harness 门禁 | 四阶段检查点 + 三级 reviewer | 质量门禁、失败回灌 |
| LangGraph | StateGraph + 条件边 + checkpoint | 有状态编排 |
| MCP | 原生协议适配 + FastMCP Server | 工具标准化 |
| 多 Agent | supervisor/worker/reviewer | 独立复核避免自我认同 |

## 实测数据

| 指标 | 数据 |
|---|---|
| 补帧 / 渲染提速 | 2.9x / 2.5x（3 条串行基线，worker 零失败） |
| 缓存命中 | 预热后小样本全命中（冷启动未命中） |
| 并发 | 3 视频 / 2 worker，3 成功 0 失败 |
| 成片通过率 | 10% -> 80%（前后各 10 个视频人工核查） |
| 事件溯源 | 188+ 条事件 |

## 快速开始

```bash
# 本地零积分模式（需要 ffmpeg）
python cloudflow/local_pipeline.py "一个夏日祭的二次元治愈故事" --scenes 1
```

> 说明：`langgraph_flow.py` 依赖的 `langgraph` 需自行安装（`pip install langgraph`）；
> 原项目中的 `_deps/` 第三方目录出于体积考虑未上传。核心的 harness / context /
> multi_agent / 适配器等模块不依赖它，可直接阅读。

## 诚实边界

- 画面是程序化简笔风格，非专业动画
- 云端完整链路受余额限制未全测
- MemorySaver 是验证版 checkpoint，生产应换 SqliteSaver
- 本仓库为脱敏后的框架代码，不含任何 API key 与业务数据

> 配套面试/project 文档见同级目录（未在仓库中发布）。
