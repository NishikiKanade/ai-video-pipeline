"""chunk_qc.py — 入库前质量门禁.

规则：
1) 超长：n_chars > 600 → 进入超限清单并自动二切（句子边界就近切分，再超限递归）。
2) 琐碎：有效字符（CJK/字母/数字）< 30，或与相邻 chunk 词集合 Jaccard > 0.9（去重）。
3) 琐碎率 = 琐碎 chunk 数 / 总数；> 15% → 整体 FAIL，拒绝入库，输出报告。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from .chunking import Chunk
from . import MAX_CHUNK_CHARS

_VALID = re.compile(r"[\u4e00-\u9fff0-9A-Za-z]")
_CJK_LATIN_TOK = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9_]+")


def valid_chars(text: str) -> int:
    return len(_VALID.findall(text))


def _token_set(text: str) -> set[str]:
    toks: set[str] = set()
    for cjk in re.findall(r"[\u4e00-\u9fff]+", text.lower()):
        if len(cjk) == 1:
            toks.add(cjk)
        else:
            toks.update(cjk[i:i + 2] for i in range(len(cjk) - 1))
    toks.update(re.findall(r"[a-z0-9_]+", text.lower()))
    return toks


def neighbor_jaccard(a: str, b: str) -> float:
    sa, sb = _token_set(a), _token_set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _split_one(chunk: Chunk, limit: int) -> list[Chunk]:
    """句子边界就近切分；无句边界（如图表/URL 长行）则在 limit 处硬切。任一半仍超限递归。"""
    import re as _re
    units = [u for u in _re.findall(r"[^。！？；!?;\n]*[。！？；!?;\n]|[^。！？；!?;\n]+", chunk.text) if u.strip()]
    if len(units) < 2:
        # 硬切兜底：无句边界可切（如 ASCII 图/超长 URL）
        t = chunk.text
        if len(t) <= limit:
            return [chunk]
        out = []
        for i in range(0, len(t), limit):
            part = t[i:i + limit]
            out.append(Chunk(chunk.doc_id, chunk.ord, part, len(part), 1,
                             chunk.start_line, chunk.end_line, dict(chunk.meta)))
        return out
    # 找到累计长度 ≤ limit 的最大前缀
    acc = 0
    cut = 0
    for i, u in enumerate(units[:-1]):
        if acc + len(u) > limit and i > 0:
            break
        acc += len(u)
        cut = i + 1
    if cut == 0 or cut >= len(units):
        out = []
        t = chunk.text
        for i in range(0, len(t), limit):
            part = t[i:i + limit]
            out.append(Chunk(chunk.doc_id, chunk.ord, part, len(part), 1,
                             chunk.start_line, chunk.end_line, dict(chunk.meta)))
        return out
    left = "".join(units[:cut])
    right = "".join(units[cut:])
    la = Chunk(chunk.doc_id, chunk.ord, left, len(left), cut, chunk.start_line, chunk.end_line, dict(chunk.meta))
    ra = Chunk(chunk.doc_id, chunk.ord, right, len(right), len(units) - cut, chunk.start_line, chunk.end_line, dict(chunk.meta))
    out = []
    for part in (la, ra):
        if part.n_chars > limit:
            out.extend(_split_one(part, limit))
        else:
            out.append(part)
    return out


def split_oversized(chunks: list[Chunk], limit: int = MAX_CHUNK_CHARS) -> tuple[list[Chunk], list[Chunk]]:
    """返回 (切分后的新列表, 被二切的原 chunk 列表)，ord 全局重排。"""
    out: list[Chunk] = []
    split_src: list[Chunk] = []
    for c in chunks:
        if c.n_chars > limit:
            parts = _split_one(c, limit)
            if len(parts) > 1:
                split_src.append(c)
                out.extend(parts)
            else:
                out.append(c)
        else:
            out.append(c)
    # ord 重排
    renumbered: list[Chunk] = []
    counter: dict[str, int] = {}
    for c in out:
        n = counter.get(c.doc_id, 0)
        renumbered.append(replace(c, ord=n))
        counter[c.doc_id] = n + 1
    return renumbered, split_src


@dataclass
class QCReport:
    total: int
    oversized: list[dict] = field(default_factory=list)
    trivial: list[dict] = field(default_factory=list)
    trivial_rate: float = 0.0
    verdict: str = "PASS"
    notes: list[str] = field(default_factory=list)
    per_doc: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "total": self.total, "oversized": self.oversized, "trivial": self.trivial,
            "trivial_rate": round(self.trivial_rate, 4), "verdict": self.verdict,
            "notes": self.notes, "per_doc": self.per_doc,
        }


def run_qc(chunks: list[Chunk], max_chars: int = MAX_CHUNK_CHARS,
           min_valid: int = 30, dup_jaccard: float = 0.9,
           trivial_rate_fail: float = 0.15) -> QCReport:
    report = QCReport(total=len(chunks))
    per_doc_counter: dict[str, dict] = {}
    by_doc: dict[str, list[Chunk]] = {}
    for c in chunks:
        by_doc.setdefault(c.doc_id, []).append(c)

    for doc_id, doc_chunks in by_doc.items():
        d_stats = per_doc_counter.setdefault(doc_id, {"chunks": len(doc_chunks), "trivial": 0, "oversized": 0})
        for i, c in enumerate(doc_chunks):
            reasons = []
            if c.n_chars > max_chars:
                reasons.append(f"oversize:{c.n_chars}>{max_chars}")
                d_stats["oversized"] += 1
            vc = valid_chars(c.text)
            if vc < min_valid:
                reasons.append(f"thin:{vc}<{min_valid}")
            if i + 1 < len(doc_chunks):
                j = neighbor_jaccard(c.text, doc_chunks[i + 1].text)
                if j > dup_jaccard:
                    reasons.append(f"dup:{j:.2f}")
            if reasons:
                d_stats["trivial"] += 1
                report.trivial.append({"doc_id": doc_id, "ord": c.ord,
                                       "n_chars": c.n_chars, "reasons": reasons})
        if d_stats["oversized"]:
            report.notes.append(
                f"{doc_id}: {d_stats['oversized']} 个超限 chunk（run_qc 不切分，"
                f"请先调用 split_oversized 再入库）")

    report.trivial_rate = (len(report.trivial) / len(chunks)) if chunks else 0.0
    report.per_doc = per_doc_counter
    report.verdict = "FAIL" if report.trivial_rate > trivial_rate_fail else "PASS"
    if report.verdict == "FAIL":
        report.notes.append(
            f"琐碎率 {report.trivial_rate:.2%} > 阈值 {trivial_rate_fail:.0%} → 拒绝入库")
    return report
