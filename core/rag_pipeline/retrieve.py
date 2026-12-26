"""retrieve.py — 双路召回 + RRF 融合 + 重排.

- BM25（rank_bm25，语料 tokenize 与 core/rag.py 兼容）取 top50
- pgvector IVF 余弦取 top50
- RRF 融合（k=60）→ flashrank 重排（ms-marco-MiniLM-L-12-v2 ONNX CPU）→ top10
- 输出 ranked chunks + 每路得分 + 重排分 + 总耗时分解（召回/融合/重排 ms）

四种 mode（评测对比用）：bm25 / vector / hybrid_rrf / hybrid_rrf_rerank。
重排器不可用时自动降级为 hybrid_rrf 并标注 degraded=rerank_skipped（如实呈现）。
检索确定性：所有排序均带 (score desc, doc_id, ord) 稳定次级键。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from . import EMBED_MODEL, RERANK_MODEL, RRF_K, RECALL_TOP_K
from .store import PgVectorStore, load_tokens

try:  # 玩具版词法，保证 BM25 语料风格一致（只导入，不修改）
    from core.rag import tokenize
except Exception:  # pragma: no cover
    from .chunk_qc import _token_set as _ts  # 兜底不应发生

    def tokenize(text: str) -> list[str]:  # type: ignore
        return sorted(_ts(text))


# ---------- Embedding ----------
class Embedder:
    """fastembed ONNX 封装（paraphrase-multilingual-MiniLM-L12-v2, 384 维）。

    threads 显式限制 onnxruntime 线程预算：渲染等 CPU 密集任务并行时，默认
    核数线程会与渲染线程互相踩踏（实测单次 embedding 从 ~5s 降到 ~0.1s）。
    """

    def __init__(self, model_name: str = EMBED_MODEL, cache_dir: str = ".ragcache/fastembed",
                 threads: int = 2):
        self.model_name = model_name
        self.cache_dir = cache_dir
        self.threads = threads
        self._model = None

    def _ensure(self):
        if self._model is None:
            from fastembed import TextEmbedding
            self._model = TextEmbedding(self.model_name, cache_dir=self.cache_dir,
                                        threads=self.threads)
        return self._model

    def embed(self, texts: Sequence[str]) -> list[np.ndarray]:
        out = [np.asarray(v, dtype=np.float32) for v in self._ensure().embed(list(texts))]
        return [v / (np.linalg.norm(v) or 1.0) for v in out]

    def embed_one(self, text: str) -> np.ndarray:
        return self.embed([text])[0]

    @property
    def dim(self) -> int:
        return int(self.embed_one("dim probe").shape[0])


# ---------- Rerank ----------
class Reranker:
    """flashrank 封装；模型缺失/加载失败时 available=False（降级路径）。

    flashrank 用默认 SessionOptions（intra_op=物理核数）；这里以运行时 shim 注入
    SessionOptions（不改库文件），把线程预算钉在 cpu_threads，避免与渲染互踩。
    """

    def __init__(self, model_name: str = RERANK_MODEL, cache_dir: str = ".ragcache/flashrank",
                 cpu_threads: int = 2, max_length: int = 256):
        self.model_name = model_name
        self.cache_dir = cache_dir
        self.cpu_threads = cpu_threads
        self.max_length = max_length
        self.error: str | None = None
        self._ranker = None
        try:
            import onnxruntime as ort
            orig = ort.InferenceSession

            def _limited_session(path, *a, **kw):  # noqa: ANN001
                so = ort.SessionOptions()
                so.intra_op_num_threads = cpu_threads
                so.inter_op_num_threads = 1
                kw["sess_options"] = so
                return orig(path, *a, **kw)

            ort.InferenceSession = _limited_session
            try:
                from flashrank import Ranker
                self._ranker = Ranker(model_name=model_name, cache_dir=cache_dir,
                                      max_length=max_length)
            finally:
                ort.InferenceSession = orig
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"

    @property
    def available(self) -> bool:
        return self._ranker is not None

    def rerank(self, query: str, items: list[dict]) -> list[tuple[int, float]]:
        """输入 items（需含 text 字段），返回 [(原下标, score)] 按分数降序。"""
        if not self.available or not items:
            return []
        from flashrank import RerankRequest
        passages = [{"id": i, "text": it["text"][:1200]} for i, it in enumerate(items)]
        ranked = self._ranker.rerank(RerankRequest(query=query, passages=passages))
        return [(int(r["id"]), float(r["score"])) for r in ranked]


# ---------- 结果 ----------
@dataclass
class RetrievalResult:
    query: str
    mode: str
    hits: list[dict] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    degraded: list[str] = field(default_factory=list)

    @property
    def total_ms(self) -> float:
        return self.timings.get("total_ms", 0.0)


class HybridRetriever:
    """双路召回 + RRF + 可选重排（四种策略，全部确定性）。

    rerank_strategy：
    - identity  : 保持 RRF 序（实测本语料最优：flashrank 英文交叉编码器在中文上劣化排序）
    - flashrank : flashrank 交叉编码器（ms-marco 系英文模型；英文语料可用）
    - embedding : 用库中已存 chunk 向量与查询向量的余弦重排（bi-encoder 重排，近零成本）
    - blend     : 0.5*归一化RRF + 0.5*余弦 的加权重排
    mode 名可显式指定策略：hybrid_rrf_rerank[_flashrank|_embedding|_blend]。
    """

    def __init__(self, store: PgVectorStore, embedder: Embedder,
                 reranker: Reranker | None = None,
                 bm25_rows: list[dict] | None = None,
                 recall_k: int = RECALL_TOP_K, rrf_k: int = RRF_K,
                 rerank_candidates: int = 20, probes: int = 10,
                 rerank_strategy: str = "identity"):
        from rank_bm25 import BM25Okapi
        self.store = store
        self.embedder = embedder
        self.reranker = reranker or Reranker()
        self.recall_k = recall_k
        self.rrf_k = rrf_k
        self.rerank_candidates = rerank_candidates
        self.probes = probes
        self.rerank_strategy = rerank_strategy
        rows = bm25_rows if bm25_rows is not None else []
        self.bm25_ids: list[tuple[str, int]] = [(r["doc_id"], int(r["ord"])) for r in rows]
        self.bm25 = BM25Okapi([r["tokens"] for r in rows]) if rows else None

    # ---------- 召回 ----------
    def _bm25_search(self, query: str, k: int) -> tuple[list[tuple[str, int]], float]:
        t0 = time.perf_counter()
        if self.bm25 is None:
            return [], (time.perf_counter() - t0) * 1000
        scores = self.bm25.get_scores(tokenize(query))
        order = sorted(range(len(scores)),
                       key=lambda i: (-float(scores[i]), self.bm25_ids[i][0], self.bm25_ids[i][1]))
        top = [(self.bm25_ids[i], float(scores[i])) for i in order[:k]]
        return top, (time.perf_counter() - t0) * 1000

    def _vector_search(self, query: str, k: int) -> tuple[list[tuple[str, int]], float]:
        t0 = time.perf_counter()
        qvec = self.embedder.embed_one(query)
        rows = self.store.search_vector(qvec, k=k, probes=self.probes)
        top = [((r["doc_id"], int(r["ord"])), float(r["cosine"])) for r in rows]
        return top, (time.perf_counter() - t0) * 1000

    # ---------- 融合 ----------
    def _rrf(self, rankings: list[list[tuple[str, int]]]) -> dict[tuple[str, int], float]:
        fused: dict[tuple[str, int], float] = {}
        for ranking in rankings:
            for rank, (cid, _s) in enumerate(ranking):
                fused[cid] = fused.get(cid, 0.0) + 1.0 / (self.rrf_k + rank + 1)
        return fused

    def _fetch(self, ids: list[tuple[str, int]]) -> dict[tuple[str, int], dict]:
        if not ids:
            return {}
        return {(r["doc_id"], r["ord"]): r for r in self.store.get_chunks(ids)}

    @staticmethod
    def _resolve_strategy(mode: str, default: str) -> str | None:
        if mode in ("bm25", "vector", "hybrid_rrf"):
            return None
        if mode == "hybrid_rrf_rerank":
            return default
        for suffix, strat in (("_flashrank", "flashrank"), ("_embedding", "embedding"),
                              ("_blend", "blend"), ("_identity", "identity")):
            if mode == f"hybrid_rrf_rerank{suffix}":
                return strat
        raise ValueError(f"unknown mode: {mode}")

    # ---------- 重排（策略化） ----------
    def _apply_rerank(self, query: str, query_vec, fused: list[tuple[tuple[str, int], float]],
                      texts: dict, strategy: str, top_k: int,
                      timings: dict, degraded: list[str]) -> list[dict]:
        cands = fused[:max(top_k, self.rerank_candidates)]
        base = [{"doc_id": cid[0], "ord": cid[1], "text": texts.get(cid, {}).get("text", ""),
                 "n_chars": texts.get(cid, {}).get("n_chars", 0), "rrf": s}
                for cid, s in cands]
        if strategy == "flashrank":
            if not self.reranker.available:
                degraded.append("rerank_skipped")
                strategy = "identity"
            else:
                t0 = time.perf_counter()
                pairs = self.reranker.rerank(query, base)
                timings["rerank_ms"] = (time.perf_counter() - t0) * 1000
                return [dict(base[idx], rank=i, rerank_score=round(sc, 6),
                             rerank_strategy="flashrank")
                        for i, (idx, sc) in enumerate(pairs[:top_k])]
        if strategy in ("embedding", "blend"):
            t0 = time.perf_counter()
            stored = self.store.get_embeddings([(b["doc_id"], b["ord"]) for b in base])
            import numpy as np
            max_rrf = max((b["rrf"] for b in base), default=1.0) or 1.0
            for b in base:
                cid = (b["doc_id"], b["ord"])
                vec = stored.get(cid)
                cos = float(np.dot(query_vec, vec)) if vec is not None else 0.0
                b["cosine"] = round(cos, 6)
                cos_n = max(0.0, min(1.0, (cos + 1.0) / 2.0))
                b["_score"] = cos if strategy == "embedding" else \
                    0.5 * (b["rrf"] / max_rrf) + 0.5 * cos_n
            base.sort(key=lambda b: (-b["_score"], b["doc_id"], b["ord"]))
            timings["rerank_ms"] = (time.perf_counter() - t0) * 1000
            out = []
            for i, b in enumerate(base[:top_k]):
                row = {k: v for k, v in b.items() if not k.startswith("_")}
                row["rank"] = i
                row["rerank_strategy"] = strategy
                out.append(row)
            return out
        # identity：保持 RRF 序
        return [dict(b, rank=i, rerank_strategy="identity") for i, b in enumerate(base[:top_k])]

    # ---------- 主入口 ----------
    def retrieve(self, query: str, top_k: int = 10,
                 mode: str = "hybrid_rrf_rerank") -> RetrievalResult:
        strategy = self._resolve_strategy(mode, self.rerank_strategy)
        t_total = time.perf_counter()
        timings: dict[str, float] = {"bm25_ms": 0.0, "vector_ms": 0.0,
                                     "fuse_ms": 0.0, "rerank_ms": 0.0}
        degraded: list[str] = []
        hits: list[dict] = []

        if mode == "bm25":
            ranked, timings["bm25_ms"] = self._bm25_search(query, top_k)
            t0 = time.perf_counter()
            texts = self._fetch([cid for cid, _ in ranked])
            timings["fuse_ms"] = (time.perf_counter() - t0) * 1000
            hits = [{"rank": i, "doc_id": cid[0], "ord": cid[1],
                     "text": texts.get(cid, {}).get("text", ""),
                     "n_chars": texts.get(cid, {}).get("n_chars", 0),
                     "bm25_score": round(s, 6)} for i, (cid, s) in enumerate(ranked)]
        elif mode == "vector":
            ranked, timings["vector_ms"] = self._vector_search(query, top_k)
            t0 = time.perf_counter()
            texts = self._fetch([cid for cid, _ in ranked])
            timings["fuse_ms"] = (time.perf_counter() - t0) * 1000
            hits = [{"rank": i, "doc_id": cid[0], "ord": cid[1],
                     "text": texts.get(cid, {}).get("text", ""),
                     "n_chars": texts.get(cid, {}).get("n_chars", 0),
                     "cosine": round(s, 6)} for i, (cid, s) in enumerate(ranked)]
        else:  # hybrid_rrf*：双路召回 + RRF + （可选）重排
            bm25_ranked, timings["bm25_ms"] = self._bm25_search(query, self.recall_k)
            vec_ranked, timings["vector_ms"] = self._vector_search(query, self.recall_k)
            t_fuse0 = time.perf_counter()
            fused = self._rrf([bm25_ranked, vec_ranked])
            timings["fuse_ms"] = (time.perf_counter() - t_fuse0) * 1000
            ordered = sorted(fused.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
            query_vec = self.embedder.embed_one(query)
            texts = self._fetch([cid for cid, _ in ordered[:max(top_k, self.rerank_candidates)]])
            hits = self._apply_rerank(query, query_vec, ordered, texts, strategy or "identity",
                                      top_k, timings, degraded)

        timings["total_ms"] = (time.perf_counter() - t_total) * 1000
        return RetrievalResult(query=query, mode=mode, hits=hits,
                               timings={k2: round(v, 2) for k2, v in timings.items()},
                               degraded=degraded)
