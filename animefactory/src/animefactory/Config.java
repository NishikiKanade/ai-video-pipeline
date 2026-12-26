package animefactory;

import java.nio.file.*;

/** 全局配置：所有路径与并发参数集中管理（对应 Spring 的 @Configuration）。 */
public final class Config {
    public static final Path ROOT = Paths.get("D:/TIAOCAO/AI视频工作台/animefactory");
    public static final Path WORK = ROOT.resolve("workspace");
    public static final Path STATE = WORK.resolve("state");
    public static final Path OUT = WORK.resolve("out");
    public static final Path CACHE = WORK.resolve("cache");
    public static final Path JOBS = STATE.resolve("jobs");

    public static final Path FFMPEG = Paths.get("D:/ffmpeg-9.0.2-essentials_build/bin/ffmpeg.exe");
    public static final Path PYTHON = Paths.get("C:/Users/jkuil/AppData/Local/Python/bin/python.exe");
    public static final Path WORKER = ROOT.resolve("worker/python_worker.py");

    // 并发参数（线程池四要素：coreSize/maxSize/queueCapacity/rejectPolicy）
    public static final int CORE_POOL_SIZE = 2;        // 同时制作的视频数
    public static final int MAX_POOL_SIZE = 4;
    public static final int QUEUE_CAPACITY = 20;       // 有界队列 = 背压
    public static final int STEP_WORKERS = 8;          // 每步内部并行度（补帧写盘）
    public static final int API_RATE_PER_MIN = 10;     // 令牌桶
    public static final int MAX_RETRY = 3;             // 失败回灌上限

    static {
        for (Path p : new Path[]{WORK, STATE, OUT, CACHE, JOBS}) {
            try { Files.createDirectories(p); } catch (Exception e) { throw new RuntimeException(e); }
        }
    }

    private Config() {}
}
