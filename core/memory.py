"""Long-term memory with TTL expiration, decay and user feedback capture."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .cache import Cache
from .db import Database


class MemoryStore:
    def __init__(self, db: Database, cache: Cache | None = None):
        self.db = db
        self.cache = cache

    def add(self, content: str, scope: str = "global", kind: str = "feedback",
            source: str = "user", confidence: float = 1.0, ttl_days: int = 90) -> dict:
        now = datetime.now(timezone.utc)
        expires = now + timedelta(days=ttl_days)
        self.db.execute(
            "INSERT INTO memories (scope, kind, content, source, confidence, ttl_days, last_used_at, created_at, expires_at) "
            "VALUES (:scope,:kind,:content,:source,:confidence,:ttl_days,:now,:now,:expires)",
            {"scope": scope, "kind": kind, "content": content, "source": source,
             "confidence": confidence, "ttl_days": ttl_days, "now": now.isoformat(), "expires": expires.isoformat()},
        )
        if self.cache:
            self.cache.set_json(f"mem:{scope}:{kind}", content, ttl=min(ttl_days * 86400, 86400))
        return {"status": "ok", "scope": scope, "kind": kind, "expires_at": expires.isoformat()}

    def list(self, scope: str = "global", include_expired: bool = False) -> list[dict]:
        now = datetime.now(timezone.utc).isoformat()
        sql = "SELECT * FROM memories WHERE scope = :scope"
        params: dict = {"scope": scope}
        if not include_expired:
            sql += " AND expires_at > :now"
            params["now"] = now
        sql += " ORDER BY created_at DESC LIMIT 100"
        return self.db.execute(sql, params)

    def expire(self) -> int:
        """Archive/revoke expired memories and decay low-confidence entries."""
        now = datetime.now(timezone.utc)
        rows = self.db.execute("SELECT id, confidence FROM memories WHERE expires_at <= :now", {"now": now.isoformat()})
        self.db.execute("DELETE FROM memories WHERE expires_at <= :now", {"now": now.isoformat()})
        self.db.execute("UPDATE memories SET confidence = confidence * 0.95 WHERE confidence > 0.1")
        return len(rows)

    def recall(self, scope: str = "global", limit: int = 10) -> list[str]:
        entries = self.list(scope)
        entries.sort(key=lambda x: x["confidence"], reverse=True)
        return [e["content"] for e in entries[:limit]]
