"""chunking.py — 滑窗 + 语义双模式切分.

- SlidingWindowChunker: 按句子聚合，窗口 ~380 字符、重叠 ~80 字符（均可配），段落边界强切。
- SemanticChunker: 相邻句 embedding 余弦相似度滑窗检测断点（sim < mean - 1σ 处切分），
  段落边界强切，超长段回落滑窗，琐碎段自动并入邻段。

每个 chunk 记录：doc_id、ord、text、n_chars、n_sentences、start_line、end_line。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Callable, Sequence

from . import DEFAULT_OVERLAP_CHARS, DEFAULT_WINDOW_CHARS, MAX_CHUNK_CHARS

# 句子终止符：CJK 标点 + 换行（英文句点不作为终止符，避免 0.04 / v1.5 这类数字被切碎）
_SENT_SPLIT = re.compile(r"[^。！？；!?;\n]*[。！？；!?;\n]|[^。！？；!?;\n]+")
_HEADING = re.compile(r"^#{1,6}\s")


@dataclass
class Sentence:
    """切分原子：一行内的一个句单元（含终止标点）。"""
    text: str
    start_line: int
    end_line: int


@dataclass
class Chunk:
    """入库最小单元；ord 为 doc 内 0 起的稳定序号。"""
    doc_id: str
    ord: int
    text: str
    n_chars: int
    n_sentences: int
    start_line: int
    end_line: int
    meta: dict = field(default_factory=dict)

    def as_row(self) -> dict:
        return {
            "doc_id": self.doc_id, "ord": self.ord, "text": self.text,
            "n_chars": self.n_chars, "n_sentences": self.n_sentences,
            "start_line": self.start_line, "end_line": self.end_line,
        }


def split_sentences(text: str) -> list[Sentence]:
    """把 Markdown/纯文本切成句单元；空行与标题行视为段落边界（返回边界哨兵 None）。"""
    out: list[Sentence | None] = []
    line_no = 0
    for raw in text.split("\n"):
        line_no += 1
        line = raw.rstrip()
        if not line.strip():
            out.append(None)  # 段落边界
            continue
        if _HEADING.match(line):
            out.append(Sentence(line, line_no, line_no))
            out.append(None)  # 标题后强切
            continue
        pos = 0
        for m in _SENT_SPLIT.finditer(line):
            unit = m.group(0)
            if not unit.strip():
                pos += len(unit)
                continue
            out.append(Sentence(unit, line_no, line_no))
            pos += len(unit)
    # 结尾补一个边界，便于滑窗 flush
    if out and out[-1] is not None:
        out.append(None)
    return out  # type: ignore[return-value]


def _make_chunk(doc_id: str, sents: Sequence[Sentence], ord_: int) -> Chunk:
    text = "".join(s.text for s in sents)
    return Chunk(
        doc_id=doc_id, ord=ord_, text=text, n_chars=len(text),
        n_sentences=len(sents), start_line=sents[0].start_line,
        end_line=sents[-1].end_line,
    )


def _is_heading(text: str) -> bool:
    return bool(_HEADING.match(text))


def _valid_chars(text: str) -> int:
    return len(_VALID_CHARS.findall(text))


_VALID_CHARS = re.compile(r"[\u4e00-\u9fff0-9A-Za-z]")


def _merge_thin(chunks: list[Chunk], thin_valid: int = 30, merge_cap: int = 560) -> list[Chunk]:
    """碎片后置合并：有效字符 < 30 的 chunk 并入邻块（优先并入后一块，放不下并入前一块）。"""
    out: list[list[Chunk]] = [[c] for c in chunks]
    i = 0
    while i < len(out):
        group = out[i]
        vc = sum(_valid_chars(c.text) for c in group)
        size = sum(c.n_chars for c in group)
        if vc < thin_valid:
            if i + 1 < len(out) and size + sum(c.n_chars for c in out[i + 1]) <= merge_cap:
                out[i + 1] = group + out[i + 1]
                del out[i]
                continue
            if i > 0 and sum(c.n_chars for c in out[i - 1]) + size <= merge_cap:
                out[i - 1].extend(group)
                del out[i]
                continue
        i += 1
    flat: list[Chunk] = []
    for g in out:
        if len(g) == 1:
            flat.append(g[0])
        else:
            text = "".join(c.text for c in g)
            flat.append(Chunk(g[0].doc_id, g[0].ord, text, len(text),
                              sum(c.n_sentences for c in g),
                              g[0].start_line, g[-1].end_line))
    return flat


def _renumber(chunks: list[Chunk], doc_id: str) -> list[Chunk]:
    return [replace(c, doc_id=doc_id, ord=i) for i, c in enumerate(chunks)]


class SlidingWindowChunker:
    """句子聚合滑窗：window_chars 为窗口目标长度，overlap_chars 为相邻窗口重叠预算。"""

    def __init__(self, window_chars: int = DEFAULT_WINDOW_CHARS,
                 overlap_chars: int = DEFAULT_OVERLAP_CHARS):
        if overlap_chars >= window_chars:
            raise ValueError("overlap_chars must be < window_chars")
        self.window_chars = window_chars
        self.overlap_chars = overlap_chars

    def chunk(self, doc_id: str, text: str) -> list[Chunk]:
        marked = split_sentences(text)
        sents: list[Sentence] = []
        para_end: set[int] = set()
        for s in marked:
            if s is None:
                if sents:
                    para_end.add(len(sents) - 1)
            else:
                sents.append(s)
        if not sents:
            return []

        chunks: list[Chunk] = []
        cur: list[Sentence] = []
        cur_len = 0
        pending_head: list[Sentence] = []
        cur_is_tail = False  # cur 只剩上一块的 overlap 尾巴（未消耗新内容）

        def flush() -> None:
            nonlocal cur, cur_len, cur_is_tail
            if not cur or cur_is_tail:
                return  # 空块或纯 overlap 尾巴不成块（尾巴等新内容合流，或被标题丢弃）
            chunks.append(_make_chunk(doc_id, cur, len(chunks)))
            # overlap 尾巴：只携带内容句（排除标题），预算 min(overlap, 35% 窗口, 30% 本块长度)
            tail: list[Sentence] = []
            t_len = 0
            emitted = sum(len(s.text) for s in cur)
            budget = min(self.overlap_chars, int(self.window_chars * 0.35),
                         max(20, int(emitted * 0.3)))
            for s in reversed(cur):
                if _is_heading(s.text):
                    continue
                if t_len + len(s.text) > budget:
                    break
                tail.insert(0, s)
                t_len += len(s.text)
            cur = tail.copy()
            cur_len = t_len
            cur_is_tail = bool(cur)

        for i, s in enumerate(sents):
            if _is_heading(s.text):
                if cur and not cur_is_tail:  # 关闭上一节；尾巴静默丢弃
                    flush()
                cur, cur_len, cur_is_tail = [], 0, False
                pending_head.append(s)
                continue
            if not cur and pending_head:
                cur = pending_head.copy()
                pending_head = []
                cur_is_tail = False
            cur.append(s)
            cur_len += len(s.text)
            cur_is_tail = False
            if cur_len >= self.window_chars or (i in para_end and i + 1 < len(sents)):
                flush()
        flush()
        merged = _merge_thin(chunks)
        return _renumber(merged, doc_id)


class SemanticChunker:
    """语义切分：相邻句相似度低于 mean - 1σ 处断开；段落边界强切。

    embedder: Callable[[list[str]], Sequence] 返回与输入等长的向量序列（numpy 数组）。
    统计量（mean/σ）按文档计算，实现 per-doc 自适应。
    """

    def __init__(self, embedder: Callable[[list[str]], Sequence],
                 max_chars: int = MAX_CHUNK_CHARS,
                 min_chars: int = 60,
                 fallback: SlidingWindowChunker | None = None):
        self.embedder = embedder
        self.max_chars = max_chars
        self.min_chars = min_chars
        self.fallback = fallback or SlidingWindowChunker()

    def _groups(self, doc_id: str, text: str) -> list[list[Sentence]]:
        para_end: set[int] = set()
        sents: list[Sentence] = []
        for s in split_sentences(text):
            if s is None:
                if sents:
                    para_end.add(len(sents) - 1)
            else:
                sents.append(s)
        if not sents:
            return []
        embs = list(self.embedder([s.text for s in sents]))
        if len(sents) >= 3:
            import numpy as np
            sims = [float(np.dot(embs[i], embs[i + 1])) for i in range(len(sents) - 1)]
            mean = sum(sims) / len(sims)
            std = (sum((x - mean) ** 2 for x in sims) / len(sims)) ** 0.5
            thresh = mean - std
        else:
            thresh = -2.0  # 句子太少：全部一组
        groups: list[list[Sentence]] = []
        cur: list[Sentence] = []
        for i, s in enumerate(sents):
            cur.append(s)
            new_topic = (i in para_end) or (i < len(sents) - 1 and sims[i] < thresh)
            if new_topic:
                groups.append(cur)
                cur = []
        if cur:
            groups.append(cur)
        # 过小组合并到邻组（判据与 QC 一致：有效字符 < 30；优先并入后一组，末尾并入前一组）
        out: list[list[Sentence]] = []
        i = 0
        while i < len(groups):
            g = groups[i]
            vc = sum(_valid_chars(s.text) for s in g)
            size = sum(len(s.text) for s in g)
            if vc < 30 and i + 1 < len(groups) and size + sum(len(s.text) for s in groups[i + 1]) <= 640:
                groups[i + 1] = g + groups[i + 1]
            elif vc < 30 and out and sum(len(s.text) for s in out[-1]) + size <= 640:
                out[-1].extend(g)
            else:
                out.append(g)
            i += 1
        return out

    def chunk(self, doc_id: str, text: str) -> list[Chunk]:
        chunks: list[Chunk] = []
        for g in self._groups(doc_id, text):
            t = "".join(s.text for s in g)
            if len(t) > self.max_chars:
                for c in self.fallback.chunk(doc_id, t):
                    c.meta["semantic_fallback"] = True
                    chunks.append(c)
            else:
                chunks.append(_make_chunk(doc_id, g, len(chunks)))
        return _renumber(chunks, doc_id)
