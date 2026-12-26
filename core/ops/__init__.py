"""Production operations layer: observability, backup, versioned cache,
state machine, watchdog, HITL gate, memory compression and skill mining.
"""
from __future__ import annotations

from .backup import backup_postgres, verify_backup
from .cache_versioned import VersionedCache
from .hitl import ApprovalGate
from .memory_compress import compress_memories
from .observability import JsonLogger, Metrics, evaluate_alerts, system_resources
from .skill_miner import mine_skill_candidates
from .state_machine import TRANSITIONS, StateMachine
from .watchdog import FrameWatchdog, ResourceGate

__all__ = [
    "JsonLogger", "Metrics", "evaluate_alerts", "system_resources",
    "backup_postgres", "verify_backup",
    "VersionedCache",
    "TRANSITIONS", "StateMachine",
    "ResourceGate", "FrameWatchdog",
    "ApprovalGate",
    "compress_memories",
    "mine_skill_candidates",
]
