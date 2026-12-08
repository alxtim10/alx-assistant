"""Tools Memory jangka panjang untuk LLM."""
from __future__ import annotations

import functools
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.contracts import Tool, ToolContext, ToolResult
from app.modules.memory import render
from app.modules.memory import service as svc


def _coerce_fact_id(v: Any) -> Any:
    if isinstance(v, str):
        m = re.fullmatch(r"#?f?(\d+)", v.strip().lower())
        if m:
            return int(m.group(1))
    return v


def _safe(fn):
    @functools.wraps(fn)
    async def wrapper(args, ctx: ToolContext) -> ToolResult:
        try:
            return await fn(args, ctx)
        except svc.MemoryError as exc:
            await ctx.session.rollback()
            return ToolResult(ok=False, message=str(exc))

    return wrapper


def _fact_data(f) -> dict[str, Any]:
    return {"id": f.id, "fact": f.fact}


# --------------------------------------------------------------------------- args


class RememberFactArgs(BaseModel):
    fact: str = Field(min_length=1, description="Fakta stabil tentang pengguna dalam 1 kalimat ringkas")


class UpdateFactArgs(BaseModel):
    fact_id: int = Field(description="ID angka fakta (#f1 -> 1)")
    fact: str = Field(min_length=1, description="Teks fakta terbaru")

    _id = field_validator("fact_id", mode="before")(_coerce_fact_id)


class ForgetFactArgs(BaseModel):
    fact_id: int | None = Field(None, description="ID angka fakta (#f1 -> 1)")
    query: str | None = Field(None, description="Kata kunci fakta jika fact_id tidak disebut")

    _id = field_validator("fact_id", mode="before")(_coerce_fact_id)

    @model_validator(mode="after")
    def _one_of(self) -> ForgetFactArgs:
        if self.fact_id is None and not (self.query and self.query.strip()):
            raise ValueError("isi SALAH SATU: fact_id atau query")
        return self


class ListFactsArgs(BaseModel):
    pass


# --------------------------------------------------------------------------- handlers


@_safe
async def remember_fact(args: RememberFactArgs, ctx: ToolContext) -> ToolResult:
    row, batch = await svc.remember_fact(
        ctx.session,
        fact=args.fact,
        now=ctx.now,
        source=ctx.source,
        source_message_id=ctx.message_id,
    )
    await ctx.session.commit()
    card = render.remembered_card(row, batch)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"fact": _fact_data(row)},
    )


@_safe
async def update_fact(args: UpdateFactArgs, ctx: ToolContext) -> ToolResult:
    row, batch = await svc.update_fact(
        ctx.session, args.fact_id, fact=args.fact, now=ctx.now, source=ctx.source
    )
    await ctx.session.commit()
    card = render.updated_card(row, batch)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"fact": _fact_data(row)},
    )


@_safe
async def forget_fact(args: ForgetFactArgs, ctx: ToolContext) -> ToolResult:
    rows, batch = await svc.forget_fact(
        ctx.session,
        fact_id=args.fact_id,
        query=args.query,
        now=ctx.now,
        source=ctx.source,
    )
    await ctx.session.commit()
    card = render.forgotten_card(rows, batch)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"deleted": [r.id for r in rows]},
    )


@_safe
async def list_facts(args: ListFactsArgs, ctx: ToolContext) -> ToolResult:
    rows = await svc.list_facts(ctx.session)
    return ToolResult(
        ok=True,
        message=render.list_facts_text(rows),
        data={"facts": [_fact_data(r) for r in rows]},
    )


TOOLS: list[Tool] = [
    Tool(
        "remember_fact",
        "Simpan fakta stabil yang dinyatakan pengguna tentang dirinya sendiri. Jangan duplikasi; pakai update_fact kalau fakta serupa sudah ada.",
        RememberFactArgs,
        remember_fact,
    ),
    Tool(
        "update_fact",
        "Perbarui fakta yang sudah ada di ABOUT THE USER berdasarkan fact_id (#f1).",
        UpdateFactArgs,
        update_fact,
    ),
    Tool(
        "forget_fact",
        "Hapus (soft delete, bisa di-undo) fakta dari memori berdasarkan fact_id atau kata kunci query.",
        ForgetFactArgs,
        forget_fact,
    ),
    Tool(
        "list_facts",
        "Daftar semua fakta aktif tentang pengguna.",
        ListFactsArgs,
        list_facts,
    ),
]
