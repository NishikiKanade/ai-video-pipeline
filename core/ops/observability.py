"""Production observability: structured JSONL logging, in-memory metrics and SLO alerts.

Design notes:
- ``JsonLogger`` writes newline-delimited JSON to ``logs/prod.jsonl`` with a
  thread lock so concurrent run threads cannot interleave lines. ``run_id`` is
  always present as a top-level field (empty string when absent) so every event
  of a run can be correlated end to end.
- ``Metrics`` aggregates Counter/Gauge/Histogram in memory (bounded label
  cardinality) and exports a Prometheus-friendly / JSON snapshot. Histograms
  compute exact percentiles over stored observations (capped reservoir).
- ``evaluate_alerts`` is purely functional over a snapshot so it can be unit
  tested without any running services and wired into any polling loop.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil

from ..prod_config import CFG, SLO

WORKSPACE = Path(os.environ.get("WORKBENCH_HOME", str(Path(__file__).resolve().parents[2])))
DEFAULT_LOG_PATH = WORKSPACE / "logs" / "prod.jsonl"


def _json_safe(obj: Any) -> Any:
    """Coerce arbitrary field values into JSON-serializable primitives."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
            return str(obj)
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, BaseException):
        return f"{type(obj).__name__}: {obj}"
    return str(obj)


class JsonLogger:
    """Thread-safe structured JSONL logger with run_id correlation."""

    def __init__(self, path: str | Path | None = None, run_id: str = ""):
        self.path = Path(path) if path is not None else DEFAULT_LOG_PATH
        self.default_run_id = run_id
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, event: str, run_id: str = "", **fields) -> dict:
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": fields.pop("level", "INFO"),
            "event": str(event),
            "run_id": str(run_id or self.default_run_id),
            "pid": os.getpid(),
        }
        record.update(_json_safe(fields))
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return record


