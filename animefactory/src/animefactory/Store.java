package animefactory;

import java.io.*;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.locks.ReentrantReadWriteLock;

/**
 * 持久化 + CAS + 事件溯源。
 * 八股映射：
 *  - CAS 乐观锁 → compareAndSet（条件更新 + 版本戳）
 *  - 事务 ACID  → 临时文件 + atomic move（原子提交，要么全写要么不写）
 *  - 线程安全  → ConcurrentHashMap + ReadWriteLock（读多写少场景）
 *  - 事件溯源  → append-only 日志文件（不可变事件流）
 */
public final class Store {
    private static final Map<String, Job> JOBS = new ConcurrentHashMap<>();
    private static final ReentrantReadWriteLock LOCK = new ReentrantReadWriteLock();
    private static final Path EVENT_LOG = Config.STATE.resolve("events.log");

    /** 任务状态（不可变式更新：每次修改生成新对象，配合 CAS 版本戳）。 */
    public static final class Job implements Serializable {
        public String id;
        public String idea;
        public String style;
        public String status;        // QUEUED/RUNNING/REVIEWING/DONE/FAILED/ABORTED
        public String currentStep;
        public int retry;
        public long version;         // CAS 版本戳（像 AtomicStampedReference）
        public String output;
        public long createdAt;
        public Job(String id, String idea, String style) {
            this.id = id; this.idea = idea; this.style = style;
            this.status = "QUEUED"; this.currentStep = "";
            this.retry = 0; this.version = 0;
            this.createdAt = System.currentTimeMillis();
        }
    }

    static {
        loadAll();   // 启动时从磁盘恢复（断点续跑的基础）
    }

    /** CAS：只有版本戳匹配才更新（乐观锁，防多 worker 重复推进）。 */
    public static boolean casUpdate(String id, long expectedVersion, String status, String step) {
        LOCK.writeLock().lock();
        try {
            Job j = JOBS.get(id);
            if (j == null || j.version != expectedVersion) return false;
            Job copy = copy(j);
            copy.status = status;
            copy.currentStep = step;
            copy.version++;
            save(copy);
            JOBS.put(id, copy);          // 原子替换（volatile 语义）
            return true;
        } finally {
            LOCK.writeLock().unlock();
        }
    }

    public static void update(String id, String status, String step, int retry, String output) {
        LOCK.writeLock().lock();
        try {
            Job j = JOBS.get(id);
            if (j == null) return;
            Job copy = copy(j);
            copy.status = status;
            if (step != null) copy.currentStep = step;
            if (retry >= 0) copy.retry = retry;
            if (output != null) copy.output = output;
            copy.version++;
            save(copy);
            JOBS.put(id, copy);
        } finally {
            LOCK.writeLock().unlock();
        }
    }

    public static void create(Job job) {
        LOCK.writeLock().lock();
        try {
            save(job);
            JOBS.put(job.id, job);
        } finally {
            LOCK.writeLock().unlock();
        }
    }

    public static Job get(String id) {
        LOCK.readLock().lock();
        try { return JOBS.get(id); } finally { LOCK.readLock().unlock(); }
    }

    public static List<Job> list() {
        LOCK.readLock().lock();
        try {
            List<Job> out = new ArrayList<>(JOBS.values());
            out.sort(Comparator.comparingLong(j -> j.createdAt));
            return out;
        } finally { LOCK.readLock().unlock(); }
    }

    /** 事件溯源：append-only，单条写用文件锁保证多进程/多线程互斥。 */
    public static void emit(String jobId, String step, String type, String payload) {
        String line = String.format("%d|%s|%s|%s|%s%n",
                System.currentTimeMillis(), jobId, step, type,
                payload.replace("\n", " ").replace("|", "/"));
        try (FileChannel ch = FileChannel.open(EVENT_LOG,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND, StandardOpenOption.WRITE)) {
            ch.lock();   // 排他锁 = synchronized 的跨进程版本
            ch.write(StandardCharsets.UTF_8.encode(line));
        } catch (Exception ignored) {}
    }

    public static List<String> events(String jobId) {
        List<String> out = new ArrayList<>();
        try {
            for (String line : Files.readAllLines(EVENT_LOG, StandardCharsets.UTF_8)) {
                if (line.contains("|" + jobId + "|")) out.add(line);
            }
        } catch (Exception ignored) {}
        return out;
    }

    // ---- 私有：原子持久化（临时文件 + move = 事务提交）----
    private static void save(Job job) {
        Path tmp = Config.JOBS.resolve(job.id + ".tmp");
        Path dst = Config.JOBS.resolve(job.id + ".job");
        try (ObjectOutputStream oos = new ObjectOutputStream(Files.newOutputStream(tmp))) {
            oos.writeObject(job);
        } catch (Exception e) { throw new RuntimeException(e); }
        try {
            Files.move(tmp, dst, StandardCopyOption.REPLACE_EXISTING,
                    StandardCopyOption.ATOMIC_MOVE);   // 原子提交
        } catch (Exception e) {
            try { Files.move(tmp, dst, StandardCopyOption.REPLACE_EXISTING); }
            catch (Exception ex) { throw new RuntimeException(ex); }
        }
    }

    private static void loadAll() {
        try (var s = Files.list(Config.JOBS)) {
            s.filter(p -> p.toString().endsWith(".job")).forEach(p -> {
                try (ObjectInputStream ois = new ObjectInputStream(Files.newInputStream(p))) {
                    Job j = (Job) ois.readObject();
                    JOBS.put(j.id, j);
                } catch (Exception ignored) {}
            });
        } catch (Exception ignored) {}
    }

    private static Job copy(Job j) {
        Job c = new Job(j.id, j.idea, j.style);
        c.status = j.status; c.currentStep = j.currentStep;
        c.retry = j.retry; c.version = j.version;
        c.output = j.output; c.createdAt = j.createdAt;
        return c;
    }
}
