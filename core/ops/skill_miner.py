"""Mine repeated operation subsequences into human-reviewable skill candidates.

Every emitted candidate is explicitly marked ``status: candidate`` and requires
human approval before it can be promoted to an active skill; this module never
registers, enables or executes skills automatically.
"""
from __future__ import annotations

from collections import Counter
from typing import Iterable

MAX_PATTERN_LEN = 6
MAX_CANDIDATES = 30


def mine_skill_candidates(sequences: list[list[str]], min_count: int = 3) -> list[dict]:
    """Find contiguous operation patterns occurring in >= min_count distinct sequences.

    Returns candidates sorted by (count, length), each with a ``skill_md`` draft
    containing the mandatory human-review banner.
    """
    min_count = max(2, int(min_count))
    seqs = [[str(s) for s in seq] for seq in (sequences or []) if seq]
    # Count each pattern at most once per sequence to avoid one noisy run inflating frequency.
    pattern_seqs: dict[tuple[str, ...], set[int]] = {}
    for idx, seq in enumerate(seqs):
        for start in range(len(seq)):
            for length in range(2, min(MAX_PATTERN_LEN, len(seq) - start) + 1):
                pat = tuple(seq[start:start + length])
                pattern_seqs.setdefault(pat, set()).add(idx)

    counts = Counter({pat: len(ids) for pat, ids in pattern_seqs.items() if len(ids) >= min_count})
    # Keep maximal patterns: drop a pattern if a strictly longer one has the same
    # support (it adds no new skill information).
    filtered = {
        pat: c for pat, c in counts.items()
        if not any(len(other) > len(pat) and other[:len(pat)] == pat and c2 == c
                   for other, c2 in counts.items())
    }
    ranked = sorted(filtered.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))[:MAX_CANDIDATES]

    out: list[dict] = []
    for pat, count in ranked:
        name = "-".join(pat) or "skill"
        steps = "\n".join(f"{i}. `{step}`" for i, step in enumerate(pat, 1))
        skill_md = (
            "---\n"
            f"name: candidate-{name}\n"
            "status: candidate\n"
            "requires_human_review: true\n"
            "auto_enable: false\n"
            f"observed_count: {count}\n"
            "---\n\n"
            "# 候选 Skill（需人审，未生效）\n\n"
            f"在操作日志中出现 {count} 次，重复模式：`{' -> '.join(pat)}`。\n\n"
            "## 建议流程\n" + steps + "\n\n"
            "> ⚠️ 本文件仅为提取候选，须经人工审核、确认参数与边界后方可启用；"
            "未经人审不得自动注册或执行。\n"
        )
        out.append({
            "pattern": list(pat),
            "count": count,
            "skill_md": skill_md,
            "status": "candidate",
            "requires_human_review": True,
            "auto_enable": False,
        })
    return out
