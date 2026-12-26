"""evaluate.py — 黄金集自动评测与四组基线对比.

黄金集：datasets/rag_golden/*.json，每条含 query / expected_doc / also_ok / keywords / answer。

指标：
- recall@5 / recall@10：期望文档（含 also_ok）是否出现在 top-k
- MRR：第一个命中期望文档的倒数排名（accepted = expected_doc + also_ok）
- top1 命中率：rank1 即命中的比例
- keyword_coverage@10：标注关键词在 top-10 文本中的覆盖率
- faithfulness：黄金答案逐句映射回 top-5 来源 chunk 的归因覆盖率
  （词级 overlap ≥ τ1 且 embedding 余弦 ≥ τ2 双阈值）
- 端到端延迟 P50/P95 与 QPS（批量 100 次查询）

对比基线四组：纯 BM25 / 纯向量 / 双路+RRF / 双路+RRF+重排。
"""
from __future__ import annotations

import json
import re
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .retrieve import Embedder, HybridRetriever
from .chunk_qc import _token_set

GOLDEN_DIR = "datasets/rag_golden"
SENT_SPLIT = re.compile(r"[^。！？；!?\n]+")


@dataclass
class GoldenCase:
    id: str
    query: str
    expected_doc: str
    also_ok: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    answer: str = ""

    @property
    def accepted(self) -> set[str]:
        return {self.expected_doc, *self.also_ok}


def load_golden(directory: str | Path = GOLDEN_DIR) -> list[GoldenCase]:
    cases: list[GoldenCase] = []
    for f in sorted(Path(directory).glob("*.json")):
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        items = data["cases"] if isinstance(data, dict) else data
        for it in items:
            cases.append(GoldenCase(
                id=it["id"], query=it["query"], expected_doc=it["expected_doc"],
                also_ok=list(it.get("also_ok", [])),
                keywords=list(it.get("keywords", [])), answer=it.get("answer", "")))
    return cases


# ---------- faithfulness ----------
def _word_overlap(ans: str, chunk: str) -> float:
    ta, tc = _token_set(ans), _token_set(chunk)
    if not ta:
        return 0.0
    return len(ta & tc) / len(ta)


_SENT_UNITS = re.compile(r"[^。！？；!?;\n]*[。！？；!?;\n]|[^。！？；!?;\n]+")


def _split_units(text: str) -> list[str]:
    return [u.strip() for u in _SENT_UNITS.findall(text) if len(u.strip()) >= 6]


def faithfulness(answer: str, chunks: Sequence[dict], embedder: Embedder,
                 tau_overlap: float = 0.35, tau_emb: float = 0.42,
                 min_sent_chars: int = 6, sentence_level: bool = True) -> dict[str, Any]:
    """答案逐句归因覆盖率：句子被支持 = 词级 overlap ≥ τ1 且 embedding 余弦 ≥ τ2（双阈值）。

    sentence_level=True（默认）时，句子与来源 chunk 内的**句级单元**做映射（max-pooling），
    避免短事实型答案对整 chunk 的相似度被长度不对称稀释；映射粒度即「引用句 → 来源句」。
    阈值经正/负对照校准：37 组随机错误 chunk 作负例，(0.35, 0.42) 处误报率 0%、
    正例覆盖率 97.3%（校准数据见 docs/RAG-REPORT.md §2）。

    chunks: 检索到的来源（需含 text）。返回 coverage、逐句明细（审计用）。
    """
    sents = [s.strip() for s in SENT_SPLIT.findall(answer) if s.strip()]
    sents = [s for s in sents if len(s) >= min_sent_chars]
    if not sents or not chunks:
        return {"coverage": 0.0, "n_sentences": len(sents), "sentences": [],
                "tau_overlap": tau_overlap, "tau_emb": tau_emb}
    # 来源映射单元：chunk 整体 + chunk 内句子（整块用于词级 overlap，句级用于 embedding）
    units: list[tuple[str, str]] = []  # (chunk_key, unit_text)
    for c in chunks:
        key = f"{c.get('doc_id')}#{c.get('ord')}"
        if sentence_level:
            for u in _split_units(c["text"]):
                units.append((key, u))
        else:
            units.append((key, c["text"]))
    unit_vecs = embedder.embed([u[1] for u in units])
    details = []
    for s in sents:
        svec = embedder.embed_one(s)
        best = {"overlap": 0.0, "emb": 0.0, "chunk": None}
        for (key, utext), uvec in zip(units, unit_vecs):
            ov = _word_overlap(s, utext)
            emb_sim = float(np.dot(svec, uvec))
            # 帕累托择优：先看词级覆盖，再看语义相似
            if (ov, emb_sim) > (best["overlap"], best["emb"]):
                best = {"overlap": round(ov, 4), "emb": round(emb_sim, 4), "chunk": key}
        supported = best["overlap"] >= tau_overlap and best["emb"] >= tau_emb
        details.append({"sentence": s, "best_overlap": best["overlap"],
                        "best_emb": best["emb"], "best_chunk": best["chunk"],
                        "supported": supported})
    cov = sum(d["supported"] for d in details) / len(details)
    return {"coverage": round(cov, 4), "n_sentences": len(details),
            "sentences": details, "tau_overlap": tau_overlap, "tau_emb": tau_emb,
            "granularity": "sentence" if sentence_level else "chunk"}


