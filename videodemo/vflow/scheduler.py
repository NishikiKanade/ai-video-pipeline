"""调度层：Kahn DAG 分层 / 令牌桶 / 熔断 / 空闲检测 / 工具锁+CAS。"""
import asyncio
import os
import threading
import time
from collections import defaultdict, deque

from .config import API_RATE


# ---------- Kahn 拓扑排序：DAG 分层 + 自动识别可并行层 + 环检测 ----------

def parallel_layers(steps, deps):
    """steps: 节点名列表；deps: {节点: [前置节点...]}。
    返回 [[同层可并行的节点], ...]；有环则抛 ValueError。"""
    indeg = {s: 0 for s in steps}
    adj = defaultdict(list)
    for s, parents in deps.items():
        for p in parents:
            adj[p].append(s)
            indeg[s] += 1
    q = deque([s for s in steps if indeg[s] == 0])
    layers = []
    while q:
        layer = list(q)
        q = deque()
        layers.append(layer)
        for u in layer:
            for v in adj[u]:
                indeg[v] -= 1
                if indeg[v] == 0:
                    q.append(v)
    if sum(len(l) for l in layers) != len(steps):
        raise ValueError("流水线配置有环，拒绝执行")
    return layers


# ---------- 令牌桶：允许突发，平滑限流 ----------

class TokenBucket:
    def __init__(self, rate_per_min, burst=None):
        self.capacity = burst or rate_per_min
        self.rate = rate_per_min / 60.0
        self.tokens = self.capacity
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self, tokens=1, timeout=30):
        deadline = time.monotonic() + timeout
        with self.lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate)
                self.last = now
                if self.tokens >= tokens:
                    self.tokens -= tokens
                    return True
                if time.monotonic() > deadline:
                    return False
                time.sleep(0.01)


# ---------- 熔断器：连续失败 N 次 -> 暂停 cooldown 秒 ----------

class CircuitBreaker:
    def __init__(self, name, threshold=5, cooldown=60):
        self.name = name
        self.threshold = threshold
        self.cooldown = cooldown
        self.failures = 0
        self.open_until = 0
        self.lock = threading.Lock()

    def is_open(self):
        with self.lock:
            if self.open_until and time.monotonic() >= self.open_until:
                self.open_until = 0
                self.failures = 0      # 半开：重置计数探测
            return time.monotonic() < self.open_until

    def record_success(self):
        with self.lock:
            self.failures = 0

    def record_failure(self):
        with self.lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.open_until = time.monotonic() + self.cooldown
                return True            # 刚刚熔断
            return False


# ---------- 空闲检测：只在 CPU 空闲时启动本地重任务 ----------

def is_idle(cpu_threshold=50.0, mem_threshold=85.0):
    try:
        import psutil
        cpu = psutil.cpu_percent(interval=0.2)
        mem = psutil.virtual_memory().percent
        return cpu < cpu_threshold and mem < mem_threshold
    except Exception:
        return True        # psutil 不可用时保守放行


# ---------- 工具锁：防物理争抢；CAS：防逻辑争抢 ----------

class ToolLocks:
    def __init__(self):
        self._locks = defaultdict(asyncio.Lock)
        self._guard = threading.Lock()

    def get(self, tool_name):
        with self._guard:
            return self._locks[tool_name]


TOOL_LOCKS = ToolLocks()

# 全局 API 令牌桶与熔断器（进程内共享）
API_BUCKET = TokenBucket(API_RATE, burst=API_RATE * 2)
TTS_BREAKER = CircuitBreaker("edge-tts", threshold=3, cooldown=30)


def cas_advance(run_id, expected, new):
    """CAS 状态流转：成功返回 True，被其他 worker 抢先则 False。"""
    from . import store
    return store.set_run_cas(run_id, expected, new)
