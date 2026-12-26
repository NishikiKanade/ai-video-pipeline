"""三级缓存：内存 LRU + 布隆过滤器快速否定 + 磁盘内容寻址。

- key = sha256(tool + 排序后的 params)，params 必须 sort_keys，语义相同才命中
- 布隆过滤器只用于「快速否定」：判不存在则直接 miss；判存在仍要实查
- 命中/未命中都发事件，命中率可观测
"""
import hashlib
import json
from collections import OrderedDict
from pathlib import Path

from .config import CACHE_DIR
from . import store


class BloomFilter:
    """简易布隆过滤器：m 位数组，k 个哈希（双哈希派生）。"""
    def __init__(self, max_elements=100_000, error_rate=0.01):
        import math
        self.m = int(-max_elements * math.log(error_rate) / (math.log(2) ** 2))
        self.k = max(1, int(self.m / max_elements * math.log(2)))
        self.bits = bytearray((self.m + 7) // 8)

    def _hashes(self, key):
        h1 = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big")
        h2 = int.from_bytes(hashlib.md5(key.encode()).digest()[:8], "big")
        for i in range(self.k):
            yield (h1 + i * h2) % self.m

    def add(self, key):
        for h in self._hashes(key):
            self.bits[h // 8] |= 1 << (h % 8)

    def __contains__(self, key):
        return all(self.bits[h // 8] & (1 << (h % 8)) for h in self._hashes(key))


class ToolCache:
    def __init__(self, run_id=None, maxsize=512):
        self.run_id = run_id
        self.maxsize = maxsize
        self.mem = OrderedDict()
        self.bloom = BloomFilter()

    @staticmethod
    def make_key(tool, params):
        blob = f"{tool}:{json.dumps(params, sort_keys=True, ensure_ascii=False)}"
        return hashlib.sha256(blob.encode()).hexdigest()[:32]

    def _file(self, key, suffix):
        return CACHE_DIR / f"{key}{suffix}"

    def get(self, tool, params, suffix="", run_id=None):
        key = self.make_key(tool, params)
        rid = run_id or self.run_id
        # 内存命中
        if key in self.mem:
            self.mem.move_to_end(key)
            store.emit(rid, "cache", "cache_hit", {"tool": tool, "key": key, "layer": "mem"})
            return self.mem[key]
        # 磁盘为权威：bloom 只做快速否定提示，不阻断磁盘查询
        # （新 run 的 bloom 实例为空，若在此直接 return 会误判 miss）
        bloom_negative = key not in self.bloom
        f = self._file(key, suffix)
        if f.exists():
            data = f.read_bytes()
            self.mem[key] = data
            self.mem.move_to_end(key)
            self._evict()
            store.emit(rid, "cache", "cache_hit", {"tool": tool, "key": key, "layer": "disk"})
            return data
        store.emit(rid, "cache", "cache_miss",
                   {"tool": tool, "key": key,
                    "why": "bloom+disk" if bloom_negative else "disk"})
        return None

    def put(self, tool, params, data, suffix="", run_id=None):
        key = self.make_key(tool, params)
        self.bloom.add(key)
        self.mem[key] = data
        self.mem.move_to_end(key)
        self._evict()
        self._file(key, suffix).write_bytes(data)
        return key

    def _evict(self):
        while len(self.mem) > self.maxsize:
            self.mem.popitem(last=False)
