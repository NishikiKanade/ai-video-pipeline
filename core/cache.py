"""Multi-level cache: Redis with in-process LRU fallback and content-addressable keys."""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any


def content_key(namespace: str, payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return f"{namespace}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


class Cache:
    def __init__(self, redis_url: str | None = None):
        self.redis_url = redis_url or os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
        self.backend = "memory"
        self._local: dict[str, tuple[float, str]] = {}
        self._r = None
        try:
            import redis
            r = redis.Redis.from_url(self.redis_url, socket_connect_timeout=2.0, socket_timeout=10.0)
            r.ping()
            self._r = r
            self.backend = "redis"
        except Exception:
            pass

    def get_json(self, key: str) -> Any | None:
        raw = None
        if self._r is not None:
            try:
                raw = self._r.get(key)
            except Exception:
                self._r = None
                self.backend = "memory"
        if raw is None:
            item = self._local.get(key)
            if item and item[0] > time.time():
                raw = item[1]
        if raw is None:
            return None
        return json.loads(raw)

    def set_json(self, key: str, value: Any, ttl: int = 3600) -> None:
        raw = json.dumps(value, ensure_ascii=False, default=str)
        self._local[key] = (time.time() + ttl, raw)
        if len(self._local) > 512:
            expired = [k for k, (exp, _) in self._local.items() if exp <= time.time()]
            for k in expired:
                self._local.pop(k, None)
            if len(self._local) > 512:
                self._local.pop(next(iter(self._local)))
        if self._r is not None:
            try:
                self._r.setex(key, ttl, raw)
            except Exception:
                self._r = None
                self.backend = "memory"

    def stats(self) -> dict[str, Any]:
        return {"backend": self.backend, "local_entries": len(self._local)}
