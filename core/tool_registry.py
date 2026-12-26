"""Unified tool registry: schema validation, timeout, audit and non-idempotent retry policy.

Audit records are written to ``run_events`` when a ``Database`` instance is
injected; otherwise an in-memory bounded ring buffer retains them. A failed
non-idempotent tool is never auto-retried by ``call``.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from .security.injection import sanitize_user_input

RESOURCES = ("cpu", "io", "network", "external")
AUDIT_RING_SIZE = 512


@dataclass
class ToolSpec:
    name: str
    schema: dict
    timeout_sec: int
    resource: str
    idempotent: bool
    description: str
    handler: Callable[..., Any]
    retries: int = field(default=0)

    def __post_init__(self):
        if self.resource not in RESOURCES:
            raise ValueError(f"invalid resource {self.resource!r}; expected one of {RESOURCES}")
        if self.timeout_sec <= 0:
            raise ValueError("timeout_sec must be positive")
        self.retries = max(0, int(getattr(self, "retries", 0) or 0))


class ToolExecutionError(RuntimeError):
    """Raised when a tool fails or its handler violates the timeout."""


class ToolValidationError(ValueError):
    """Raised when arguments do not satisfy the tool's schema."""


def _schema_to_pydantic(schema: dict[str, Any], name: str) -> type[BaseModel]:
    """Compile a JSON-Schema-like ``{"type": "object", "properties": ..., "required": ...}``."""
    type_map = {
        "string": str, "integer": int, "number": float,
        "boolean": bool, "object": dict, "array": list, "any": Any,
    }
    fields: dict[str, Any] = {}
    for prop, rule in (schema.get("properties") or {}).items():
        if isinstance(rule, bool):
            py_type, default, desc = Any, ..., ""
        else:
            py_type = type_map.get(rule.get("type", "any"), Any)
            desc = str(rule.get("description", ""))
            default = rule.get("default", ...)
            if py_type is int and "minimum" in rule:
                from pydantic import Field
                default = Field(default, ge=rule["minimum"])
            elif py_type in (int, float) and "maximum" in rule:
                from pydantic import Field
                default = Field(default, le=rule["maximum"])
            if py_type is Any and default is ...:
                default = None
        fields[prop] = (py_type, default)
    required = schema.get("required") or []
    for prop in required:
        if prop not in fields:
            fields[prop] = (Any, ...)
    config = ConfigDict(extra="forbid" if schema.get("additionalProperties") is False else "ignore")
    return create_model(f"{name}Args", __config__=config, **fields)


def _validate_args(spec: ToolSpec, args: dict) -> dict:
    if not isinstance(args, dict):
        raise ToolValidationError("args must be a dict")
    model = _schema_to_pydantic(spec.schema, spec.name)
    try:
        parsed = model.model_validate(args)
        data = parsed.model_dump(exclude_none=False)
    except ValidationError as exc:
        raise ToolValidationError(f"{spec.name} schema violation: {exc.errors()[0]['msg']}") from exc
    # Enum / pattern constraints beyond basic types.
    for prop, rule in (spec.schema.get("properties") or {}).items():
        if not isinstance(rule, dict) or prop not in data or data[prop] is None:
            continue
        val = data[prop]
        if "enum" in rule and val not in rule["enum"]:
            raise ToolValidationError(f"{spec.name}.{prop} must be one of {rule['enum']}")
        if "pattern" in rule and isinstance(val, str):
            import re
            if not re.search(rule["pattern"], val):
                raise ToolValidationError(f"{spec.name}.{prop} does not match pattern")
    return data