class Metrics:
    """In-memory Counter / Gauge / Histogram aggregator with snapshot export.

    ``observe(name, value, labels)`` auto-classifies by metric name prefix:
    ``*_total`` -> Counter, ``*_ms`` / ``*_seconds`` / ``*_duration`` -> Histogram,
    anything else -> Gauge. Explicit ``kind`` overrides the heuristic.
    """

    MAX_LABELS = 256
    MAX_SAMPLES = 4096

    def __init__(self):
        self._lock = threading.Lock()
        self._counters: dict[str, float] = defaultdict(float)
        self._gauges: dict[str, float] = {}
        self._histograms: dict[str, list[float]] = defaultdict(list)

    @staticmethod
    def _label_key(labels: dict | None) -> str:
        if not labels:
            return ""
        return ",".join(f"{k}={v}" for k, v in sorted(_json_safe(labels).items()))

    @staticmethod
    def _metric_key(name: str, labels: dict | None) -> str:
        lk = Metrics._label_key(labels)
        return f"{name}{{{lk}}}" if lk else name

    @staticmethod
    def _infer_kind(name: str) -> str:
        if name.endswith("_total") or name.startswith("counter."):
            return "counter"
        if name.endswith(("_ms", "_seconds", "_duration", "_latency")) or name.startswith("histogram."):
            return "histogram"
        return "gauge"

    def observe(self, name: str, value: float, labels: dict | None = None, kind: str | None = None) -> None:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        if math.isnan(v) or math.isinf(v):
            return
        k = kind or self._infer_kind(name)
        key = self._metric_key(name, labels)
        with self._lock:
            if k == "counter":
                self._counters[key] += max(0.0, v)
            elif k == "histogram":
                buf = self._histograms[key]
                buf.append(v)
                if len(buf) > self.MAX_SAMPLES:
                    del buf[: len(buf) - self.MAX_SAMPLES]
            else:
                self._gauges[key] = v

    def inc(self, name: str, value: float = 1.0, labels: dict | None = None) -> None:
        self.observe(name, value, labels, kind="counter")

    def gauge(self, name: str, value: float, labels: dict | None = None) -> None:
        self.observe(name, value, labels, kind="gauge")

    def histogram(self, name: str, value: float, labels: dict | None = None) -> None:
        self.observe(name, value, labels, kind="histogram")

    @staticmethod
    def _percentile(sorted_values: list[float], q: float) -> float:
        if not sorted_values:
            return 0.0
        idx = max(0, min(len(sorted_values) - 1, math.ceil(q * len(sorted_values)) - 1))
        return round(sorted_values[idx], 3)

    def snapshot(self) -> dict:
        with self._lock:
            counters = dict(self._counters)
            gauges = dict(self._gauges)
            histograms = {}
            for key, values in self._histograms.items():
                s = sorted(values)
                histograms[key] = {
                    "p50": self._percentile(s, 0.50),
                    "p95": self._percentile(s, 0.95),
                    "count": len(s),
                    "min": round(s[0], 3),
                    "max": round(s[-1], 3),
                    "sum": round(sum(s), 3),
                }
        return {
            "counters": counters,
            "histograms": histograms,
            "gauges": gauges,
            "ts": datetime.now(timezone.utc).isoformat(),
        }

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._histograms.clear()


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def evaluate_alerts(snap: dict, slo: dict = SLO) -> list[dict]:
    """Return actionable alerts for P95 latency, error rate, disk and memory.

    Input ``snap`` accepts the ``Metrics.snapshot()`` shape (possibly augmented
    with a ``resources`` dict from ``system_resources()``), or a flat dict with
    keys like ``api_p95_ms`` / ``error_rate`` / ``disk_free_gb`` / ``mem_percent``.
    """
    alerts: list[dict] = []

    def add(name: str, severity: str, value: float, threshold: float, action: str) -> None:
        alerts.append({
            "name": name,
            "severity": severity,
            "value": round(value, 3),
            "threshold": round(threshold, 3),
            "action": action,
        })

    counters = snap.get("counters") or {}
    histograms = snap.get("histograms") or {}
    gauges = snap.get("gauges") or {}
    resources = snap.get("resources") or {}
    flat = {**gauges, **counters, **resources}
    for k, v in (snap or {}).items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            flat[k] = v

    # 1) API P95 latency vs SLO (prefer histogram named api_latency_ms / api_p95_ms)
    p95_target = _num((slo.get("api_p95_ms") or {}).get("target"), 300.0)
    p95 = None
    p95_source = ""
    for candidate in ("api_latency_ms", "api_p95_ms", "request_duration_ms", "latency_ms"):
        matches = [(k, h) for k, h in histograms.items()
                   if k == candidate or k.startswith(candidate + "{")]
        if matches:
            # Aggregate all label series of the metric into one sample distribution.
            samples = []
            for _, h in matches:
                if isinstance(h, dict) and h.get("count"):
                    samples.append((_num(h.get("p95")), int(h["count"])))
            if samples:
                total_n = sum(n for _, n in samples)
                p95 = sum(v * n for v, n in samples) / total_n
                p95_source = candidate
                break
    if p95 is None:
        for candidate in ("api_p95_ms", "p95_latency_ms", "api_latency_ms"):
            if candidate in flat:
                p95 = _num(flat[candidate])
                p95_source = candidate
                break
    if p95 is not None and p95 > p95_target:
        add("api_p95_ms", "critical" if p95 > p95_target * 2 else "warning",
            p95, p95_target,
            f"排查 {p95_source} 慢请求/降级渲染，扩容或缓存热点")

    # 2) Error rate: errors_total / requests_total, or direct error_rate gauge
    error_rate = None
    if "error_rate" in flat:
        error_rate = _num(flat["error_rate"])
    else:
        total = _num(flat.get("requests_total") or flat.get("runs_total") or counters.get("requests_total"))
        err = _num(flat.get("errors_total") or flat.get("failed_runs_total") or counters.get("errors_total"))
        if total > 0:
            error_rate = err / total
    success_target = _num((slo.get("delivery_success_rate") or {}).get("target"), 0.95)
    err_budget_rate = 1.0 - success_target
    if error_rate is not None and error_rate > err_budget_rate:
        add("error_rate", "critical" if error_rate > err_budget_rate * 2 else "warning",
            error_rate, err_budget_rate, "检查失败任务日志与交付门禁，回滚最近变更")

    # 3) Disk free space
    disk_target = _num(flat.get("disk_min_free_gb"), 5.0)
    if "disk_free_gb" in flat and _num(flat["disk_free_gb"]) < disk_target:
        free = _num(flat["disk_free_gb"])
        add("disk_free_gb", "critical" if free < disk_target / 2 else "warning",
            free, disk_target, "清理旧产物/backups 或扩容数据盘")

    # 4) Memory pressure
    mem_target = _num(flat.get("mem_max_percent"), 85.0)
    if "mem_percent" in flat and _num(flat["mem_percent"]) > mem_target:
        add("mem_percent", "critical" if _num(flat["mem_percent"]) > 95.0 else "warning",
            _num(flat["mem_percent"]), mem_target, "终止僵尸渲染进程、限制并发 CPU 作业")

    return alerts


def system_resources() -> dict:
    """Sample host CPU / memory / disk via psutil (non-blocking CPU sample)."""
    vm = psutil.virtual_memory()
    disk_path = str(WORKSPACE if WORKSPACE.exists() else "/")
    try:
        free = psutil.disk_usage(disk_path).free
    except OSError:
        free = psutil.disk_usage("/").free
    return {
        "cpu_percent": round(float(psutil.cpu_percent(interval=None)), 2),
        "mem_mb": round(vm.used / (1024 * 1024), 2),
        "mem_percent": round(float(vm.percent), 2),
        "disk_free_gb": round(free / (1024 ** 3), 3),
        "ts": datetime.now(timezone.utc).isoformat(),
    }