# ---------- 单管线评测 ----------
def _percentile(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    idx = min(len(xs) - 1, max(0, int(round(q / 100 * (len(xs) - 1)))))
    return xs[idx]


def evaluate_pipeline(retriever: HybridRetriever, cases: Sequence[GoldenCase],
                      mode: str, embedder: Embedder, ks: tuple[int, ...] = (5, 10),
                      faith_topk: int = 5) -> dict[str, Any]:
    n = len(cases)
    hit1 = 0
    recall: dict[int, int] = {k: 0 for k in ks}
    rr_sum = 0.0
    kw_hit = 0
    faith_scores: list[float] = []
    rows: list[dict] = []
    for case in cases:
        res = retriever.retrieve(case.query, top_k=max(ks), mode=mode)
        doc_seq = [h["doc_id"] for h in res.hits]
        first = next((i for i, d in enumerate(doc_seq) if d in case.accepted), None)
        if first == 0:
            hit1 += 1
        if first is not None:
            rr_sum += 1.0 / (first + 1)
        for k in ks:
            if any(d in case.accepted for d in doc_seq[:k]):
                recall[k] += 1
        top_text = "\n".join(h["text"] for h in res.hits)
        kws = case.keywords or []
        kw_ok = sum(1 for kw in kws if kw.lower() in top_text.lower())
        if kws:
            kw_hit += kw_ok / len(kws)
        faith = faithfulness(case.answer, res.hits[:faith_topk], embedder)
        faith_scores.append(faith["coverage"])
        rows.append({"id": case.id, "first_hit_rank": (first + 1) if first is not None else None,
                     "keywords_hit": f"{kw_ok}/{len(kws)}", "faithfulness": faith["coverage"],
                     "total_ms": res.total_ms, "top1_doc": doc_seq[0] if doc_seq else None,
                     "timings": res.timings, "degraded": res.degraded})
    # 耗时分解均值（黄金集）
    agg: dict[str, float] = {}
    for r in rows:
        for k, v in r["timings"].items():
            agg[k] = agg.get(k, 0.0) + v
    breakdown = {k: round(v / n, 2) for k, v in agg.items()} if n else {}
    metrics = {
        "mode": mode,
        "n_queries": n,
        "recall@5": round(recall[5] / n, 4) if 5 in recall and n else 0.0,
        "recall@10": round(recall[10] / n, 4) if 10 in recall and n else 0.0,
        "mrr": round(rr_sum / n, 4) if n else 0.0,
        "hit@1": round(hit1 / n, 4) if n else 0.0,
        "keyword_coverage@10": round(kw_hit / n, 4) if n else 0.0,
        "faithfulness": round(sum(faith_scores) / n, 4) if n else 0.0,
        "avg_breakdown": breakdown,
    }
    return {"metrics": metrics, "rows": rows}


# ---------- 延迟 / QPS ----------
def measure_latency(retriever: HybridRetriever, cases: Sequence[GoldenCase],
                    mode: str, n: int = 100, warmup: int = 3) -> dict[str, float]:
    """n 次循环黄金集查询；返回 P50/P95/mean(ms) 与 QPS。前 warmup 次为预热不计入。"""
    import itertools
    cyc = itertools.cycle(cases)
    for _ in range(warmup):  # 预热：模型加载/首次 embedding/DB 连接
        retriever.retrieve(next(cyc).query, top_k=10, mode=mode)
    t0 = time.perf_counter()
    totals: list[float] = []
    for i in range(n):
        res = retriever.retrieve(next(cyc).query, top_k=10, mode=mode)
        totals.append(res.total_ms)
    elapsed = time.perf_counter() - t0
    return {"p50_ms": round(_percentile(totals, 50), 2),
            "p95_ms": round(_percentile(totals, 95), 2),
            "mean_ms": round(statistics.mean(totals), 2) if totals else 0.0,
            "qps": round(n / elapsed, 3), "n": n}


# ---------- 四组对比 ----------
# 第 4 组 hybrid_rrf_rerank 使用 retriever.rerank_strategy（CLI --rerank 可换）；
# 第 5 组 embedding 重排（bi-encoder 重排，用库中已存向量，近零成本）作为补充证据。
DEFAULT_MODES = ("bm25", "vector", "hybrid_rrf", "hybrid_rrf_rerank",
                 "hybrid_rrf_rerank_embedding")


def evaluate_all(retriever: HybridRetriever, cases: Sequence[GoldenCase],
                 embedder: Embedder, modes: Sequence[str] = DEFAULT_MODES,
                 qps_n: int = 100, save: str | Path | None = None,
                 threshold: dict | None = None) -> dict[str, Any]:
    results: dict[str, Any] = {
        "config": {
            "embedding": retriever.embedder.model_name,
            "embedding_dim": embedder.dim,
            "rerank": retriever.reranker.model_name if retriever.reranker.available else None,
            "rerank_available": retriever.reranker.available,
            "rerank_strategy": retriever.rerank_strategy,
            "rrf_k": retriever.rrf_k,
            "recall_topk": retriever.recall_k,
            "n_cases": len(cases),
            "faithfulness_thresholds": threshold or {"tau_overlap": 0.35, "tau_emb": 0.42},
            "faithfulness_calibration": "tau 经 37 组随机错误 chunk 负对照校准：fp=0%，正例覆盖率 97.3%（句级映射）",
        },
        "pipelines": {},
    }
    for mode in modes:
        block = evaluate_pipeline(retriever, cases, mode, embedder)
        block["latency"] = measure_latency(retriever, cases, mode, n=qps_n)
        results["pipelines"][mode] = block
        m = block["metrics"]
        print(f"[eval] {mode:<18} recall@5={m['recall@5']:.3f} recall@10={m['recall@10']:.3f} "
              f"mrr={m['mrr']:.3f} hit@1={m['hit@1']:.3f} faith={m['faithfulness']:.3f} "
              f"p50={block['latency']['p50_ms']}ms p95={block['latency']['p95_ms']}ms "
              f"qps={block['latency']['qps']}")
    if save:
        Path(save).parent.mkdir(parents=True, exist_ok=True)
        Path(save).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results
