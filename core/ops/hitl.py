"""Human-in-the-loop approval gate: block expensive rendering until a human approves.

In-memory store is the default; an injectable store may implement the same
dictionary-like ``get/put`` or dict interface to persist approvals across
restarts. Decisions are terminal: only a ``pending`` approval can transition
to ``approved`` or ``rejected``.
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from ..prod_config import CFG


class _MemoryStore:
    def __init__(self):
        self._items: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def put(self, key: str, value: dict[str, Any]) -> None:
        with self._lock:
            self._items[key] = value

    def get(self, key: str, default=None):
        with self._lock:
            return self._items.get(key, default)

    def values(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._items.values())


class ApprovalGate:
    def __init__(self, store=None, required: bool | None = None):
        self.store = store if store is not None else _MemoryStore()
        self.required = CFG.hitl_required if required is None else required
        self._lock = threading.RLock()

    def _save(self, record: dict) -> None:
        if isinstance(self.store, dict):
            self.store[record["approval_id"]] = record
        else:
            self.store.put(record["approval_id"], record)

    def _all(self) -> list[dict]:
        if isinstance(self.store, dict):
            return list(self.store.values())
        if hasattr(self.store, "values"):
            return list(self.store.values())
        return []

    def _get(self, approval_id: str) -> dict | None:
        if isinstance(self.store, dict):
            return self.store.get(approval_id)
        return self.store.get(approval_id)

    def request(self, run_id: str, stage: str, payload: dict) -> str:
        """Create a pending approval and return its approval_id."""
        approval_id = "ap_" + uuid.uuid4().hex[:12]
        record = {
            "approval_id": approval_id,
            "run_id": str(run_id),
            "stage": str(stage),
            "payload": payload or {},
            "status": "pending",
            "by": "",
            "reason": "",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "decided_at": "",
        }
        with self._lock:
            self._save(record)
        return approval_id

    def _decide(self, approval_id: str, status: str, by: str = "human", reason: str = "") -> bool:
        with self._lock:
            rec = self._get(approval_id)
            if not rec or rec.get("status") != "pending":
                return False
            rec.update({"status": status, "by": by, "reason": reason,
                        "decided_at": datetime.now(timezone.utc).isoformat()})
            self._save(rec)
            return True

    def approve(self, approval_id: str, by: str = "human") -> bool:
        return self._decide(approval_id, "approved", by=by)

    def reject(self, approval_id: str, reason: str) -> bool:
        return self._decide(approval_id, "rejected", by="human", reason=reason)

    def status(self, run_id: str) -> dict:
        out: dict[str, list[dict]] = {"pending": [], "approved": [], "rejected": []}
        with self._lock:
            for rec in self._all():
                if rec.get("run_id") == str(run_id) and rec.get("status") in out:
                    out[rec["status"]].append(rec)
        return out

    def is_approved(self, run_id: str, stage: str) -> bool:
        """Convenience for the render gate: require at least one approval for a stage."""
        return any(r.get("stage") == stage for r in self.status(run_id)["approved"])
