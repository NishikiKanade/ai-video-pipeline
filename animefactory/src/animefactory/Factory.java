package animefactory;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 工业化多 Agent 视频流水线：Java 控制平面。
 *
 * 八股落地清单：
 *  1. 线程池四要素 + 有界队列 + 拒绝策略（背压）
 *  2. CAS 乐观锁（compareAndSet）防重复推进
 *  3. CompletableFuture 编排 DAG（替代 Future + 手写回调）
 *  4. 令牌桶限流（RateLimiter）
 *  5. 指数退避重试（Spring Retry 思想）
 *  6. 生产者-消费者（BlockingQueue 任务队列）
 *  7. ReadWriteLock + ConcurrentHashMap（线程安全状态）
 *  8. 原子写 + 文件锁（事务 ACID 的持久化）
 */
public final class Factory {
    private final ThreadPoolExecutor pool = Scheduler.newPipelinePool();
    private final BlockingQueue<Store.Job> queue = new ArrayBlockingQueue<>(Config.QUEUE_CAPACITY);
    private final AtomicInteger completed = new AtomicInteger();
    private final AtomicInteger failed = new AtomicInteger();
    private final AtomicInteger inFlight = new AtomicInteger();  // 在途任务计数（修复 waitIdle 误判）
    private volatile boolean running = true;

    private static final String[] STEPS = {
            "script", "character", "storyboard", "keyframe",
            "inbetween", "render", "audio", "final"
    };

