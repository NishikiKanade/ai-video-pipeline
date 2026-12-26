"""Agent loop detection: n-gram output repetition and identical tool-call streaks."""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter, defaultdict
from typing import Any

from ..prod_config import CFG

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[a-z0-9_]+", re.IGNORECASE)


def _tokens(text: str) -> list[str]:
    if not isinstance(text, str):
        return []
    # Treat each CJK character as one token, latin/numeric words as one token.
    return _TOKEN_RE.findall(text.lower())


class LoopGuard:
    """Stateful per-run guard for degenerate generation and tool-call loops."""

    def __init__(self, cfg=CFG):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._outputs: dict[str, list[float]] = defaultdict(list)
        self._tool_streaks: dict[str, dict[str, int]] = defaultdict(dict)
        self._tool_counts: dict[str, Counter[str]] = defaultdict(Counter)
        self._last_text: dict[str, str] = {}

    def _ngram_ratio(self, text: str, n: int) -> float:
        toks = _tokens(text)
        if len(toks) < n * 2:
            return 0.0
        grams = Counter(tuple(toks[i:i + n]) for i in range(len(toks) - n + 1))
        total = sum(grams.values())
        # Share of n-grams that are NOT unique: repeated content.
        return round((total - len(grams)) / total, 4)

    def check_output(self, run_id: str, text: str) -> dict:
        """Return ``{"loop": bool, "repeat_ratio": float, "reason": str}``."""
        threshold = float(getattr(self.cfg, "loop_ngram_repeat", 0.55))
        n = 4
        ratio = max(self._ngram_ratio(text, i) for i in (3, 4, 5))
        loop = ratio >= threshold
        reason = ""
        if loop:
            reason = f"ngram_repeat_ratio={ratio:.3f} >= {threshold:.3f}"
        with self._lock:
            history = self._outputs[str(run_id)]
            history.append(ratio)
            if len(history) > 64:
                del history[:-64]
            # Consecutive identical outputs also indicate a stuck generation loop.
            if not loop and len(history) >= 2 and history[-1] > 0.9 and history[-2] > 0.9 \
                    and text and self._last_text.get(str(run_id)) == text:
                loop = True
                ratio = max(ratio, 0.95)
                reason = "identical_consecutive_output"
            self._last_text[str(run_id)] = text
        return {"loop": loop, "repeat_ratio": ratio, "reason": reason}

    def check_tool_call(self, run_id: str, tool: str, args: dict) -> dict:
        """Flag ``>= loop_repeat_threshold`` consecutive identical (tool, args) calls."""
        threshold = max(2, int(getattr(self.cfg, "loop_repeat_threshold", 3)))
        max_steps = int(getattr(self.cfg, "loop_max_steps", 12))
        rid, tool = str(run_id), str(tool)
        canonical = json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)
        digest = hashlib.sha256((tool + ":" + canonical).encode("utf-8")).hexdigest()[:16]
        with self._lock:
            streaks = self._tool_streaks[rid]
            counts = self._tool_counts[rid]
            if streaks.get("last_digest") == digest:
                streaks[digest] = int(streaks.get(digest, 0)) + 1
            else:
                streaks.clear()
                streaks["last_digest"] = digest
                streaks[digest] = 1
            counts[digest] += 1
            streak = int(streaks.get(digest, 1))
            total = sum(counts.values())
            loop = streak >= threshold
            reason = ""
            if loop:
                reason = f"tool={tool} identical_args_streak={streak} >= {threshold}"
            elif max_steps > 0 and total > max_steps:
                loop = True
                reason = f"max_steps_exceeded={total} > {max_steps}"
            return {"loop": loop, "streak": streak, "reason": reason}

    def reset(self, run_id: str) -> None:
        """Clear all loop state for a run."""
        rid = str(run_id)
        with self._lock:
            self._outputs.pop(rid, None)
            self._tool_streaks.pop(rid, None)
            self._tool_counts.pop(rid, None)
            self._last_text.pop(rid, None)