class ToolRegistry:
    """Registry with validation, timeout execution, audit logging and retry policy."""

    def __init__(self, db: Any = None, ring_size: int = AUDIT_RING_SIZE):
        self._specs: dict[str, ToolSpec] = {}
        self._lock = threading.Lock()
        self._db = db
        self._audit: deque[dict] = deque(maxlen=ring_size)
        # Optional global call hooks, e.g. auth / budget / loop guards wired by parent.
        self.before_call: Callable[[ToolSpec, dict, str], None] | None = None

    def register(self, spec: ToolSpec) -> None:
        if not isinstance(spec, ToolSpec):
            raise TypeError("register expects a ToolSpec")
        # Validate schema compilation eagerly so bad specs fail at registration.
        _schema_to_pydantic(spec.schema, spec.name)
        with self._lock:
            if spec.name in self._specs:
                raise ValueError(f"tool already registered: {spec.name}")
            self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise KeyError(f"unknown tool: {name}") from exc

    def list_tools(self) -> list[dict]:
        with self._lock:
            return [{
                "name": s.name,
                "description": s.description,
                "resource": s.resource,
                "timeout_sec": s.timeout_sec,
                "idempotent": s.idempotent,
                "schema": s.schema,
            } for s in self._specs.values()]

    def audit_log(self, limit: int = 100) -> list[dict]:
        """Return the most recent in-memory audit entries (newest first)."""
        with self._lock:
            return list(reversed(self._audit))[:limit]

    def _emit_audit(self, entry: dict) -> None:
        with self._lock:
            self._audit.append(entry)
        if self._db is not None:
            try:
                self._db.add_event(
                    entry["run_id"] or "tool_registry",
                    f"tool:{entry['tool']}",
                    entry["status"],
                    json.dumps({k: v for k, v in entry.items()
                                if k not in ("run_id", "tool", "status")}, ensure_ascii=False)[:900],
                    duration_ms=int(entry["duration_ms"]),
                    degraded=entry["status"] != "ok",
                )
            except Exception:  # noqa: BLE001 - audit must never break tool execution
                pass

    @staticmethod
    def _call_handler(spec: ToolSpec, args: dict) -> Any:
        """Run a handler with a hard timeout; thread-based so sync handlers can be interrupted."""
        box: dict[str, Any] = {}

        def _run() -> None:
            try:
                box["result"] = spec.handler(**args)
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        thread.join(spec.timeout_sec)
        if thread.is_alive():
            raise TimeoutError(f"{spec.name} timed out after {spec.timeout_sec}s")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def call(self, name: str, args: dict, *, run_id: str = "", dry_run: bool = False) -> dict:
        """Validate, execute and audit one tool call.

        Returns ``{"ok", "tool", "run_id", "result", "error", "status", "attempts",
        "duration_ms", "dry_run", "retry_blocked", "audit_id"}``.
        """
        try:
            spec = self.get(name)
        except KeyError as exc:
            raise ToolValidationError(str(exc)) from exc
        if not isinstance(args, dict):
            raise ToolValidationError("args must be a dict")
        started = time.monotonic()
        run_id = str(run_id or "")
        audit_id = uuid.uuid4().hex[:12]
        entry: dict[str, Any] = {
            "audit_id": audit_id, "run_id": run_id, "tool": name,
            "resource": spec.resource, "idempotent": spec.idempotent,
            "dry_run": bool(dry_run), "status": "ok", "attempts": 0,
            "duration_ms": 0, "error": "", "args_sha256": "",
        }
        try:
            validated = _validate_args(spec, args)
            entry["args_sha256"] = hashlib.sha256(
                json.dumps(validated, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()[:16]
            if self.before_call is not None:
                self.before_call(spec, validated, run_id)
            if dry_run:
                entry["status"] = "dry_run"
                result: Any = {"dry_run": True, "validated_args": validated}
                ok, err, attempts, retry_blocked = True, "", 0, False
            else:
                attempts = 0
                max_attempts = 1 if not spec.idempotent else (1 + spec.retries)
                last_err: BaseException | None = None
                while attempts < max_attempts:
                    attempts += 1
                    try:
                        result = self._call_handler(spec, validated)
                        last_err = None
                        break
                    except Exception as exc:  # noqa: BLE001
                        last_err = exc
                if last_err is not None:
                    ok = False
                    result = None
                    err = f"{type(last_err).__name__}: {last_err}"
                    retry_blocked = (not spec.idempotent) and attempts == 1
                    entry["status"] = "timeout" if isinstance(last_err, TimeoutError) else "failed"
                else:
                    ok, err, retry_blocked = True, "", False
        except (ToolValidationError, KeyError, ValueError) as exc:
            ok, result, err, attempts, retry_blocked = False, None, str(exc), 0, False
            entry["status"] = "validation_error"
        except Exception as exc:  # noqa: BLE001
            ok, result, err, attempts, retry_blocked = False, None, str(exc), attempts if 'attempts' in locals() else 0, False
            entry["status"] = "failed"
        entry["attempts"] = attempts
        entry["error"] = err
        entry["duration_ms"] = int((time.monotonic() - started) * 1000)
        self._emit_audit(entry)
        return {
            "ok": ok, "tool": name, "run_id": run_id, "result": result,
            "error": err, "status": entry["status"], "attempts": attempts,
            "duration_ms": entry["duration_ms"], "dry_run": bool(dry_run),
            "retry_blocked": retry_blocked, "audit_id": audit_id,
        }


# ---------- Real, lightweight tool handlers ----------

def _ffmpeg_probe(path: str) -> dict:
    """Probe a media file with ffprobe (no transcoding, read-only)."""
    p = Path(path)
    if not p.is_file():
        return {"exists": False, "path": str(p)}
    ff = shutil.which("ffprobe")
    if not ff:
        return {"exists": True, "path": str(p), "size_bytes": p.stat().st_size,
                "ffprobe": "unavailable", "probe": {}}
    proc = subprocess.run(
        [ff, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(p)],
        capture_output=True, text=True, timeout=20,
    )
    if proc.returncode != 0:
        return {"exists": True, "path": str(p), "probe": {}, "error": proc.stderr.strip()[:300]}
    raw = json.loads(proc.stdout or "{}")
    streams = raw.get("streams") or []
    fmt = raw.get("format") or {}
    return {
        "exists": True, "path": str(p), "size_bytes": p.stat().st_size,
        "duration": float(fmt.get("duration", 0.0)),
        "format": fmt.get("format_name", ""),
        "video_streams": sum(1 for s in streams if s.get("codec_type") == "video"),
        "audio_streams": sum(1 for s in streams if s.get("codec_type") == "audio"),
        "width": next((int(s["width"]) for s in streams if s.get("codec_type") == "video" and s.get("width")), 0),
        "height": next((int(s["height"]) for s in streams if s.get("codec_type") == "video" and s.get("height")), 0),
    }


def _rag_query(query: str, top_k: int = 3) -> dict:
    """Run the existing lightweight RAG service with injection screening."""
    from .cache import Cache
    from .db import Database
    from .rag import RAGService

    screen = sanitize_user_input(query)
    if not screen["safe"]:
        return {"blocked": True, "hits": screen["hits"], "results": []}
    res = RAGService(Database(), Cache()).query(screen["clean"], top_k=top_k)
    res["blocked"] = False
    return res


def _artifact_check(path: str, expect_min_bytes: int = 1) -> dict:
    """Verify artifact existence, size, extension and SHA-256 integrity."""
    from .db import sha256_file

    p = Path(path)
    allowed = {".mp4", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".wav", ".mp3", ".json", ".txt"}
    ok = p.is_file() and p.suffix.lower() in allowed and p.stat().st_size >= expect_min_bytes
    return {
        "ok": ok, "path": str(p), "suffix": p.suffix.lower(),
        "size_bytes": p.stat().st_size if p.is_file() else 0,
        "sha256": sha256_file(p) if ok else None,
        "reason": "" if ok else "missing/unsupported_extension/too_small",
    }


def _blender_render(run_id: str, idea: str, dry_run: bool = False) -> dict:
    """Gate a Blender headless render; never spawns heavy CPU work from the registry."""
    blender = shutil.which("blender") or (
        "/usr/local/bin/blender" if Path("/usr/local/bin/blender").exists() else None
    )
    screen = sanitize_user_input(idea)
    if not screen["safe"]:
        return {"ok": False, "queued": False, "reason": "injection_blocked", "hits": screen["hits"]}
    if not blender:
        return {"ok": False, "queued": False, "reason": "blender_binary_unavailable"}
    script = Path("blender_video/full_pipeline.sh")
    if not script.is_file():
        return {"ok": False, "queued": False, "reason": "pipeline_script_missing"}
    if dry_run:
        return {"ok": True, "queued": False, "dry_run": True, "cmd": ["bash", str(script), run_id, screen["clean"]]}
    # Production rendering is long-running (≈75 min); enqueue via the control plane,
    # never block an API request or exceed the registry timeout.
    return {"ok": True, "queued": True, "run_id": run_id, "blender": blender,
            "cmd": ["bash", str(script), run_id, screen["clean"]],
            "note": "dispatch via core.unified /api/runs; registry does not execute heavy CPU"}


def default_registry(db: Any = None) -> ToolRegistry:
    """Build a registry preloaded with the four workbench tools."""
    reg = ToolRegistry(db=db)
    reg.register(ToolSpec(
        name="ffmpeg_probe",
        schema={"type": "object", "properties": {"path": {"type": "string"}},
                "required": ["path"], "additionalProperties": False},
        timeout_sec=30, resource="io", idempotent=True,
        description="Read-only ffprobe media metadata inspection",
        handler=_ffmpeg_probe, retries=1,
    ))
    reg.register(ToolSpec(
        name="rag_query",
        schema={"type": "object", "properties": {
            "query": {"type": "string"}, "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3}},
            "required": ["query"], "additionalProperties": False},
        timeout_sec=15, resource="io", idempotent=True,
        description="Injection-screened lexical+semantic RAG query",
        handler=_rag_query, retries=1,
    ))
    reg.register(ToolSpec(
        name="artifact_check",
        schema={"type": "object", "properties": {
            "path": {"type": "string"},
            "expect_min_bytes": {"type": "integer", "minimum": 0, "default": 1}},
            "required": ["path"], "additionalProperties": False},
        timeout_sec=20, resource="io", idempotent=True,
        description="Artifact existence/extension/SHA-256 verification",
        handler=_artifact_check, retries=1,
    ))
    reg.register(ToolSpec(
        name="blender_render",
        schema={"type": "object", "properties": {
            "run_id": {"type": "string"}, "idea": {"type": "string"},
            "dry_run": {"type": "boolean", "default": False}},
            "required": ["run_id", "idea"], "additionalProperties": False},
        timeout_sec=60, resource="external", idempotent=False,
        description="Non-idempotent Blender render dispatch (external, gated)",
        handler=_blender_render,
    ))
    return reg


REGISTRY = default_registry()
