"""Lightweight RAG: BM25-like lexical + hashed semantic multi-recall, RRF fusion, rerank and cache."""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from .cache import Cache
from .db import Database


def tokenize(text: str) -> list[str]:
    # CJK bigrams + latin words
    cjk = re.findall(r"[\u4e00-\u9fff]+", text)
    toks = re.findall(r"[a-z0-9_]+", text.lower())
    for chunk in cjk:
        if len(chunk) == 1:
            toks.append(chunk)
        else:
            toks.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return toks


def embed(text: str, dim: int = 64) -> list[float]:
    """Deterministic hashed embedding (zero-cost CPU fallback; swap for local model later)."""
    vec = [0.0] * dim
    for tok in tokenize(text):
        h = int(hashlib.md5(tok.encode("utf-8")).hexdigest(), 16)
        idx = h % dim
        sign = 1.0 if (h >> 8) & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class RAGService:
    def __init__(self, db: Database, cache: Cache | None = None):
        self.db = db
        self.cache = cache

    def upsert(self, title: str, content: str, source: str = "", tags: str = "") -> dict:
        emb = embed(title + " " + content)
        self.db.execute(
            "INSERT INTO rag_docs (title, content, source, tags, embedding, created_at) "
            "VALUES (:title,:content,:source,:tags,:embedding,:created_at)",
            {"title": title, "content": content, "source": source, "tags": tags,
             "embedding": ",".join(f"{x:.4f}" for x in emb), "created_at": datetime.now(timezone.utc).isoformat()},
        )
        if self.cache:
            self.cache.set_json("rag:index_version", self.stats()["docs"], ttl=86400)
        return {"status": "ok", "title": title}

    def _docs(self) -> list[dict]:
        return self.db.execute("SELECT * FROM rag_docs ORDER BY id DESC LIMIT 2000")

    def query(self, query: str, top_k: int = 3, use_cache: bool = True) -> dict[str, Any]:
        key = f"rag:q:{hashlib.sha256(query.encode()).hexdigest()}:{top_k}"
        if use_cache and self.cache:
            hit = self.cache.get_json(key)
            if hit:
                hit["cache_hit"] = True
                return hit

        docs = self._docs()
        q_toks = Counter(tokenize(query))
        q_vec = embed(query)
        lexical: list[tuple[int, float]] = []
        semantic: list[tuple[int, float]] = []
        for idx, doc in enumerate(docs):
            d_toks = Counter(tokenize(doc["title"] + " " + doc["content"] + " " + doc["tags"]))
            overlap = sum(min(q_toks[t], d_toks[t]) for t in q_toks)
            lexical.append((idx, overlap / (sum(q_toks.values()) or 1)))
            emb = doc.get("embedding")
            if emb:
                d_vec = [float(x) for x in emb.split(",")]
                semantic.append((idx, cosine(q_vec, d_vec)))

        def rrf(ranked: list[tuple[int, float]], k: int = 60) -> dict[int, float]:
            return {idx: 1.0 / (k + rank + 1) for rank, (idx, _) in enumerate(sorted(ranked, key=lambda x: -x[1]))}

        l_rrf, s_rrf = rrf(lexical), rrf(semantic)
        fused = {idx: l_rrf.get(idx, 0.0) + s_rrf.get(idx, 0.0) for idx in range(len(docs))}
        ordered = sorted(fused.items(), key=lambda x: -x[1])[:top_k]
        # rerank: boost exact title/tag matches
        reranked = []
        for idx, score in ordered:
            doc = docs[idx]
            boost = 0.2 if query.lower() in (doc["title"] + doc["tags"]).lower() else 0.0
            reranked.append({"title": doc["title"], "content": doc["content"][:500],
                             "source": doc["source"], "score": round(score + boost, 4)})
        result = {"query": query, "cache_hit": False, "channels": ["lexical", "semantic", "rerank"], "results": reranked}
        if self.cache:
            self.cache.set_json(key, result, ttl=1800)
        return result

    def stats(self) -> dict[str, Any]:
        rows = self.db.execute("SELECT COUNT(*) AS n FROM rag_docs")
        return {"docs": rows[0]["n"] if rows else 0, "cache": self.cache.stats() if self.cache else None}
