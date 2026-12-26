"""Authentication, scope authorization and sliding-window rate limiting.

Production mode fails closed: a missing, empty or mismatched ``WORKBENCH_API_KEY``
is always rejected. Local single-user mode allows unauthenticated access so the
existing development workflow keeps working.
"""
from __future__ import annotations

import hmac
import json
import os
import threading
import time
from collections import deque
from typing import Any

from ..prod_config import CFG

WINDOW_SEC = 60.0
_SCOPE_RANK = {"read": 1, "submit": 2, "admin": 3}


class AuthGuard:
    """API key verification + three-level scope check + rate limiting.

    Redis sorted-set sliding window is preferred when reachable; an in-process
    monotonic sliding window is used as a graceful degradation fallback.
    """

    def __init__(self, cfg=CFG, *, redis_client: Any = None, use_redis: bool = True):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._windows: dict[str, deque[float]] = {}
        self.backend = "memory"
        self._r = None
        self._key_scopes: dict[str, str] = {}
        raw_scopes = getattr(cfg, "key_scopes", None)
        if raw_scopes is None:
            raw_scopes = os.getenv("WORKBENCH_KEY_SCOPES", "")
        if isinstance(raw_scopes, dict):
            self._key_scopes = {str(k): str(v) for k, v in raw_scopes.items()}
        elif raw_scopes:
            try:
                parsed = json.loads(raw_scopes)
                if isinstance(parsed, dict):
                    self._key_scopes = {str(k): str(v) for k, v in parsed.items()}
            except (ValueError, TypeError):
                pass

        if use_redis:
            if redis_client is not None:
                self._r = redis_client
                self.backend = "redis"
            else:
                try:
                    import redis as _redis
                    from ..cache import Cache

                    cache = Cache()
                    if cache._r is not None:
                        self._r = cache._r
                        self.backend = "redis"
                except Exception:  # noqa: BLE001 - degrade to memory
                    self._r = None

    @property
    def enforced(self) -> bool:
        """True when authentication must be enforced (production or explicit auth switch)."""
        return bool(getattr(self.cfg, "production", False) or getattr(self.cfg, "auth_enabled", False))

    def verify(self, api_key: str | None) -> bool:
        """Constant-time API key check; production rejects any missing/empty key."""
        if not self.enforced:
            return True
        expected = getattr(self.cfg, "api_key", "") or ""
        if not expected or not isinstance(api_key, str) or not api_key:
            return False
        return hmac.compare_digest(expected.encode("utf-8"), api_key.encode("utf-8"))

    def check_scope(self, api_key: str | None, scope: str) -> bool:
        """Check read < submit < admin scope hierarchy for the given key."""
        if scope not in _SCOPE_RANK:
            return False
        if not self.enforced:
            return True
        expected = getattr(self.cfg, "api_key", "") or ""
        if not expected or not isinstance(api_key, str) or not api_key:
            return False

        # Constant-time comparison against the primary key; never short-circuit on
        # prefix differences through ordinary equality.
        is_primary = hmac.compare_digest(expected.encode("utf-8"), api_key.encode("utf-8"))
        granted = "admin" if is_primary else self._key_scopes.get(api_key)
        if not is_primary and granted is not None:
            # Compare configured secondary keys in constant time as well (fixed work
            # over the small configured map, no early exit on the match).
            matched = 0
            candidate = api_key.encode("utf-8")
            for key in self._key_scopes:
                matched |= hmac.compare_digest(key.encode("utf-8"), candidate)
            if not matched:
                return False
        if granted not in _SCOPE_RANK:
            return False
        return _SCOPE_RANK[granted] >= _SCOPE_RANK[scope]

    def rate_limit(self, subject: str, limit: int) -> tuple[bool, int]:
        """Return ``(allowed, remaining)`` for a 60s sliding window."""
        limit = int(limit)
        if limit <= 0:
            return False, 0
        if not subject:
            subject = "anonymous"
        if self._r is not None:
            try:
                return self._rate_limit_redis(subject, limit)
            except Exception:  # noqa: BLE001 - Redis outage degrades to local window
                self._r = None
                self.backend = "memory"
        return self._rate_limit_memory(subject, limit)

    def _rate_limit_redis(self, subject: str, limit: int) -> tuple[bool, int]:
        key = f"security:ratelimit:{subject}"
        now = time.time()
        cutoff = now - WINDOW_SEC
        pipe = self._r.pipeline()
        pipe.zremrangebyscore(key, "-inf", cutoff)
        pipe.zadd(key, {f"{now:.6f}:{os.urandom(4).hex()}": now})
        pipe.zcard(key)
        pipe.expire(key, int(WINDOW_SEC) + 5)
        results = pipe.execute()
        count = int(results[2])
        allowed = count <= limit
        remaining = max(0, limit - count)
        return allowed, remaining

    def _rate_limit_memory(self, subject: str, limit: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - WINDOW_SEC
        with self._lock:
            window = self._windows.setdefault(subject, deque())
            while window and window[0] <= cutoff:
                window.popleft()
            if len(window) >= limit:
                return False, 0
            window.append(now)
            # Keep memory bounded even for high-cardinality subjects.
            if len(self._windows) > 4096:
                stale = [k for k, v in self._windows.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    self._windows.pop(k, None)
            return True, limit - len(window)
