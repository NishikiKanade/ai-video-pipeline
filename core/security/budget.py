"""Token accounting and cost budget enforcement with graceful degradation.

Over-budget calls are never raised as exceptions: the consumption is recorded,
the caller is told to degrade (smaller context / cheaper model / cached result),
and the run is flagged so subsequent calls on the same run also degrade.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import Any

from ..prod_config import CFG

STATE_KEY = "security:token_budget"


class _StorageAdapter:
    """Uniform JSON-document access over dict / Cache / Redis / None."""

    def __init__(self, storage: Any = None):
        self.backend = "memory"
        self._dict: dict[str, Any] | None = None
        self._cache: Any = None
        self._redis: Any = None
        if storage is None:
            try:
                import redis as _redis
                from ..cache import Cache

                cache = Cache()
                if cache._r is not None:
                    self._cache = cache
                    self.backend = "redis"
                    return
            except Exception:  # noqa: BLE001
                pass
            self._dict = {}
            self.backend = "memory"
        elif isinstance(storage, dict):
            self._dict = storage
            self.backend = "dict"
        elif hasattr(storage, "get_json") and hasattr(storage, "set_json"):
            self._cache = storage
            self.backend = "cache"
        elif hasattr(storage, "get") and hasattr(storage, "set"):
            self._redis = storage
            self.backend = "redis"
        else:
            self._dict = {}
            self.backend = "memory"

    def load(self, key: str) -> dict[str, Any]:
        try:
            if self._dict is not None:
                raw = self._dict.get(key)
            elif self._cache is not None:
                raw = self._cache.get_json(key)
            elif self._redis is not None:
                raw = self._redis.get(key)
            else:
                raw = None
            if isinstance(raw, dict):
                return raw
            if isinstance(raw, (bytes, bytearray, str)):
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
        except Exception:  # noqa: BLE001
            pass
        return {}

    def save(self, key: str, value: dict[str, Any]) -> None:
        try:
            if self._dict is not None:
                self._dict[key] = value
            elif self._cache is not None:
                self._cache.set_json(key, value, ttl=172800)
            elif self._redis is not None:
                self._redis.set(key, json.dumps(value, ensure_ascii=False), ex=172800)
        except Exception:  # noqa: BLE001 - fall back to in-process dict
            self._dict = {} if self._dict is None else self._dict
            self._dict[key] = value
            self.backend = "memory"

    @property
    def key(self) -> str:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return f"{STATE_KEY}:{day}"


def _blank_state() -> dict[str, Any]:
    return {
        "daily_total": 0,
        "usd_total": 0.0,
        "over_limit_count": 0,
        "runs": {},
        "by_model": {},
    }


class TokenBudget:
    """Track per-run and daily token / USD budgets, returning degradation hints."""

    def __init__(self, cfg=CFG, storage: Any = None):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._storage = _StorageAdapter(storage)
        self._memory_key = self._storage.key
        self._memory_state = self._storage.load(self._memory_key) or _blank_state()
        self.backend = self._storage.backend

    def _load(self) -> dict[str, Any]:
        key = self._storage.key
        if key != self._memory_key:
            self._memory_key = key
            self._memory_state = _blank_state()
        state = self._storage.load(key)
        # Redis / cache is authoritative when it holds a newer or equal total;
        # keep the in-process copy as a fallback when storage is unavailable.
        if state and int(state.get("daily_total", 0)) >= int(self._memory_state.get("daily_total", 0)):
            self._memory_state = state
        return self._memory_state

    def _save(self, state: dict[str, Any]) -> None:
        self._memory_state = state
        self._storage.save(self._memory_key, state)

    @staticmethod
    def _nonneg_int(value: Any) -> int:
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    def record(self, run_id: str, model: str, prompt_tokens: int,
               completion_tokens: int, usd: float = 0.0) -> dict:
        """Record token usage and return ``{run_total, daily_total, allowed, degraded, reason}``."""
        tokens = self._nonneg_int(prompt_tokens) + self._nonneg_int(completion_tokens)
        try:
            usd = max(0.0, float(usd))
        except (TypeError, ValueError):
            usd = 0.0
        run_id = str(run_id or "anonymous")
        model = str(model or "unknown")
        per_run = int(getattr(self.cfg, "token_budget_per_run", 60000))
        daily = int(getattr(self.cfg, "token_budget_daily", 1000000))
        usd_daily = float(getattr(self.cfg, "usd_budget_daily", 5.0))

        with self._lock:
            state = self._load()
            runs = state.setdefault("runs", {})
            by_model = state.setdefault("by_model", {})
            run = runs.setdefault(run_id, {"tokens": 0, "usd": 0.0, "already_over": False})
            run["tokens"] = int(run.get("tokens", 0)) + tokens
            run["usd"] = float(run.get("usd", 0.0)) + usd
            state["daily_total"] = int(state.get("daily_total", 0)) + tokens
            state["usd_total"] = float(state.get("usd_total", 0.0)) + usd
            m = by_model.setdefault(model, {"tokens": 0, "usd": 0.0, "calls": 0})
            m["tokens"] = int(m.get("tokens", 0)) + tokens
            m["usd"] = float(m.get("usd", 0.0)) + usd
            m["calls"] = int(m.get("calls", 0)) + 1

            reason = ""
            if run["tokens"] > per_run or run.get("already_over"):
                reason = "per_run_limit_exceeded"
                run["already_over"] = True
            elif int(state["daily_total"]) > daily:
                reason = "daily_limit_exceeded"
            elif usd_daily > 0 and float(state["usd_total"]) > usd_daily:
                reason = "usd_daily_limit_exceeded"

            allowed = not bool(reason)
            if not allowed:
                state["over_limit_count"] = int(state.get("over_limit_count", 0)) + 1
            self._save(state)
            return {
                "run_total": int(run["tokens"]),
                "daily_total": int(state["daily_total"]),
                "allowed": allowed,
                "degraded": not allowed,
                "reason": reason,
            }

    def stats(self) -> dict:
        """Return per-model accounting, total cost and over-limit count."""
        with self._lock:
            state = self._load()
            by_model = {
                k: {"tokens": int(v.get("tokens", 0)),
                    "usd": round(float(v.get("usd", 0.0)), 6),
                    "calls": int(v.get("calls", 0))}
                for k, v in state.get("by_model", {}).items()
            }
            return {
                "daily_total": int(state.get("daily_total", 0)),
                "usd_total": round(float(state.get("usd_total", 0.0)), 6),
                "over_limit_count": int(state.get("over_limit_count", 0)),
                "by_model": by_model,
                "runs": len(state.get("runs", {})),
                "backend": self.backend,
            }
