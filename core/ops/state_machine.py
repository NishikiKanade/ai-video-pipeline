"""Strict stage state machine: ordered transitions, skip detection and zombie runs.

``TRANSITIONS`` is the canonical no-skip adjacency table for the 4-stage core
pipeline; ``StateMachine(stages)`` derives exact adjacency for any backend stage
list so no stage can be jumped over.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from ..prod_config import CFG

# Legal node transitions: no skipping allowed. Terminal stage has empty successor set.
TRANSITIONS: dict[str, set[str]] = {
    "script": {"previs"},
    "previs": {"render"},
    "render": {"mux"},
    "mux": set(),
}

# Status-level transitions (per node / run lifecycle).
STATUS_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running"},
    "running": {"ok", "failed", "degraded", "cache_hit"},
    "ok": {"running"},       # explicit retry of a completed stage
    "degraded": {"running"},
    "failed": {"running"},   # retry after failure
    "cache_hit": set(),
}

TERMINAL_OK = {"ok", "degraded", "cache_hit"}
TERMINAL_ANY = TERMINAL_OK | {"failed"}
META_STATUSES = {"log", "info", "metric", "heartbeat"}


def _parse_ts(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


class StateMachine:
    def __init__(self, stages: list[str], running_timeout_sec: int = CFG.watchdog_stall_sec):
        self.stages = list(stages)
        self.transitions: dict[str, set[str]] = {
            s: ({self.stages[i + 1]} if i + 1 < len(self.stages) else set())
            for i, s in enumerate(self.stages)
        }
        self.running_timeout_sec = running_timeout_sec

    def validate(self, events: list[dict], now: float | None = None) -> dict:
        """Validate an ordered event log; detect skips, out-of-order, repeat fails and zombies."""
        now = time.time() if now is None else float(now)
        violations: list[dict] = []
        completed: list[str] = []
        cursor = 0
        # node -> last status seen, first running timestamp, consecutive failures
        node_status: dict[str, str] = {}
        running_since: dict[str, float] = {}
        fail_streak: dict[str, int] = {}

        for idx, ev in enumerate(events):
            if not isinstance(ev, dict):
                continue
            node = str(ev.get("node") or "")
            status = str(ev.get("status") or "")
            if not status or status in META_STATUSES:
                continue
            if node not in self.transitions:
                # Meta events (e.g. "backend", "delivery", "pipeline") are not stage gates.
                continue

            prev_status = node_status.get(node)
            if status == "running":
                if prev_status in TERMINAL_OK:
                    violations.append({"type": "duplicate_stage", "index": idx, "node": node,
                                       "status": status, "message": f"已完成节点 {node} 重复执行"})
                else:
                    ts = _parse_ts(ev.get("created_at") or ev.get("ts"))
                    running_since.setdefault(node, now if ts is None else ts)
                node_status[node] = status
                continue

            if status not in TERMINAL_ANY:
                violations.append({"type": "unknown_status", "index": idx, "node": node,
                                   "status": status, "message": f"非法状态 {status}"})
                continue

            # Check allowed status transition for the same node (retry allowed after failure).
            if prev_status and prev_status not in STATUS_TRANSITIONS and status != "failed":
                violations.append({"type": "illegal_status_transition", "index": idx, "node": node,
                                   "status": status, "message": f"{prev_status} -> {status} 非法"})

            expected = self.stages[cursor] if cursor < len(self.stages) else None
            if status == "failed":
                fail_streak[node] = fail_streak.get(node, 0) + 1
                if fail_streak[node] >= 2:
                    violations.append({"type": "repeated_failure", "index": idx, "node": node,
                                       "status": status,
                                       "message": f"节点 {node} 连续失败 {fail_streak[node]} 次"})
            else:
                fail_streak[node] = 0

            if node != expected:
                if expected is None:
                    violations.append({"type": "after_terminal", "index": idx, "node": node,
                                       "status": status, "message": f"流水线已结束后仍出现 {node}"})
                else:
                    kind = "skip_step" if node in self.stages[cursor + 1:] else "out_of_order"
                    violations.append({"type": kind, "index": idx, "node": node,
                                       "status": status,
                                       "message": f"期望 {expected}，实际 {node}（禁止跳步/乱序）"})
            elif status in TERMINAL_OK:
                completed.append(node)
                cursor += 1

            running_since.pop(node, None)
            node_status[node] = status

        # Zombie detection: a node entered "running" but never emitted a terminal status,
        # and its heartbeat is older than running_timeout_sec.
        stuck = False
        for node, started in running_since.items():
            idle = now - started
            if idle >= self.running_timeout_sec:
                stuck = True
                violations.append({"type": "zombie_running", "node": node, "status": "running",
                                   "idle_sec": round(idle, 2),
                                   "message": f"节点 {node} running 超时 {idle:.0f}s 无终态（僵尸）"})

        return {
            "valid": not violations,
            "violations": violations,
            "completed": completed,
            "stuck": stuck,
        }
