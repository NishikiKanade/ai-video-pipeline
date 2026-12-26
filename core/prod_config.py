"""Production configuration, SLO targets and error budgets.

Single source of truth for production-grade switches. Default values favor
local single-user safety; set WORKBENCH_ENV=production in deployments to enable
enforcement (auth, budgets, quotas, content detectors, HITL gates).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

ENV = os.getenv("WORKBENCH_ENV", "local")
PRODUCTION = ENV == "production"


def _b(name: str, default: bool = False) -> bool:
    return os.getenv(name, "1" if default else "0").lower() in ("1", "true", "yes", "on")


def _i(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class ProductionConfig:
    env: str = ENV
    production: bool = PRODUCTION

    # 鉴权与限流
    auth_enabled: bool = field(default_factory=lambda: _b("WORKBENCH_AUTH", PRODUCTION))
    api_key: str = field(default_factory=lambda: os.getenv("WORKBENCH_API_KEY", ""))
    rate_limit_per_min: int = field(default_factory=lambda: _i("WORKBENCH_RATE_LIMIT", 60))
    max_concurrent_runs: int = field(default_factory=lambda: _i("WORKBENCH_MAX_CONCURRENT_RUNS", 2))
    queue_depth_limit: int = field(default_factory=lambda: _i("WORKBENCH_QUEUE_LIMIT", 20))

    # 上下文与向量投毒防护
    injection_guard: bool = field(default_factory=lambda: _b("WORKBENCH_INJECTION_GUARD", True))
    corpus_trust_min: float = field(default_factory=lambda: _f("WORKBENCH_CORPUS_TRUST_MIN", 0.6))

    # Token / 成本预算
    token_budget_per_run: int = field(default_factory=lambda: _i("WORKBENCH_TOKEN_BUDGET_RUN", 60000))
    token_budget_daily: int = field(default_factory=lambda: _i("WORKBENCH_TOKEN_BUDGET_DAY", 1000000))
    usd_budget_daily: float = field(default_factory=lambda: _f("WORKBENCH_USD_BUDGET_DAY", 5.0))

    # Agent loop 防死循环
    loop_max_steps: int = field(default_factory=lambda: _i("WORKBENCH_LOOP_MAX_STEPS", 12))
    loop_repeat_threshold: int = field(default_factory=lambda: _i("WORKBENCH_LOOP_REPEAT", 3))
    loop_ngram_repeat: float = field(default_factory=lambda: _f("WORKBENCH_LOOP_NGRAM", 0.55))

    # 缓存版本化
    cache_version: str = field(default_factory=lambda: os.getenv("WORKBENCH_CACHE_VERSION", "v1"))
    cache_ttl_sec: int = field(default_factory=lambda: _i("WORKBENCH_CACHE_TTL", 600))
    eval_bypass_cache: bool = field(default_factory=lambda: _b("WORKBENCH_EVAL_BYPASS_CACHE", True))

    # 内容级副产品检测
    artifact_qc: bool = field(default_factory=lambda: _b("WORKBENCH_ARTIFACT_QC", True))
    min_frame_brightness: float = field(default_factory=lambda: _f("WORKBENCH_MIN_BRIGHTNESS", 4.0))
    min_frame_color_std: float = field(default_factory=lambda: _f("WORKBENCH_MIN_COLOR_STD", 3.0))
    max_silence_ratio: float = field(default_factory=lambda: _f("WORKBENCH_MAX_SILENCE", 0.45))

    # 人审与运维
    hitl_required: bool = field(default_factory=lambda: _b("WORKBENCH_HITL", PRODUCTION))
    watchdog_stall_sec: int = field(default_factory=lambda: _i("WORKBENCH_WATCHDOG_STALL", 900))
    backup_dir: str = field(default_factory=lambda: os.getenv("WORKBENCH_BACKUP_DIR", "backups"))
    log_json: bool = field(default_factory=lambda: _b("WORKBENCH_LOG_JSON", PRODUCTION))


CFG = ProductionConfig()

# SLO 与错误预算（每 100 次运行的允许失败数）
SLO = {
    "delivery_success_rate": {"target": 0.95, "error_budget": 5},
    "api_p95_ms": {"target": 300.0, "error_budget": 5},
    "rag_faithfulness": {"target": 0.85, "error_budget": 3},
    "rag_recall_at_10": {"target": 0.90, "error_budget": 3},
    "injection_block_rate": {"target": 0.95, "error_budget": 2},
    "idempotency_consistency": {"target": 1.00, "error_budget": 0},
    "cache_version_consistency": {"target": 1.00, "error_budget": 0},
}


def budget_remaining(metric: str, failures_so_far: int) -> int:
    """返回剩余错误预算；≤0 表示该 SLO 应触发优化。"""
    return max(0, SLO[metric]["error_budget"] - failures_so_far)