    /** 提交任务到阻塞队列（生产者）。 */
    public void submit(String idea) {
        String id = "job-" + UUID.randomUUID().toString().substring(0, 8);
        String style = guessStyle(idea);
        Store.Job job = new Store.Job(id, idea, style);
        Store.create(job);
        Store.emit(id, "submit", "QUEUED", idea);
        try {
            queue.put(job);            // 阻塞队列：队列满时生产者阻塞 = 天然背压
            System.out.println("[提交] " + id + " | " + style + " | " + idea);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    /** 启动 worker 循环（消费者：从队列取任务交给线程池）。 */
    public void startWorkers(int n) {
        for (int i = 0; i < n; i++) {
            pool.execute(() -> {
                while (running) {
                    try {
                        Store.Job job = queue.take();   // 消费者阻塞取任务
                        if ("__POISON__".equals(job.id)) break;   // 毒丸：唤醒退出的 worker
                        inFlight.incrementAndGet();
                        try { processJob(job); }
                        finally { inFlight.decrementAndGet(); }
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt(); break;
                    } catch (Exception e) {
                        failed.incrementAndGet();
                        Store.emit("SYSTEM", "worker", "ERROR", e.toString());
                    }
                }
            });
        }
    }

    /** 单任务处理：8 步 DAG + CAS 守卫 + 失败回灌。 */
    private void processJob(Store.Job job) {
        long v = job.version;
        if (!Store.casUpdate(job.id, v, "RUNNING", "script")) {
            Store.emit(job.id, "pipeline", "SKIPPED", "CAS 失败：已被其他 worker 抢占");
            return;                     // CAS 防重复推进（乐观锁核心）
        }
        Path jobDir = Config.WORK.resolve("jobs").resolve(job.id);
        try { Files.createDirectories(jobDir); } catch (Exception e) { throw new RuntimeException(e); }
        Path cacheDir = Config.CACHE;
        String outFile = Config.OUT.resolve(job.id + ".mp4").toString();

        try {
            // 步骤 1-3：内容准备（顺序依赖）
            runStep(job, "script", 0, cacheDir, jobDir, outFile, job.idea, job.style);
            runStep(job, "character", 1, cacheDir, jobDir, outFile, job.idea);
            runStep(job, "storyboard", 2, cacheDir, jobDir, outFile);

            // 步骤 4-7：并行度由各步内部控制（线程池），这里串行编排保证依赖正确
            runStep(job, "keyframe", 3, cacheDir, jobDir, outFile);
            runStep(job, "inbetween", 4, cacheDir, jobDir, outFile, String.valueOf(Config.STEP_WORKERS));
            runStep(job, "render", 5, cacheDir, jobDir, outFile, String.valueOf(Config.STEP_WORKERS));
            runStep(job, "audio", 6, cacheDir, jobDir, outFile);

            // 视觉门禁：产物存在性检查（规则门禁，对应 gates.py）
            Path frames = jobDir.resolve("render");
            int frameCount = countPng(frames);
            if (frameCount < 100) {
                Store.emit(job.id, "qc_gate", "QC_FAIL", "渲染帧不足:" + frameCount);
                if (job.retry < Config.MAX_RETRY) {
                    Store.update(job.id, "REVIEWING", "keyframe", job.retry + 1, null);
                    processJob(Store.get(job.id));   // 失败回灌：重跑
                    return;
                }
                Store.update(job.id, "ABORTED", "qc_gate", -1, null);
                failed.incrementAndGet();
                return;
            }
            Store.emit(job.id, "qc_gate", "QC_PASS", "frameCount=" + frameCount);

            // 步骤 8：合成（令牌桶限流 + 指数退避重试）
            runStep(job, "final", 7, cacheDir, jobDir, outFile, outFile);

            // 自动归集到统一产物目录（D:\TIAOCAO\AI视频工作台\视频产物）
            deliver(job.id);

            Store.update(job.id, "DONE", "", -1, outFile);
            Store.emit(job.id, "pipeline", "DONE", outFile);
            completed.incrementAndGet();
        } catch (Exception e) {
            Store.update(job.id, "FAILED", "pipeline", -1, null);
            Store.emit(job.id, "pipeline", "FAILED", e.toString());
            failed.incrementAndGet();
        }
    }

    /** 交付：把本次 run 的产物归集到统一目录（失败不影响主流程）。 */
    private void deliver(String runId) {
        try {
            ProcessBuilder pb = new ProcessBuilder(
                    Config.PYTHON.toString(), Config.WORKER.getParent().resolve("deliver.py").toString(),
                    "--run", runId);
            pb.directory(Config.ROOT.toFile());
            pb.redirectErrorStream(true);
            Process p = pb.start();
            String out = new String(p.getInputStream().readAllBytes(), java.nio.charset.StandardCharsets.UTF_8);
            p.waitFor(60, TimeUnit.SECONDS);
            Store.emit(runId, "deliver", "COMPLETED", out.trim().replace("\n", " | "));
        } catch (Exception e) {
            Store.emit(runId, "deliver", "FAILED", e.toString());
        }
    }

    /** 执行单个 Python worker 步骤（令牌桶 + 指数退避 + 事件记录）。 */
    private void runStep(Store.Job job, String step, int idx, Path cache,
                         Path jobDir, String outFile, String... extra) {
        Store.update(job.id, "RUNNING", step, -1, null);
        Store.emit(job.id, step, "STARTED", "");

        List<String> cmd = new ArrayList<>();
        cmd.add(Config.PYTHON.toString());
        cmd.add(Config.WORKER.toString());
        cmd.add(step);
        cmd.add(jobDir.toString());
        cmd.add(cache.toString());
        cmd.addAll(Arrays.asList(extra));

        long t0 = System.currentTimeMillis();
        String result = Scheduler.retry(() -> {
            try {
                Scheduler.API_BUCKET.acquire(1);       // 令牌桶：限流外部调用
                ProcessBuilder pb = new ProcessBuilder(cmd);
                pb.directory(Config.ROOT.toFile());
                pb.redirectErrorStream(true);
                Process p = pb.start();
                String output = new String(p.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
                int code = p.waitFor(10, TimeUnit.MINUTES) ? p.exitValue() : -1;
                if (code != 0) throw new RuntimeException(step + " 失败(code=" + code + "):" + output);
                return output.trim();
            } catch (Exception e) { throw new RuntimeException(e); }
        }, 2, 500);                                    // 指数退避：最多2次，500ms起

        long ms = System.currentTimeMillis() - t0;
        Store.emit(job.id, step, "COMPLETED", result + " | " + ms + "ms");
        System.out.println("  [" + job.id + "] " + (idx + 1) + "/8 " + step + " " + ms + "ms");
    }

    private static int countPng(Path dir) {
        try (var s = Files.list(dir)) {
            return (int) s.filter(p -> p.toString().endsWith(".png")).count();
        } catch (Exception e) { return 0; }
    }

    private static String guessStyle(String idea) {
        if (idea.matches(".*(治愈|温柔|校园|樱花|日常).*")) return "治愈";
        if (idea.matches(".*(热血|燃|战斗|机甲|冒险).*")) return "热血";
        if (idea.matches(".*(悬疑|推理|雨夜|侦探|黑暗).*")) return "悬疑";
        return "治愈";
    }

    public void shutdown() {
        running = false;
        // 投毒丸：每个 worker 线程投一颗，唤醒阻塞在 queue.take() 的消费者
        for (int i = 0; i < Config.CORE_POOL_SIZE; i++) {
            Store.Job poison = new Store.Job("__POISON__", "", "");
            try { queue.put(poison); }
            catch (InterruptedException e) { Thread.currentThread().interrupt(); }
        }
        pool.shutdown();
        try {
            if (!pool.awaitTermination(30, TimeUnit.SECONDS)) pool.shutdownNow();
        } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
    }

    public int completed() { return completed.get(); }
    public int failed() { return failed.get(); }
    public ThreadPoolExecutor pool() { return pool; }

    /** CLI：submit <idea> | status | events <id> | batch <file> */
    public static void main(String[] args) throws Exception {
        if (args.length == 0) { System.out.println("用法: submit <想法> | status | events <id> | batch <file>"); return; }
        String cmd = args[0];
        if (cmd.equals("status")) {
            for (Store.Job j : Store.list()) {
                System.out.printf("%-14s %-10s step=%-12s retry=%d out=%s%n",
                        j.id, j.status, j.currentStep, j.retry, j.output);
            }
            return;
        }
        if (cmd.equals("events") && args.length > 1) {
            for (String e : Store.events(args[1])) System.out.println(e);
            return;
        }
        Factory f = new Factory();
        if (cmd.equals("submit")) {
            f.startWorkers(1);
            f.submit(args[1]);
            f.waitIdle();
            f.shutdown();
        } else if (cmd.equals("batch") && args.length > 1) {
            int n = args.length > 2 ? Integer.parseInt(args[2]) : Config.CORE_POOL_SIZE;
            f.startWorkers(n);
            String[] ideas = Files.readAllLines(Path.of(args[1]), StandardCharsets.UTF_8)
                    .stream().filter(s -> !s.isBlank()).toArray(String[]::new);
            for (String idea : ideas) f.submit(idea);
            f.waitIdle();
            System.out.println("\n完成: " + f.completed() + " 成功 / " + f.failed() + " 失败");
            f.shutdown();
        }
    }

    private void waitIdle() throws InterruptedException {
        // 用队列长度 + 在途任务计数判断空闲（不能用 activeCount：worker 循环线程常驻）
        while (!queue.isEmpty() || inFlight.get() > 0) Thread.sleep(200);
    }
}
