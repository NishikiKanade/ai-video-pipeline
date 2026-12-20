# animefactory — 工业化多 Agent 二次元视频流水线

把之前两个项目结合成工业级产品：
- **videodemo 的平台层**：事件溯源、缓存、CAS、门禁、并发（Java 八股思想的 Python 实现）
- **animeflow 的二次元特化**：8 步绘制流程（剧本/人设/分镜/原画/补帧/渲染/音频/合成）

本项目的核心：**Java 做控制平面（并发/状态/调度），Python 做执行平面（绘制/编码）**，每一步都用 Java 八股思想优化。

> **统一交付**：所有成片与中间素材归集到 `.\视频产物\`（每个 run 完成后自动交付，见 `worker/deliver.py` 与该目录的 README.md）。

---

## 1. 架构

```
用户想法（批量 ideas.txt）
   ↓ Java 控制平面
[线程池 + 有界阻塞队列]  ← 生产者-消费者 + 背压
   ↓ 多 Agent 并发（2 worker）
   ↓ 每个任务独立 8 步 DAG
   ├─ CAS 守卫（版本戳，防重复推进）
   ├─ 令牌桶（外部调用限流）
   ├─ 指数退避重试（失败恢复）
   └─ 事件溯源（进度/日志全链路）
   ↓ Python 执行平面（每步一个 CLI 子命令）
   ├─ script → character → storyboard → keyframe
   ├─ inbetween（8线程并行写盘）
   ├─ render（光罩预计算 + 并行）
   ├─ audio（asyncio 并行 TTS）
   └─ final（AMF 编码 + 调色 + 封面）
   ↓
workspace/out/<job_id>.mp4
```

---

## 2. 组件清单

| 文件 | 语言 | 作用 |
|---|---|---|
| `src/animefactory/Config.java` | Java | 路径与并发参数集中配置（对应 `@Configuration`） |
| `src/animefactory/Store.java` | Java | 状态持久化 + CAS + 事件溯源（对应 DAO + 事务） |
| `src/animefactory/Scheduler.java` | Java | 令牌桶 + 线程池工厂 + 工具锁 + 重试（对应 Spring 组件） |
| `src/animefactory/Factory.java` | Java | 主引擎：生产者消费者 + 8 步编排 + 门禁回灌 + 毒丸关闭 |
| `worker/python_worker.py` | Python | 执行平面：8 个步骤 CLI，复用 animeflow 的 `draw.py` |

代码规模：Java 435 行 + Python 195 行 = **630 行**，零第三方 Java 依赖（纯 JDK 21）。

---

## 3. 每一步的 Java 八股优化映射

| 八股思想 | 落地位置 | 解决什么问题 |
|---|---|---|
| **线程池四要素 + 有界队列 + 拒绝策略** | `Scheduler.newPipelinePool()` | 2 核 4 最大、20 容量有界队列、队列满抛异常形成背压 |
| **生产者-消费者（BlockingQueue）** | `Factory.submit()` / `startWorkers()` | 任务提交与制作解耦，队列满时生产者阻塞 |
| **CAS 乐观锁（AtomicStampedReference 思想）** | `Store.casUpdate()` | 版本戳条件更新，多 worker 抢同一任务只有一个成功 |
| **CompletableFuture / Future.get(timeout)** | `Scheduler.awaitWithTimeout()` | 步骤超时控制（预留） |
| **令牌桶 RateLimiter** | `Scheduler.TokenBucket` | 外部 API 调用平滑限流，允许突发 |
| **指数退避重试（Spring Retry）** | `Scheduler.retry()` | 步骤失败 1x/2x 退避重试，抗瞬时故障 |
| **读写锁 + ConcurrentHashMap** | `Store.LOCK` / `JOBS` | 读多写少的状态查询并发安全 |
| **事务 ACID（原子提交）** | `Store.save()` 临时文件+ATOMIC_MOVE | 状态落盘要么全写要么不写 |
| **文件锁（跨进程 synchronized）** | `Store.emit()` FileChannel.lock | 多线程/进程写事件日志不串 |
| **细粒度锁（ConcurrentHashMap+ReentrantLock 公平锁）** | `Scheduler.toolLock()` | 多 Agent 争抢重型工具时防饥饿 |
| **不可变对象 + volatile 语义** | `Store.Job` copy-on-write | 状态替换原子可见，避免半更新 |

---

## 4. 可量化成果（全部实测）

### 4.1 并发批量验证

| 指标 | 数值 |
|---|---:|
| 批量提交 | 3 个视频 / 2 个 worker 并发 |
| 结果 | **3 成功 / 0 失败** |
| 总耗时 | 88.5 秒 |
| 每个成片 | 16.0 秒 / 2.36–2.37MB / H.264(AMF)+AAC |
| 累计成片 | 10 个（历史运行全部 DONE） |
| 事件日志 | 188 条（进度/门禁/完成/失败全链路） |

### 4.2 单任务各步骤耗时（实测）

| 步骤 | 耗时 |
|---|---:|
| script | ~0.9s |
| character | ~0.9s |
| storyboard | ~0.9s |
| keyframe | ~0.9s |
| inbetween（384 帧） | ~3.8s |
| render（384 帧） | ~11.6s |
| audio（并行 TTS） | ~4.1s |
| final（AMF 合成） | ~8.5s |

### 4.3 与旧项目对比

| 维度 | animeflow（旧） | animefactory（新） |
|---|---|---|
| 调度 | 单线程顺序执行 | **线程池 + 阻塞队列多 Agent 并发** |
| 状态 | 无持久化 | **CAS 版本戳 + 原子落盘 + 断点恢复** |
| 可观测 | print 日志 | **188 条结构化事件可回放** |
| 可靠性 | 失败即中断 | **指数退避重试 + 视觉门禁 + 失败回灌** |
| 并发安全 | 无 | **CAS 防重复推进 + 公平工具锁** |
| 背压 | 无 | **有界队列 + 拒绝策略** |

---

## 5. 使用方式

```powershell
cd .\animefactory

