from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.core.llm.client import (
    LLMClient,
    LLMMessage,
    ToolCall,
    ToolCallResult,
    ToolSpec,
)
from app.core.registry import Module, ToolResult, collect_tools, find_tool

log = logging.getLogger(__name__)

FALLBACK_TEXT = "Maaf, aku belum bisa menyelesaikan itu. Coba lagi ya."


@dataclass
class LoopResult:
    text: str
    trace: list[dict[str, Any]] = field(default_factory=list)  # untuk tool_payload


def tool_specs(modules: list[Module]) -> list[ToolSpec]:
    return [
        ToolSpec(t.name, t.description, t.args.model_json_schema())
        for t in collect_tools(modules)
    ]


async def _run_tool(modules: list[Module], call: ToolCall) -> dict[str, Any]:
    tool = find_tool(modules, call.name)
    if tool is None:
        return {"ok": False, "error": f"unknown tool: {call.name}"}
    try:
        args = tool.args.model_validate(call.args)
    except ValidationError as exc:
        # Dikembalikan ke LLM supaya diperbaiki di putaran berikutnya
        return {"ok": False, "error": "invalid arguments", "details": exc.errors(include_url=False, include_context=False)}
    if tool.destructive:
        # pending_actions + tombol baru ada di M2; sampai itu ada, tolak.
        return {"ok": False, "error": "destructive tools need confirmation, not available yet"}
    try:
        result: ToolResult = await tool.handler(args)
    except Exception as exc:  # noqa: BLE001
        log.exception("tool %s gagal", call.name)
        return {"ok": False, "error": f"tool failed: {exc}"}
    return {"ok": result.ok, "data": result.data, "message": result.message}


async def run_llm_loop(
    llm: LLMClient,
    system: str,
    history: list[LLMMessage],
    modules: list[Module],
    max_rounds: int = 5,
) -> LoopResult:
    """Loop maksimal `max_rounds` putaran; balasan teks tanpa tool call mengakhiri loop.
    Menaikkan LLMError kalau pemanggilan LLM gagal."""
    specs = tool_specs(modules)
    messages = list(history)
    trace: list[dict[str, Any]] = []

    for _ in range(max_rounds):
        resp = await llm.generate(system, messages, specs)
        if not resp.tool_calls:
            return LoopResult(text=resp.text or FALLBACK_TEXT, trace=trace)

        messages.append(resp.message)
        results: list[ToolCallResult] = []
        for call in resp.tool_calls:
            out = await _run_tool(modules, call)
            trace.append({"tool": call.name, "args": call.args, "result": out})
            results.append(ToolCallResult(name=call.name, response=out))
        messages.append(LLMMessage(role="tool", tool_results=results))

    return LoopResult(text=FALLBACK_TEXT, trace=trace)
