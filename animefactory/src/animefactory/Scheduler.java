package animefactory;

import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;
import java.util.concurrent.locks.ReentrantLock;

/**
 * 调度层：Java 八股的直接落地。
 *  - 令牌桶 RateLimiter（平滑突发限流）
 *  - 线程池四要素 + 有界队列 + 自定义拒绝策略（背压）
 *  - CompletableFuture 编排 DAG
 *  - 工具锁（细粒度 ReentrantLock，防多 Agent 争抢重型工具）
 */
public final class Scheduler {
    /** 令牌桶：Guava RateLimiter 思想，允许一定突发。 */
    public static final class TokenBucket {
        private final double capacity, ratePerSec;
        private double tokens;
        private long lastRefill;
        public TokenBucket(int perMin) {
            this.capacity = perMin;
            this.ratePerSec = perMin / 60.0;
            this.tokens = perMin;
            this.lastRefill = System.nanoTime();
        }
        public synchronized boolean tryAcquire(int n) {   // synchronized 保护共享状态
            refill();
            if (tokens >= n) { tokens -= n; return true; }
            return false;
        }
        public synchronized void acquire(int n) throws InterruptedException {
            while (!tryAcquire(n)) Thread.sleep(20);      // 阻塞等待 = 背压
        }
        private void refill() {
            long now = System.nanoTime();
            double elapsed = (now - lastRefill) / 1e9;
            tokens = Math.min(capacity, tokens + elapsed * ratePerSec);
            lastRefill = now;
        }
    }

    public static final TokenBucket API_BUCKET = new TokenBucket(Config.API_RATE_PER_MIN);

    /** 线程池：有界队列 + AbortPolicy 变体（记录日志后拒绝，形成背压）。 */
    public static ThreadPoolExecutor newPipelinePool() {
        return new ThreadPoolExecutor(
                Config.CORE_POOL_SIZE, Config.MAX_POOL_SIZE,
                60L, TimeUnit.SECONDS,
                new ArrayBlockingQueue<>(Config.QUEUE_CAPACITY),   // 有界队列 = 背压
                r -> {   // ThreadFactory：命名线程，便于日志定位（八股：线程命名规范）
                    Thread t = new Thread(r, "anime-pool-" + ThreadLocalRandom.current().nextInt(1000));
                    t.setDaemon(false);
                    return t;
                },
                (r, executor) -> {   // 拒绝策略：不丢弃，记日志 + 抛异常让调用方感知
                    Store.emit("SYSTEM", "pool", "REJECTED", "任务队列已满:" + executor.getQueue().size());
                    throw new RejectedExecutionException("任务队列已满，背压拒绝");
                });
    }

    /** 工具锁：ConcurrentHashMap + ReentrantLock，按工具名细粒度加锁。 */
    private static final Map<String, ReentrantLock> LOCKS = new ConcurrentHashMap<>();
    public static ReentrantLock toolLock(String name) {
        return LOCKS.computeIfAbsent(name, k -> new ReentrantLock(true));  // 公平锁，防饥饿
    }

    /** 带超时的 CompletableFuture 包装（对应 Future.get(timeout)）。 */
    public static <T> T awaitWithTimeout(CompletableFuture<T> f, long sec) throws Exception {
        return f.get(sec, TimeUnit.SECONDS);
    }

    /** 指数退避重试（对应 Spring Retry / Guava Retryer）。 */
    public static <T> T retry(Supplier<T> action, int maxAttempts, long baseMs) {
        RuntimeException last = null;
        for (int i = 0; i < maxAttempts; i++) {
            try { return action.get(); }
            catch (RuntimeException e) {
                last = e;
                try { Thread.sleep(baseMs * (1L << i)); }   // 1x,2x,4x 指数退避
                catch (InterruptedException ie) { Thread.currentThread().interrupt(); break; }
            }
        }
        throw last;
    }

    private Scheduler() {}

    @FunctionalInterface
    public interface Supplier<T> { T get(); }
}
