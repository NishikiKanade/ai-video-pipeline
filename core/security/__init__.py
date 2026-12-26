"""Production security layer: auth, injection defense, token budgets and loop guards."""
from __future__ import annotations

from .auth import AuthGuard
from .budget import TokenBudget
from .injection import (
    INJECTION_PATTERNS,
    check_corpus_trust,
    detect_injection,
    poisoning_audit,
    sanitize_user_input,
    wrap_rag_context,
)
from .loops import LoopGuard

__all__ = [
    "AuthGuard",
    "TokenBudget",
    "LoopGuard",
    "INJECTION_PATTERNS",
    "detect_injection",
    "sanitize_user_input",
    "wrap_rag_context",
    "check_corpus_trust",
    "poisoning_audit",
]