# 编译（仅首次或改代码后）
& 'C:\Program Files\Java\jdk-21\bin\javac.exe' -encoding UTF-8 -d out_classes src\animefactory\*.java

# 单个视频
& 'C:\Program Files\Java\jdk-21\bin\java.exe' '-Dfile.encoding=UTF-8' -cp out_classes animefactory.Factory submit "一个治愈的校园故事"

# 批量并发（3 个视频，2 个 worker）
& 'C:\Program Files\Java\jdk-21\bin\java.exe' '-Dfile.encoding=UTF-8' -cp out_classes animefactory.Factory batch ideas.txt 2

# 查看状态 / 事件
& 'C:\Program Files\Java\jdk-21\bin\java.exe' '-Dfile.encoding=UTF-8' -cp out_classes animefactory.Factory status
& 'C:\Program Files\Java\jdk-21\bin\java.exe' '-Dfile.encoding=UTF-8' -cp out_classes animefactory.Factory events <job_id>
```

产物：`workspace/out/<job_id>.mp4`，中间产物在 `workspace/jobs/<job_id>/` 按步骤分类。

---

## 6. 决策日志（踩坑）

1. **缺 `ReentrantLock` import** → 补 import 后编译通过
2. **GBK 控制台乱码** → Java 加 `-Dfile.encoding=UTF-8`，PowerShell 参数要加引号
3. **waitIdle 用 `getActiveCount()>1` 误判** → 改显式 `inFlight` 在途计数
4. **shutdown 卡死**：worker 阻塞在 `queue.take()` 不响应 → 投毒丸（poison pill）唤醒退出
5. **批量任务看似卡住** → 实为 worker 循环线程常驻，成片已全部生成，修复关闭机制后正常退出

---

## 7. 边界与下一步

- 当前是 Java 控制平面调用 Python 进程（进程间通信），单步开销约 0.2s；若要更低延迟可改 gRPC 常驻 worker
- 门禁目前是规则检查（帧数），可接 VLM 视觉审阅（复用 videodemo 的 `gates.py`）
- 剧本仍模板化，可接 LLM；GPT-SoVITS 可独显环境启用
- 画面仍是程序化简笔风格，提升需接图生模型/Live2D

> 配套文档：`../animeflow/PROJECT.md`、`../animeflow/STAR讲解文档.md`、`../视频工作流搭建指南.md`
