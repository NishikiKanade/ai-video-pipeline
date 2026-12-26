"""Initial schema: runs, run_events, memories, rag_docs."""
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY, idea TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
        engine TEXT NOT NULL DEFAULT 'BLENDER_WORKBENCH', degraded TEXT NOT NULL DEFAULT '[]',
        recipe_json TEXT NOT NULL DEFAULT '{}', version INTEGER NOT NULL DEFAULT 1,
        trace_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_runs_status_created ON runs(status, created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_runs_trace ON runs(trace_id);
    CREATE TABLE IF NOT EXISTS run_events (
        id BIGSERIAL PRIMARY KEY, run_id TEXT NOT NULL, node TEXT NOT NULL, status TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '', artifact_path TEXT, artifact_sha256 TEXT,
        duration_ms INTEGER DEFAULT 0, degraded INTEGER DEFAULT 0, created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_events_run_id ON run_events(run_id, id);
    CREATE INDEX IF NOT EXISTS idx_events_node_status ON run_events(node, status);
    CREATE TABLE IF NOT EXISTS memories (
        id BIGSERIAL PRIMARY KEY, scope TEXT NOT NULL DEFAULT 'global', kind TEXT NOT NULL,
        content TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'user', confidence REAL NOT NULL DEFAULT 1.0,
        ttl_days INTEGER NOT NULL DEFAULT 90, last_used_at TEXT NOT NULL, created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_memories_scope_kind ON memories(scope, kind);
    CREATE INDEX IF NOT EXISTS idx_memories_expires ON memories(expires_at);
    CREATE TABLE IF NOT EXISTS rag_docs (
        id BIGSERIAL PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '', embedding TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_rag_docs_tags ON rag_docs(tags);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS rag_docs, memories, run_events, runs;")
