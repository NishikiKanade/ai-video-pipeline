"""Production integration layer: wires security, ops and QC into the FastAPI app.

All imports are optional so partial deployments degrade gracefully rather than
crashing the control plane. Toggle with WORKBENCH_ENV=production (see prod_config).
"""
from __future__ import annotations

import json
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .prod_config import CFG, SLO


def install(app: FastAPI) -> dict[str, Any]:
    """Install production middleware, state and endpoints. Returns status map."""
    status: dict[str, Any] = {}
    state = app.state

    # ---- 1. 安全层 ----
    try:
        from .security import AuthGuard  # type: ignore
        from .security import injection as injection_mod  # type: ignore
        from .security import sanitize_user_input  # type: ignore
        from .security.budget import TokenBudget  # type: ignore
        from .security.loops import LoopGuard  # type: ignore
        state.auth = AuthGuard(CFG)
        state.injection = injection_mod
        state.token_budget = TokenBudget(CFG)
        state.loop_guard = LoopGuard(CFG)
        status["security"] = "ok"
    except Exception as exc:
        status["security"] = f"unavailable: {exc}"

    # ---- 2. 运维层 ----
    try:
        from .ops import (ApprovalGate, FrameWatchdog, JsonLogger, Metrics,  # type: ignore
                          ResourceGate, StateMachine, VersionedCache,
                          evaluate_alerts, system_resources)
        state.logger = JsonLogger()
        state.metrics = Metrics()
        state.cache_v = VersionedCache(CFG.cache_version)
        state.approval = ApprovalGate()
        state.resource_gate = ResourceGate()
        status["ops"] = "ok"
    except Exception as exc:
        status["ops"] = f"unavailable: {exc}"

    # ---- 3. 内容级副产品检测 ----
    try:
        from . import artifact_qc  # type: ignore
        state.artifact_qc = artifact_qc
        status["artifact_qc"] = "ok"
    except Exception as exc:
        status["artifact_qc"] = f"unavailable: {exc}"

    # ---- 中间件：鉴权 / 限流 / 注入检测 / 指标 ----
    @app.middleware("http")
    async def production_guard(request: Request, call_next):
        t0 = time.time()
        path = request.url.path
        # 健康探针与 UI 静态页面豁免
        exempt = path in ("/health", "/", "/docs", "/openapi.json", "/legacy-ui", "/prod/status")
        auth = getattr(state, "auth", None)
        if auth and CFG.auth_enabled and not exempt:
            key = request.headers.get("X-API-Key") or request.headers.get("Authorization", "").removeprefix("Bearer ")
            if not auth.verify(key):
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
            scope = "read" if request.method == "GET" else ("admin" if path.startswith("/prod/") else "submit")
            if not auth.check_scope(key, scope):
                return JSONResponse({"detail": "insufficient scope"}, status_code=403)
            allowed, remaining = auth.rate_limit(key or "anon", CFG.rate_limit_per_min)
            if not allowed:
                return JSONResponse({"detail": "rate limit exceeded"}, status_code=429)

        # 注入检测：仅对用户创意文本字段
        inj = getattr(state, "injection", None)
        if inj and CFG.injection_guard and request.method == "POST" and path in ("/api/runs", "/render"):
            try:
                body = await request.json()
                text = body.get("idea") if isinstance(body, dict) else None
                if text:
                    res = inj.sanitize_user_input(text) if hasattr(inj, "sanitize_user_input") else {"safe": True}
                    if not res.get("safe", True):
                        return JSONResponse({"detail": "prompt injection blocked",
                                             "hits": res.get("hits", [])}, status_code=400)
            except Exception:
                pass  # 让 FastAPI 正常处理坏 JSON

        response = await call_next(request)
        dt_ms = (time.time() - t0) * 1000
        metrics = getattr(state, "metrics", None)
        if metrics:
            try:
                metrics.observe("http_latency_ms", dt_ms, {"path": path, "status": str(response.status_code)})
                metrics.observe("http_requests", 1, {"status": str(response.status_code)})
            except Exception:
                pass
        return response

    # ---- 生产状态端点 ----
    @app.get("/prod/status")
    def prod_status():
        out: dict[str, Any] = {"env": CFG.env, "production": CFG.production,
                               "modules": status, "slo": SLO}
        metrics = getattr(state, "metrics", None)
        if metrics:
            out["metrics"] = metrics.snapshot()
        try:
            from .ops import evaluate_alerts, system_resources  # type: ignore
            out["resources"] = system_resources()
            out["alerts"] = evaluate_alerts(out.get("metrics", {}), SLO)
        except Exception:
            pass
        return out

    @app.get("/prod/tools")
    def prod_tools():
        try:
            from .tool_registry import REGISTRY  # type: ignore
            return {"tools": REGISTRY.list_tools()}
        except Exception as exc:
            return {"tools": [], "note": str(exc)}

    @app.get("/prod/approvals")
    def prod_approvals(run_id: str = ""):
        gate = getattr(state, "approval", None)
        return gate.status(run_id) if gate else {"pending": [], "approved": [], "rejected": []}

    @app.post("/prod/approvals/{approval_id}/approve")
    def prod_approve(approval_id: str, by: str = "human"):
        gate = getattr(state, "approval", None)
        if not gate or not gate.approve(approval_id, by):
            raise HTTPException(404, "approval not found")
        return {"approval_id": approval_id, "status": "approved"}

    @app.post("/prod/approvals/{approval_id}/reject")
    def prod_reject(approval_id: str, reason: str = "rejected"):
        gate = getattr(state, "approval", None)
        if not gate or not gate.reject(approval_id, reason):
            raise HTTPException(404, "approval not found")
        return {"approval_id": approval_id, "status": "rejected"}

    @app.get("/prod/budget")
    def prod_budget():
        b = getattr(state, "token_budget", None)
        return b.stats() if b else {"note": "budget module unavailable"}

    @app.post("/prod/artifact-qc")
    def prod_artifact_qc(video_path: str, frames_dir: str = ""):
        qc = getattr(state, "artifact_qc", None)
        if not qc:
            raise HTTPException(503, "artifact_qc unavailable")
        return qc.full_audit(frames_dir or None, video_path)

    @app.post("/prod/cache/invalidate")
    def prod_cache_invalidate(namespace: str = ""):
        c = getattr(state, "cache_v", None)
        return {"cleared": c.invalidate(namespace or None)} if c else {"cleared": 0}

    return status
