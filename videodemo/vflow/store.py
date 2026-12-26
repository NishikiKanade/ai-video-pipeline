"""SQLite 持久化 + 事件溯源 + CAS 乐观锁 + 版本控制。

表：
  runs        每次视频生成任务
  events      不可变事件流（进度/日志/消息链路/缓存命中/门禁）
  artifacts   中间产物（含版本、状态、生成配方）
  reviews     审阅记录（含具体 reasons，用于失败回灌）
  llm_cache   LLM 响应缓存
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import DB_PATH, RUNS_DIR

_local = threading.local()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect():
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")       # 读写不互相阻塞
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db():
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = connect()
        _local.conn = conn
    try:
        yield conn
        conn.commit()          # 每次操作后提交，保证数据落盘
    except Exception:
        conn.rollback()
        raise


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            idea TEXT,
            preset TEXT,
            status TEXT,              -- queued/running/reviewing/done/failed/aborted
            current_node TEXT,
            retry_count INTEGER DEFAULT 0,
            output TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            node TEXT,
            type TEXT,                -- started/progress/completed/failed/qc_passed/qc_failed/cache_hit/cache_miss
            payload TEXT,             -- JSON
            parent_event_id INTEGER,
            created_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
        CREATE TABLE IF NOT EXISTS artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            node TEXT NOT NULL,
            type TEXT,
            path TEXT,
            version INTEGER DEFAULT 1,
            status TEXT DEFAULT 'pending',  -- pending/reviewing/approved/rejected/superseded
            recipe TEXT,                     -- JSON: seed/prompt/timestamp
            parent_version INTEGER,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            artifact_id INTEGER NOT NULL,
            reviewer TEXT,
            verdict TEXT,
            reasons TEXT,
            rubric_version TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS llm_cache (
            key TEXT PRIMARY KEY,
            response TEXT,
            created_at TEXT
        );
        """)


# ---------- runs ----------

def create_run(run_id, idea, preset="vector_explainer"):
    with db() as c:
        c.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
                  (run_id, idea, preset, "queued", None, 0, None, now(), now()))


def set_run(run_id, **fields):
    fields["updated_at"] = now()
    sets = ",".join(f"{k}=?" for k in fields)
    with db() as c:
        c.execute(f"UPDATE runs SET {sets} WHERE run_id=?",
                  (*fields.values(), run_id))


# CAS：只有仍处于 reviewing 的产物才能被 approve，防多 worker 重复推进
def set_run_cas(run_id, expected_status, new_status):
    with db() as c:
        cur = c.execute(
            "UPDATE runs SET status=?, updated_at=? WHERE run_id=? AND status=?",
            (new_status, now(), run_id, expected_status))
        return cur.rowcount > 0


def get_run(run_id):
    with db() as c:
        row = c.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return dict(row) if row else None


def list_runs(limit=50):
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))]


# ---------- events ----------

def emit(run_id, node, etype, payload=None, parent=None):
    with db() as c:
        cur = c.execute(
            "INSERT INTO events(run_id,node,type,payload,parent_event_id,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (run_id, node, etype,
             json.dumps(payload or {}, ensure_ascii=False), parent, now()))
        return cur.lastrowid


def events(run_id, after_id=0, limit=500):
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT ?",
            (run_id, after_id, limit))]


def progress(run_id, node, percent, message=""):
    emit(run_id, node, "progress", {"percent": percent, "message": message})


# ---------- artifacts & reviews ----------

def add_artifact(run_id, node, atype, path, version=1, recipe=None, parent_version=None):
    with db() as c:
        cur = c.execute(
            "INSERT INTO artifacts(run_id,node,type,path,version,status,recipe,parent_version,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (run_id, node, atype, str(path), version, "pending",
             json.dumps(recipe or {}, ensure_ascii=False), parent_version, now()))
        return cur.lastrowid


def artifact_path(run_id, node, atype, version=None):
    with db() as c:
        q = "SELECT * FROM artifacts WHERE run_id=? AND node=? AND type=?"
        args = [run_id, node, atype]
        if version is not None:
            q += " AND version=?"; args.append(version)
        q += " ORDER BY version DESC LIMIT 1"
        row = c.execute(q, args).fetchone()
        return Path(row["path"]) if row else None


def list_artifacts(run_id):
    with db() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM artifacts WHERE run_id=? ORDER BY id", (run_id,))]


def next_version(run_id, node, atype):
    with db() as c:
        row = c.execute(
            "SELECT MAX(version) AS v FROM artifacts WHERE run_id=? AND node=? AND type=?",
            (run_id, node, atype)).fetchone()
        return (row["v"] or 0) + 1


def add_review(artifact_id, reviewer, verdict, reasons=None, rubric="v1"):
    with db() as c:
        cur = c.execute(
            "INSERT INTO reviews(artifact_id,reviewer,verdict,reasons,rubric_version,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (artifact_id, reviewer, verdict,
             json.dumps(reasons or [], ensure_ascii=False), rubric, now()))
        return cur.lastrowid


def latest_reasons(run_id):
    """取最近一次门禁失败的具体原因，用于失败回灌。"""
    with db() as c:
        row = c.execute("""
            SELECT rv.reasons FROM reviews rv
            JOIN artifacts a ON a.id = rv.artifact_id
            WHERE a.run_id=? AND rv.verdict='fail'
            ORDER BY rv.id DESC LIMIT 1
        """, (run_id,)).fetchone()
        return json.loads(row["reasons"]) if row else []


# ---------- cleanup ----------

def cleanup(days_map, keep_folders=("out",)):
    """按保留期清理旧 run 的临时产物，保留成片与配方。"""
    from datetime import timedelta
    removed = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(days_map.values()))
    with db() as c:
        runs = c.execute("SELECT run_id, created_at, status FROM runs").fetchall()
    for r in runs:
        created = datetime.fromisoformat(r["created_at"])
        if created >= cutoff:
            continue
        run_dir = RUNS_DIR / r["run_id"]
        if not run_dir.exists():
            continue
        for child in run_dir.iterdir():
            if child.name in keep_folders:
                continue
            if child.is_dir():
                import shutil
                shutil.rmtree(child, ignore_errors=True)
                removed.append(str(child))
    return removed


init_db()
