"""PostgreSQL backup via pg_dump and restore-drill verification.

Production path:
    sudo -n docker exec <container> pg_dump -U <user> -d <db> --format=plain --no-owner
    > backups/pg_YYYYMMDDTHHMMSSZ.dump

``backup_postgres`` never raises: failures are reported as ``{"ok": False, "error": ...}``
so a scheduler can turn them into alerts without crashing the caller.
``verify_backup`` performs the minimal restore-drill check: file exists, non-empty,
sha256 matches either the sidecar ``.sha256`` file (or an optional expected sha),
and the plain SQL dump contains PostgreSQL structural markers.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from ..prod_config import CFG

PG_CONTAINER = os.getenv("WORKBENCH_PG_CONTAINER", "ai-video-workbench-postgres-1")
BACKUP_TIMEOUT = 300

# Structural markers written by pg_dump --format=plain for a PostgreSQL database.
PG_MARKERS = (
    "PostgreSQL database dump",
    "PGDUMP",
    "CREATE TABLE",
    "SET statement_timeout",
)


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_postgres(out_dir: str = CFG.backup_dir) -> dict:
    """Dump the running Postgres container to disk; return metadata, never raise."""
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = Path(out_dir) / f"pg_{stamp}.dump"
    result: dict = {"ok": False, "path": str(target), "bytes": 0,
                    "sha256": "", "ts": ts, "error": ""}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "sudo", "-n", "docker", "exec",
            os.getenv("WORKBENCH_PG_CONTAINER", PG_CONTAINER),
            "pg_dump", "-U", os.getenv("POSTGRES_USER", "workbench"),
            "-d", os.getenv("POSTGRES_DB", "video_workbench"),
            "--format=plain", "--no-owner", "--no-privileges",
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=BACKUP_TIMEOUT)
        if proc.returncode != 0:
            result["error"] = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()[:500]
            return result
        data = proc.stdout
        if not data or b"PostgreSQL database dump" not in data[:4096]:
            result["error"] = "pg_dump output empty or missing PostgreSQL header"
            return result
        tmp = target.with_suffix(".dump.tmp")
        tmp.write_bytes(data)
        digest = sha256_file(tmp)
        os.replace(tmp, target)
        target.with_name(target.name + ".sha256").write_text(digest + "\n", encoding="utf-8")
        result.update({"ok": True, "bytes": len(data), "sha256": digest})
        return result
    except Exception as exc:  # noqa: BLE001 - contract requires no exception
        result["error"] = f"{type(exc).__name__}: {exc}"[:500]
        return result


def verify_backup(path: str, expected_sha256: str | None = None) -> dict:
    """Minimal restore-drill verification of a plain pg_dump file.

    Checks: exists, non-empty, sha256 (sidecar or expected), PG dump markers
    (header + SQL CREATE TABLE / COPY structure). Never raises.
    """
    p = Path(path)
    out: dict = {"ok": False, "path": str(p), "bytes": 0, "sha256": "",
                 "markers": [], "error": ""}
    try:
        if not p.is_file():
            out["error"] = "backup file not found"
            return out
        size = p.stat().st_size
        out["bytes"] = size
        if size <= 0:
            out["error"] = "backup file is empty"
            return out
        digest = sha256_file(p)
        out["sha256"] = digest
        sidecar = Path(str(p) + ".sha256")
        expected = expected_sha256
        if expected is None and sidecar.is_file():
            sidecar_text = sidecar.read_text(encoding="utf-8").strip()
            expected = sidecar_text.split()[0] if sidecar_text else None
        if expected and expected.lower() != digest.lower():
            out["error"] = "sha256 mismatch (corrupted or tampered backup)"
            return out
        head = p.read_bytes()[:65536].decode("utf-8", "replace")
        found = [m for m in PG_MARKERS if m in head]
        out["markers"] = found
        if "PostgreSQL database dump" not in head and "PGDUMP" not in head:
            out["error"] = "missing PostgreSQL dump header"
            return out
        if not re.search(r"(CREATE TABLE|COPY\s+\S+\s+\()", head):
            out["error"] = "missing PG schema/data structure (CREATE TABLE/COPY)"
            return out
        out["ok"] = True
        return out
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:500]
        return out
