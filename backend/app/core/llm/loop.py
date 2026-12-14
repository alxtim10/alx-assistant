from __future__ import annotations

import copy
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.core.confirmations.service import create_pending
from app.core.llm.client import (
    LLMClient,
    LLMMessage,
    LLMUsage,
    ToolCall,
    ToolCallResult,
    ToolSpec,
)
from app.core.registry import Module, Reply, ToolContext, ToolResult, collect_tools, find_tool

log = logging.getLogger(__name__)

FALLBACK_TEXT = "Maaf, aku belum bisa menyelesaikan itu. Coba lagi ya."


@dataclass
class LoopResult:
    text: str
    trace: list[dict[str, Any]] = field(default_factory=list)  # untuk tool_payload
    cards: list[Reply] = field(default_factory=list)  # card dari tool, dikirim apa adanya
    usage: LLMUsage | None = None


def _add_opt(a: int | None, b: int | None) -> int | None:
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


def _merge_usage(acc: LLMUsage | None, step: LLMUsage | None) -> LLMUsage | None:
    if step is None:
        return acc
    if acc is None:
        return LLMUsage(
            model=step.model,
            input_tokens=step.input_tokens,
            output_tokens=step.output_tokens,
            thinking_tokens=step.thinking_tokens,
            latency_ms=step.latency_ms,
        )
    return LLMUsage(
        model=step.model or acc.model,
        input_tokens=_add_opt(acc.input_tokens, step.input_tokens),
        output_tokens=_add_opt(acc.output_tokens, step.output_tokens),
        thinking_tokens=_add_opt(acc.thinking_tokens, step.thinking_tokens),
        latency_ms=_add_opt(acc.latency_ms, step.latency_ms),
    )


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Ganti $ref/$defs dengan isinya supaya schema tool sederhana dan diterima semua provider."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].rsplit("/", 1)[-1]
                merged = {**copy.deepcopy(defs[name]), **{k: v for k, v in node.items() if k != "$ref"}}
                return walk(merged)
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def tool_specs(modules: list[Module]) -> list[ToolSpec]:
    return [
        ToolSpec(t.name, t.description, inline_refs(t.args.model_json_schema()))
        for t in collect_tools(modules)
    ]


async def _run_tool(
    modules: list[Module], call: ToolCall, ctx: ToolContext | None
) -> tuple[dict[str, Any], ToolResult | None]:
    tool = find_tool(modules, call.name)
    if tool is None:
        return {"ok": False, "error": f"unknown tool: {call.name}"}, None
    try:
        args = tool.args.model_validate(call.args)
    except ValidationError as exc:
        # Dikembalikan ke LLM supaya diperbaiki di putaran berikutnya
        return {
            "ok": False,
            "error": "invalid arguments",
            "details": exc.errors(include_url=False, include_context=False, include_input=False),
        }, None
    try:
        result: ToolResult = await tool.handler(args, ctx)
    except Exception as exc:  # noqa: BLE001
        log.exception("tool %s gagal", call.name)
        if ctx is not None:
            await ctx.session.rollback()
        return {"ok": False, "error": f"tool failed: {exc}"}, None
    if tool.destructive and result.ok and result.pending is None:
        if ctx is not None:
            await ctx.session.rollback()
        return {"ok": False, "error": "destructive tool must return a pending confirmation"}, None
    if result.ok and result.pending is not None:
        if ctx is None:
            return {"ok": False, "error": "confirmation requires ToolContext"}, None
        pending_row, card = await create_pending(ctx.session, result.pending, ctx.now)
        await ctx.session.commit()
        result.card = card
        result.terminal = True
        data = dict(result.data) if isinstance(result.data, dict) else {"value": result.data}
        data["pending_action_id"] = pending_row.id.hex
        result.data = data
        if not result.message:
            result.message = card.text
    return {"ok": result.ok, "data": result.data, "message": result.message}, result


async def run_llm_loop(
    llm: LLMClient,
    system: str,
    history: list[LLMMessage],
    modules: list[Module],
    max_rounds: int = 5,
    ctx: ToolContext | None = None,
    unloaded_tool_names: set[str] | None = None,
) -> LoopResult:
    """Loop maksimal `max_rounds` putaran; balasan teks tanpa tool call mengakhiri loop.
    Kalau semua tool dalam satu putaran 'terminal' dan sukses, loop berhenti (hemat satu
    panggilan LLM) dan card dari tool-lah balasannya. Menaikkan LLMError kalau LLM gagal."""
    specs = tool_specs(modules)
    messages = list(history)
    trace: list[dict[str, Any]] = []
    cards: list[Reply] = []
    usage: LLMUsage | None = None
    t0 = time.perf_counter()

    def _final_usage() -> LLMUsage:
        total_ms = int((time.perf_counter() - t0) * 1000)
        if usage is None:
            return LLMUsage(latency_ms=total_ms)
        return LLMUsage(
            model=usage.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            thinking_tokens=usage.thinking_tokens,
            latency_ms=usage.latency_ms if usage.latency_ms is not None else total_ms,
        )

    for _ in range(max_rounds):
        resp = await llm.generate(system, messages, specs)
        usage = _merge_usage(usage, resp.usage)
        if not resp.tool_calls:
            return LoopResult(
                text=resp.text or ("" if cards else FALLBACK_TEXT),
                trace=trace,
                cards=cards,
                usage=_final_usage(),
            )

        messages.append(resp.message)
        results: list[ToolCallResult] = []
        outcomes: list[ToolResult | None] = []
        for call in resp.tool_calls:
            out, res = await _run_tool(modules, call, ctx)
            trace.append({"tool": call.name, "args": call.args, "result": out})
            results.append(ToolCallResult(name=call.name, response=out))
            outcomes.append(res)
            if res is not None and res.ok and res.card is not None:
                cards.append(res.card)
            if res is not None and res.ok and res.extra_cards:
                cards.extend(res.extra_cards)
        if all(r is not None and r.ok and r.terminal and r.card is not None for r in outcomes):
            return LoopResult(text="", trace=trace, cards=cards, usage=_final_usage())
        if unloaded_tool_names and any(call.name in unloaded_tool_names for call in resp.tool_calls):
            return LoopResult(text="", trace=trace, cards=cards, usage=_final_usage())
        messages.append(LLMMessage(role="tool", tool_results=results))

    return LoopResult(
        text="" if cards else FALLBACK_TEXT,
        trace=trace,
        cards=cards,
        usage=_final_usage(),
    )
