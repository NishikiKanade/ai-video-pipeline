"""store.py — PostgreSQL + pgvector 存储（IVFFlat）与 BM25 语料持久化.

表结构（dim 默认 384，可配）：
  rag_chunks(id bigserial PK, doc_id text, sha text, ord int, text_md text, n_chars int,
             embedding vector(384), model text, created_at timestamptz default now(),
             UNIQUE (doc_id, ord))
索引：IVFFlat (embedding vector_cosine_ops) WITH (lists=100)，查询 probes 可配。

embedding 模型版本写入 model 列；检索/写入前校验 model 一致，不一致抛 ModelMismatchError；
维度不匹配抛 DimensionMismatchError。pgvector 扩展未就绪时抛带等待/重试说明的 RagStoreError。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from . import EMBED_DIM, EMBED_MODEL


class RagStoreError(Exception):
    """pgvector/存储层不可用或配置错误。"""


class DimensionMismatchError(RagStoreError):
    pass


class ModelMismatchError(RagStoreError):
    pass


def default_dsn() -> str:
    raw = os.getenv("DATABASE_URL",
                    "postgresql+psycopg://workbench:workbench_dev@127.0.0.1:5432/video_workbench")
    return raw.replace("postgresql+psycopg://", "postgresql://", 1)


def vec_to_pg(vec: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


class PgVectorStore:
    """pgvector 存储 + BM25 语料落盘。table 参数允许测试使用独立表，互不污染。"""

    def __init__(self, dsn: str | None = None, table: str = "rag_chunks",
                 dim: int = EMBED_DIM, model: str = EMBED_MODEL,
                 lists: int = 100, probes: int = 10):
        import psycopg  # 延迟导入，避免无 DB 环境下 import 失败
        self._psycopg = psycopg
        self.table = table
        self.dim = dim
        self.model = model
        self.lists = lists
        self.probes = probes
        try:
            self.conn = psycopg.connect(_dsn(dsn), autocommit=True, connect_timeout=5)
        except Exception as e:  # noqa: BLE001
            raise RagStoreError(f"PostgreSQL 连接失败（{e}）；请确认容器 ai-video-workbench-postgres-1 已就绪") from e
        self.ensure_extension()
        self.ensure_table()

    # ---------- schema ----------
    def ensure_extension(self) -> None:
        try:
            self.conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        except Exception as e:  # noqa: BLE001
            raise RagStoreError(
                "pgvector 扩展不可用（权限/镜像未就绪）。请等待父代理完成 pgvector/pgvector:pg16 "
                "镜像部署后重试，轮询命令：sudo -n docker exec ai-video-workbench-postgres-1 psql "
                "-U workbench -d video_workbench -t -c \"SELECT extversion FROM pg_extension "
                "WHERE extname='vector';\" 出现版本号后再继续。原始错误: " + str(e)) from e

    def ensure_table(self) -> None:
        self.conn.execute(
            f"""CREATE TABLE IF NOT EXISTS {self.table} (
                id BIGSERIAL PRIMARY KEY,
                doc_id TEXT NOT NULL,
                sha TEXT NOT NULL,
                ord INT NOT NULL,
                text_md TEXT NOT NULL,
                n_chars INT NOT NULL,
                embedding vector({self.dim}),
                model TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (doc_id, ord)
            )""")

    def build_index(self, rebuild: bool = False) -> None:
        """数据入库后建 IVFFlat（lists=100）。rebuild=True 先删旧索引。"""
        idx = f"idx_{self.table}_ivfflat"
        if rebuild:
            self.conn.execute(f"DROP INDEX IF EXISTS {idx}")
        self.conn.execute(
            f"CREATE INDEX IF NOT EXISTS {idx} ON {self.table} "
            f"USING ivfflat (embedding vector_cosine_ops) WITH (lists = {int(self.lists)})")

    # ---------- 写入 ----------
    def check_model(self) -> None:
        rows = self.conn.execute(
            f"SELECT DISTINCT model FROM {self.table} LIMIT 10").fetchall()
        models = {r[0] for r in rows}
        if models and models != {self.model}:
            raise ModelMismatchError(
                f"embedding 模型版本不匹配：库中 {sorted(models)}，当前 {self.model}。"
                f"请重跑索引（ingest→index）或指定一致的 model")

    def upsert_chunks(self, rows: Sequence[dict], embeddings: Sequence[Sequence[float]]) -> int:
        """幂等写入：ON CONFLICT (doc_id, ord) DO UPDATE。返回写入条数。"""
        self.check_model()
        sql = (
            f"INSERT INTO {self.table} (doc_id, sha, ord, text_md, n_chars, embedding, model) "
            f"VALUES (%s, %s, %s, %s, %s, %s::vector, %s) "
            f"ON CONFLICT (doc_id, ord) DO UPDATE SET sha = EXCLUDED.sha, "
            f"text_md = EXCLUDED.text_md, n_chars = EXCLUDED.n_chars, "
            f"embedding = EXCLUDED.embedding, model = EXCLUDED.model, created_at = now()")
        n = 0
        for row, emb in zip(rows, embeddings):
            if len(emb) != self.dim:
                raise DimensionMismatchError(
                    f"向量维度不匹配：得到 {len(emb)}，表 {self.table} 期望 {self.dim}"
                    f"（model={self.model}）。请更换 embedding 模型或重建表")
            self.conn.execute(sql, (row["doc_id"], row.get("sha", ""), int(row["ord"]),
                                    row["text"], int(row["n_chars"]), vec_to_pg(emb), self.model))
            n += 1
        return n

    def delete_doc(self, doc_id: str) -> int:
        cur = self.conn.execute(f"DELETE FROM {self.table} WHERE doc_id = %s", (doc_id,))
        return cur.rowcount

    def sha_index(self) -> dict[str, str]:
        rows = self.conn.execute(
            f"SELECT DISTINCT doc_id, sha FROM {self.table}").fetchall()
        return {r[0]: r[1] for r in rows}

    def count(self) -> int:
        return self.conn.execute(f"SELECT COUNT(*) FROM {self.table}").fetchone()[0]

    # ---------- 检索 ----------
    def search_vector(self, query_vec: Sequence[float], k: int = 50,
                      probes: int | None = None) -> list[dict]:
        self.check_model()
        p = self.probes if probes is None else probes
        with self.conn.transaction():
            self.conn.execute(f"SET LOCAL ivfflat.probes = {int(p)}")
            cur = self.conn.execute(
                f"SELECT doc_id, ord, text_md, n_chars, 1 - (embedding <=> %s::vector) AS cosine "
                f"FROM {self.table} WHERE model = %s "
                f"ORDER BY embedding <=> %s::vector LIMIT %s",
                (vec_to_pg(query_vec), self.model, vec_to_pg(query_vec), int(k)))
            cols = ["doc_id", "ord", "text", "n_chars", "cosine"]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def get_chunks(self, ids: Sequence[tuple[str, int]]) -> list[dict]:
        out: list[dict] = []
        for doc_id, ord_ in ids:
            r = self.conn.execute(
                f"SELECT doc_id, ord, text_md, n_chars FROM {self.table} "
                f"WHERE doc_id = %s AND ord = %s", (doc_id, int(ord_))).fetchone()
            if r:
                out.append({"doc_id": r[0], "ord": r[1], "text": r[2], "n_chars": r[3]})
        return out

    def get_embeddings(self, ids: Sequence[tuple[str, int]]) -> dict[tuple[str, int], list[float]]:
        """批量取向量（重排策略 embedding/blend 用），返回 {(doc_id, ord): vec}。"""
        import re as _re
        out: dict[tuple[str, int], list[float]] = {}
        for doc_id, ord_ in ids:
            r = self.conn.execute(
                f"SELECT embedding FROM {self.table} WHERE doc_id = %s AND ord = %s",
                (doc_id, int(ord_))).fetchone()
            if r and r[0]:
                out[(doc_id, int(ord_))] = [
                    float(x) for x in _re.sub(r"[\[\]]", "", r[0]).split(",")]
        return out

    def close(self) -> None:
        self.conn.close()


# ---------- BM25 语料持久化 ----------
TOKENIZE_STYLE = "core.rag.tokenize (CJK bigram + latin words)"


def persist_tokens(path: str | Path, rows: Sequence[dict]) -> int:
    """rows: [{"doc_id", "ord", "tokens"}]。与 core/rag.py 的 tokenize 兼容风格。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "tokenize": TOKENIZE_STYLE,
               "rows": [{"doc_id": r["doc_id"], "ord": int(r["ord"]),
                         "tokens": list(r["tokens"])} for r in rows]}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return len(payload["rows"])


def load_tokens(path: str | Path) -> list[dict]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return payload["rows"]


def _dsn(dsn: str | None) -> str:
    return dsn or default_dsn()
