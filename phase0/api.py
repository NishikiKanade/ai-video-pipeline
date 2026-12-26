"""Phase 0 minimal API: Blender render job with OpenTelemetry tracing."""
import os
import subprocess
import uuid
from pathlib import Path

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic import BaseModel

SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "video-workbench-phase0")
OTEL_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
WORKSPACE = Path(os.environ.get("WORKBENCH_HOME", str(Path.home() / "work/ai-video-workbench")))
OUT_DIR = WORKSPACE / "phase0/out"
OUT_DIR.mkdir(parents=True, exist_ok=True)

provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{OTEL_ENDPOINT}/v1/traces")))
trace.set_tracer_provider(provider)
tracer = trace.get_tracer(__name__)

app = FastAPI(title="AI Video Workbench Phase 0")


class RenderRequest(BaseModel):
    visual: str = "夏日祭灯笼街"
    shot_type: str = "全景"
    characters: int = 1
    lighting: str = "暖色灯笼光"
    engine: str = "BLENDER_WORKBENCH"


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.post("/render")
def render(req: RenderRequest):
    run_id = uuid.uuid4().hex[:12]
    with tracer.start_as_current_span("render.run", attributes={"run_id": run_id, "engine": req.engine}) as span:
        spec = {
            "id": run_id,
            "visual": req.visual,
            "shot_type": req.shot_type,
            "characters": req.characters,
            "lighting": req.lighting,
        }
        spec_path = OUT_DIR / f"{run_id}.json"
        out_path = OUT_DIR / f"{run_id}.png"
        spec_path.write_text(__import__("json").dumps(spec, ensure_ascii=False), encoding="utf-8")
        with tracer.start_as_current_span("blender.previs"):
            cmd = [
                "blender", "-b", "--python",
                str(WORKSPACE / "cloudflow/blender_previs.py"),
                "--", str(spec_path), str(out_path),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, "RENDER_ENGINE": req.engine})
        if proc.returncode != 0 or not out_path.exists():
            span.set_attribute("render.failed", True)
            return {"run_id": run_id, "status": "failed", "stderr": proc.stderr[-1000:]}
        span.set_attribute("artifact.path", str(out_path))
        return {"run_id": run_id, "status": "ok", "artifact": str(out_path), "trace_id": f"{trace.get_current_span().get_span_context().trace_id:032x}"}
