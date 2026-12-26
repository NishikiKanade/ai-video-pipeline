"""Prompt pre-enhancement and tool context configuration."""
from __future__ import annotations

from typing import Any

from .memory import MemoryStore

TOOL_CONTEXTS: dict[str, dict[str, Any]] = {
    "script": {"tools": ["schema_validator"], "max_tokens": 1200, "schema": "script.v1"},
    "render": {"tools": ["blender_previs", "ffmpeg_mux"], "max_tokens": 400, "schema": "render.v1"},
    "rag": {"tools": ["multirecall", "rerank"], "max_tokens": 800, "schema": "rag.v1"},
}


def build_prompt(idea: str, node: str, memory: MemoryStore | None = None,
                 scope: str = "global", rag_context: str = "") -> dict[str, Any]:
    """Prefix style anchors, constants, feedback memory and tool context before the user idea."""
    anchor = (
        "【画布常量】540x960 / 12fps / 安全区 8% / 风格锚固定\n"
        "【流程铁律】AI 只产出符合 schema 的 spec.json；流程控制权在代码；时长由真实音频反推。\n"
    )
    feedback = "\n".join(f"- {m}" for m in memory.recall(scope, 5)) if memory else ""
    prefixed = anchor
    if feedback:
        prefixed += f"【用户长期反馈】\n{feedback}\n"
    if rag_context:
        prefixed += f"【知识库参考】\n{rag_context}\n"
    prefixed += f"【创意】{idea}\n"
    return {"node": node, "prompt": prefixed, "tool_context": TOOL_CONTEXTS.get(node, {})}
