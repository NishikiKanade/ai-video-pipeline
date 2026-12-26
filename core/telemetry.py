"""OpenTelemetry tracing bootstrap and run-scoped span helpers."""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

_CONFIGURED = False


def setup_tracing(service_name: str | None = None) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    name = service_name or os.getenv("OTEL_SERVICE_NAME", "video-workbench")
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318").rstrip("/")
    provider = TracerProvider(resource=Resource.create({"service.name": name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces")))
    trace.set_tracer_provider(provider)
    _CONFIGURED = True


@contextmanager
def span(name: str, attrs: dict[str, Any] | None = None) -> Iterator[Any]:
    setup_tracing()
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span(name) as s:
        for k, v in (attrs or {}).items():
            s.set_attribute(k, str(v) if isinstance(v, (dict, list)) else v)
        yield s


def current_trace_id() -> str:
    return f"{trace.get_current_span().get_span_context().trace_id:032x}"
