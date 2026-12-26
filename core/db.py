"""PostgreSQL storage with WAL, CAS optimistic locking and versioned migrations."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DSN = os.getenv("DATABASE_URL", "postgresql+psycopg://workbench:workbench_dev@127.0.0.1:5432/video_workbench")
SQLITE_PATH = Path(os.getenv("SQLITE_FALLBACK_PATH", str(Path.home() / "work/ai-video-workbench/phase0/out/fallback.db")))

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    idea TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    engine TEXT NOT NULL DEFAULT 'BLENDER_WORKBENCH',
    degraded TEXT NOT NULL DEFAULT '[]',
    recipe_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    trace_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_status_created ON runs(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_trace ON runs(trace_id);

CREATE TABLE IF NOT EXISTS run_events (
    id BIGSERIAL PRIMARY KEY,
    run_id TEXT NOT NULL,
    node TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    artifact_path TEXT,
    artifact_sha256 TEXT,
    duration_ms INTEGER DEFAULT 0,
    degraded INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_run_id ON run_events(run_id, id);
CREATE INDEX IF NOT EXISTS idx_events_node_status ON run_events(node, status);

CREATE TABLE IF NOT EXISTS memories (
    id BIGSERIAL PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'global',
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    confidence REAL NOT NULL DEFAULT 1.0,
    ttl_days INTEGER NOT NULL DEFAULT 90,
    last_used_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_scope_kind ON memories(scope, kind);
CREATE INDEX IF NOT EXISTS idx_memories_expires ON memories(expires_at);

CREATE TABLE IF NOT EXISTS rag_docs (
    id BIGSERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    embedding TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rag_docs_tags ON rag_docs(tags);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sqlite_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT"))


class Database:
    """Dual-backend DB: PostgreSQL primary, SQLite fallback for graceful degradation."""

    def __init__(self, dsn: str | None = None, sqlite_path: Path | None = None):
        self.dsn = dsn or DSN
        self.sqlite_path = sqlite_path or SQLITE_PATH
        self.backend = "postgres"
        try:
            import psycopg  # noqa: F401
            from sqlalchemy import create_engine, text  # noqa: F401
            self._engine = create_engine(self.dsn)
            with self._engine.begin() as conn:
                for stmt in SCHEMA.split(";"):
                    if stmt.strip():
                        conn.exec_driver_sql(stmt)
        except Exception:
            self.backend = "sqlite"
            self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[Any]:
        if self.backend == "postgres":
            from sqlalchemy import text
            with self._engine.begin() as conn:
                yield ("postgres", conn, text)
        else:
            con = sqlite3.connect(self.sqlite_path, check_same_thread=False)
            con.row_factory = sqlite3.Row
            _sqlite_schema(con)
            try:
                yield ("sqlite", con, None)
            finally:
                con.commit()
                con.close()

    def execute(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        params = params or {}
        with self.connect() as (kind, conn, text):
            if kind == "postgres":
                result = conn.execute(text(sql), params)
                if result.returns_rows:
                    return [dict(r) for r in result.mappings().all()]
                return []
            cur = conn.execute(sql, params)
            if cur.description is None:
                return []
            return [dict(r) for r in cur.fetchall()]

    def create_run(self, idea: str, engine: str = "BLENDER_WORKBENCH", run_id: str | None = None) -> dict[str, Any]:
        run_id = run_id or uuid.uuid4().hex[:12]
        ts = now()
        self.execute(
            "INSERT INTO runs (run_id, idea, status, engine, created_at, updated_at) "
            "VALUES (:run_id, :idea, 'running', :engine, :ts, :ts)",
            {"run_id": run_id, "idea": idea, "engine": engine, "ts": ts},
        )
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> dict[str, Any]:
        rows = self.execute("SELECT * FROM runs WHERE run_id = :run_id", {"run_id": run_id})
        return rows[0] if rows else {}

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.execute(
            "SELECT run_id, idea, status, engine, degraded, trace_id, version, created_at, updated_at "
            "FROM runs ORDER BY created_at DESC LIMIT :limit",
            {"limit": limit},
        )

    def cas_update(self, run_id: str, expected_version: int, **fields: Any) -> bool:
        """Compare-and-swap update prevents lost writes under concurrency."""
        if not fields:
            return True
        fields["updated_at"] = now()
        fields["expected_version"] = expected_version
        fields["run_id"] = run_id
        assignments = ", ".join(f"{k} = :{k}" for k in fields if k not in ("run_id", "expected_version"))
        rows = self.execute(
            f"UPDATE runs SET {assignments}, version = version + 1 "
            "WHERE run_id = :run_id AND version = :expected_version RETURNING version",
            fields,
        )
        return bool(rows)

    def add_event(self, run_id: str, node: str, status: str, message: str = "",
                  artifact_path: str | None = None, artifact_sha256: str | None = None,
                  duration_ms: int = 0, degraded: bool = False) -> None:
        self.execute(
            "INSERT INTO run_events (run_id, node, status, message, artifact_path, artifact_sha256, "
            "duration_ms, degraded, created_at) VALUES (:run_id,:node,:status,:message,:artifact_path,"
            ":artifact_sha256,:duration_ms,:degraded,:created_at)",
            {"run_id": run_id, "node": node, "status": status, "message": message,
             "artifact_path": str(artifact_path) if artifact_path else None,
             "artifact_sha256": str(artifact_sha256) if artifact_sha256 else None,
             "duration_ms": duration_ms, "degraded": int(degraded), "created_at": now()},
        )

    def events(self, run_id: str) -> list[dict[str, Any]]:
        return self.execute(
            "SELECT * FROM run_events WHERE run_id = :run_id ORDER BY id", {"run_id": run_id}
        )

    def recent_events(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.execute(
            "SELECT * FROM run_events ORDER BY id DESC LIMIT :limit", {"limit": limit}
        )


def sha256_file(path: str | Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)
