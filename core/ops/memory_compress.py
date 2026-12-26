"""Layered memory compression: semantic dedup, conflict detection, confidence/recency protection.

No external embedding model is required: ``_similarity`` combines token-set
Jaccard / containment with character-bigram cosine similarity, which handles
Chinese and English feedback well. High-confidence and recent memories are
always retained in the ``pinned`` layer; lower-ranked duplicates/conflicts are
merged into the surviving entry.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone

HIGH_CONFIDENCE = 0.8
RECENT_DAYS = 7
SIM_THRESHOLD = 0.55
CONFLICT_THRESHOLD = 0.45
CONFLICT_CUES = ("不要", "禁止", "避免", "不能使用", "别", "不能", "not ", "never ", "avoid ", "no ")
NEGATION_CUES = ("使用", "采用", "必须", "use ", "always ", "prefer ", "优先")


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[\u4e00-\u9fff]|[a-z0-9]+", text.lower()))


def _bigrams(text: str) -> dict[str, int]:
    t = re.sub(r"\s+", "", text.lower())
    if len(t) < 2:
        return {t: 1} if t else {}
    out: dict[str, int] = {}
    for i in range(len(t) - 1):
        bg = t[i:i + 2]
        out[bg] = out.get(bg, 0) + 1
    return out


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    ta, tb = _tokens(a), _tokens(b)
    jaccard = len(ta & tb) / len(ta | tb) if (ta | tb) else 0.0
    containment = len(ta & tb) / min(len(ta), len(tb)) if ta and tb else 0.0
    ba, bb = _bigrams(a), _bigrams(b)
    dot = sum(w * bb.get(k, 0) for k, w in ba.items())
    na = math.sqrt(sum(w * w for w in ba.values()))
    nb = math.sqrt(sum(w * w for w in bb.values()))
    cosine = dot / (na * nb) if na and nb else 0.0
    return round(0.45 * jaccard + 0.25 * containment + 0.30 * cosine, 4)


def _polarity(text: str) -> int:
    """0 = neutral, 1 = positive instruction, -1 = negative/prohibition."""
    low = text.lower()
    stripped = low
    for cue in CONFLICT_CUES:
        stripped = stripped.replace(cue, " ")
    neg = stripped != low
    pos = any(c in stripped for c in NEGATION_CUES)
    if neg:
        return -1
    return 1 if pos else 0


def _confidence(m: dict) -> float:
    try:
        return max(0.0, min(1.0, float(m.get("confidence", 0.5))))
    except (TypeError, ValueError):
        return 0.5


def _age_days(m: dict, now_ts: float) -> float:
    for field in ("created_at", "last_used_at", "ts", "updated_at"):
        raw = m.get(field)
        if raw is None:
            continue
        try:
            ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
            return max(0.0, (now_ts - ts) / 86400.0)
        except ValueError:
            if isinstance(raw, (int, float)):
                return max(0.0, (now_ts - float(raw)) / 86400.0)
    return float("inf")  # unknown timestamp -> treated as old, not pinned by recency


def _priority(m: dict, now_ts: float) -> tuple:
    conf = _confidence(m)
    age = _age_days(m, now_ts)
    pinned = conf >= HIGH_CONFIDENCE or age <= RECENT_DAYS
    return (1 if pinned else 0, round(conf, 4), -age)


def compress_memories(memories: list[dict], max_keep: int = 20) -> dict:
    """Merge near-duplicate / conflicting feedback while protecting pinned memories.

    ``kept`` is sorted by layered priority (pinned high-confidence & recent first).
    When a duplicate/conflict pair is found, the higher-priority entry survives;
    its ``merged_count`` is increased and conflicting text is recorded in
    ``conflicts`` for human review (never silently overwritten).
    """
    max_keep = max(1, int(max_keep))
    now_ts = datetime.now(timezone.utc).timestamp()
    items = [dict(m) for m in memories if isinstance(m, dict)]
    items.sort(key=lambda m: _priority(m, now_ts), reverse=True)

    kept: list[dict] = []
    conflicts: list[dict] = []
    merged = 0
    dropped = 0

    for cand in items:
        text = str(cand.get("content") or cand.get("text") or "")
        target = None
        best_sim = 0.0
        for existing in kept:
            etext = str(existing.get("content") or existing.get("text") or "")
            sim = _similarity(text, etext)
            if sim > best_sim:
                best_sim, target = sim, existing
        if target is not None and best_sim >= SIM_THRESHOLD:
            # Higher-priority item survives; target is already >= cand by sort order.
            target["merged_count"] = int(target.get("merged_count", 0)) + 1
            merged += 1
            p1, p2 = _polarity(str(target.get("content") or "")), _polarity(text)
            if best_sim >= CONFLICT_THRESHOLD and p1 * p2 == -1:
                conflicts.append({
                    "kept": str(target.get("content") or ""),
                    "conflicting": text,
                    "similarity": best_sim,
                    "kept_confidence": _confidence(target),
                    "conflicting_confidence": _confidence(cand),
                    "resolution": "kept_higher_priority_needs_human_review",
                })
            continue
        # Also record explicit conflicts (opposite polarity on similar topic) below SIM_THRESHOLD
        if target is None or best_sim < SIM_THRESHOLD:
            for existing in kept:
                etext = str(existing.get("content") or existing.get("text") or "")
                sim = _similarity(text, etext)
                if sim >= CONFLICT_THRESHOLD and _polarity(etext) * _polarity(text) == -1:
                    conflicts.append({
                        "kept": etext,
                        "conflicting": text,
                        "similarity": sim,
                        "kept_confidence": _confidence(existing),
                        "conflicting_confidence": _confidence(cand),
                        "resolution": "kept_higher_priority_needs_human_review",
                    })
                    break
        if len(kept) < max_keep:
            cand.setdefault("layer", "pinned" if _priority(cand, now_ts)[0] else "compressed")
            kept.append(cand)
        else:
            dropped += 1

    return {"kept": kept, "merged": merged, "conflicts": conflicts, "dropped": dropped}
