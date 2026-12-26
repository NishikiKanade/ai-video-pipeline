"""Versioned content-addressable cache with namespace invalidation and eval bypass.

Key contract: sha256(namespace + payload + version + corpus_version + prompt_version)
prefixed with the namespace for readable invalidation. ``version`` comes from
CFG.cache_version; corpus/prompt versions pin external knowledge and prompt drift.
Evaluation runs use ``bypass=True`` so metrics are never served from stale cache.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any

from ..cache import Cache
from ..prod_config import CFG


class _MemoryBackend:
    """Injected/in-memory backend with the get_json/set_json interface of Cache."""

    def __init__(self):
        self._data: dict[str, tuple[float, str]] = {}
        self.backend = "memory"
        self._lock = threading.Lock()

    def get_json(self, key: str) -> Any | None:
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            exp, raw = item
            if exp <= time.time():
                self._data.pop(key, None)
                return None
            return json.loads(raw)

    def set_json(self, key: str, value: Any, ttl: int = 3600) -> None:
        raw = json.dumps(value, ensure_ascii=False, default=str)
        with self._lock:
            self._data[key] = (time.time() + max(0, int(ttl)), raw)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            expired = [k for k, (exp, _) in self._data.items() if exp <= time.time()]
            for k in expired:
                self._data.pop(k, None)
            return {"backend": "memory", "local_entries": len(self._data)}


class VersionedCache:
    def __init__(self, version: str = CFG.cache_version, backend=None):
        self.version = str(version)
        self.backend = backend if backend is not None else Cache()
        self._lock = threading.Lock()
        self._keys: dict[str, str] = {}  # key -> namespace (tracked for invalidation)
        self._hits = 0
        self._misses = 0
        self._bypasses = 0

    def key(self, namespace: str, payload, corpus_version: str = "", prompt_version: str = "") -> str:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        material = f"{namespace}|{body}|{self.version}|{corpus_version}|{prompt_version}"
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
        return f"{namespace}:{self.version}:{digest}"

    def get(self, key: str, bypass: bool = False) -> Any:
        if bypass:
            with self._lock:
                self._bypasses += 1
            return None
        value = self.backend.get_json(key)
        with self._lock:
            if value is None:
                self._misses += 1
            else:
                self._hits += 1
        return value

    def set(self, key: str, value: Any, ttl: int = CFG.cache_ttl_sec) -> None:
        self.backend.set_json(key, value, ttl=ttl)
        ns = key.split(":", 1)[0] if ":" in key else ""
        with self._lock:
            self._keys[key] = ns

    def invalidate(self, namespace: str | None = None) -> int:
        """Purge all tracked keys (or one namespace). Returns number of entries removed."""
        removed = 0
        with self._lock:
            targets = [k for k, ns in self._keys.items() if namespace is None or ns == namespace]
        for k in targets:
            # Clear both the injected backend and, when available, its local LRU / Redis.
            try:
                self.backend._local.pop(k, None)
            except (AttributeError, KeyError, TypeError):
                pass
            try:
                r = getattr(self.backend, "_r", None)
                if r is not None:
                    r.delete(k)
            except Exception:
                r = None
            try:
                if hasattr(self.backend, "_data"):
                    with self.backend._lock:
                        self.backend._data.pop(k, None)
            except Exception:
                pass
            with self._lock:
                self._keys.pop(k, None)
            removed += 1
        return removed

    def stats(self) -> dict:
        with self._lock:
            total = self._hits + self._misses
            size = len(self._keys)
            return {
                "hits": self._hits,
                "misses": self._misses,
                "bypasses": self._bypasses,
                "hit_rate": round(self._hits / total, 4) if total else 0.0,
                "size": size,
                "version": self.version,
            }
