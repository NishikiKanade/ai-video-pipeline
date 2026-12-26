"""core.rag_pipeline — 工业级 RAG 全流程（ingest → chunk → qc → store → retrieve → evaluate）.

与玩具版 core/rag.py 并存、互不依赖运行时（仅复用其 tokenize 以保证 BM25 语料风格一致）。

模块一览
--------
- ingest   : 多格式（md/txt/pdf/docx/html）→ Markdown，content sha256，幂等
- chunking : 滑窗 / 语义双模式切分，记录句数与起止行
- chunk_qc : 质量门禁（超限自动二切、琐碎率 >15% 拒绝入库）
- store    : PostgreSQL + pgvector(vector(384)) + IVFFlat(lists=100)，BM25 语料持久化
- retrieve : BM25 + IVF 双路召回 → RRF(k=60) → flashrank 重排 → top10，含耗时分解
- evaluate : 黄金集 recall@k / MRR / 命中率 / faithfulness / P50·P95 / QPS，四组基线对比
- cli      : `python -m core.rag_pipeline <ingest|chunk|qc|index|eval|report|query|run-all>`
"""
from __future__ import annotations

__version__ = "1.0.0"

EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
EMBED_DIM = 384
EMBED_PROVIDER = "fastembed"
RERANK_MODEL = "ms-marco-TinyBERT-L-2-v2"  # 12 核 CPU 与渲染并行下实测 30× 快于 MiniLM-L-12，top1 一致
RERANK_PROVIDER = "flashrank"
RRF_K = 60
RECALL_TOP_K = 50
DEFAULT_WINDOW_CHARS = 380
DEFAULT_OVERLAP_CHARS = 80
MAX_CHUNK_CHARS = 600

from .ingest import IngestedDoc, ingest_directory, ingest_paths, read_any, sha256_text
from .chunking import Chunk, SemanticChunker, SlidingWindowChunker, split_sentences
from .chunk_qc import QCReport, run_qc, split_oversized
from .store import PgVectorStore, persist_tokens, load_tokens
from .retrieve import Embedder, Reranker, HybridRetriever, RetrievalResult
from .evaluate import load_golden, evaluate_pipeline, evaluate_all, faithfulness

__all__ = [
    "IngestedDoc", "ingest_directory", "ingest_paths", "read_any", "sha256_text",
    "Chunk", "SemanticChunker", "SlidingWindowChunker", "split_sentences",
    "QCReport", "run_qc", "split_oversized",
    "PgVectorStore", "persist_tokens", "load_tokens",
    "Embedder", "Reranker", "HybridRetriever", "RetrievalResult",
    "load_golden", "evaluate_pipeline", "evaluate_all", "faithfulness",
    "EMBED_MODEL", "EMBED_DIM", "EMBED_PROVIDER", "RERANK_MODEL", "RERANK_PROVIDER",
    "RRF_K", "RECALL_TOP_K", "DEFAULT_WINDOW_CHARS", "DEFAULT_OVERLAP_CHARS",
    "MAX_CHUNK_CHARS", "__version__",
]
