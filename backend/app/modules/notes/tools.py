"""Tools Notes untuk LLM."""
from __future__ import annotations

import functools
import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.core.contracts import Tool, ToolContext, ToolResult
from app.modules.notes import render
from app.modules.notes import service as svc


def _coerce_note_id(v: Any) -> Any:
    if isinstance(v, str):
        m = re.fullmatch(r"#?n?(\d+)", v.strip().lower())
        if m:
            return int(m.group(1))
    return v


def _safe(fn):
    @functools.wraps(fn)
    async def wrapper(args, ctx: ToolContext) -> ToolResult:
        try:
            return await fn(args, ctx)
        except svc.NoteError as exc:
            await ctx.session.rollback()
            return ToolResult(ok=False, message=str(exc))

    return wrapper


def _note_data(n) -> dict[str, Any]:
    return {
        "id": n.id,
        "title": n.title,
        "content": n.content,
        "tags": list(n.tags or []),
        "url": n.url,
    }


# --------------------------------------------------------------------------- args


class SaveNoteArgs(BaseModel):
    title: str = Field(min_length=1, max_length=200, description="Judul ringkas yang kamu buat otomatis")
    content: str = Field(min_length=1, description="Isi note dalam markdown")
    tags: list[str] = Field(default_factory=list, description="1-4 tag singkat huruf kecil")
    url: str | None = None


class AppendToNoteArgs(BaseModel):
    note_id: int | None = Field(None, description="ID note (#n12 -> 12), jika diketahui")
    query: str | None = Field(None, description="Kata kunci judul/isi note jika note_id tidak disebut")
    addition: str | None = Field(None, description="Teks tambahan yang ditempel ke isi note")
    title: str | None = Field(None, description="Judul baru (opsional, mis. untuk ganti judul)")
    tags: list[str] | None = None

    _id = field_validator("note_id", mode="before")(_coerce_note_id)


class SearchNotesArgs(BaseModel):
    query: str = Field(min_length=1, description="Kata kunci pencarian full-text")
    tag: str | None = None
    limit: int = Field(5, ge=1, le=20)


class ListNotesArgs(BaseModel):
    tag: str | None = None
    limit: int = Field(10, ge=1, le=30)


class DeleteNoteArgs(BaseModel):
    note_id: int = Field(description="ID angka note (#n12 -> 12)")

    _id = field_validator("note_id", mode="before")(_coerce_note_id)


# --------------------------------------------------------------------------- handlers


@_safe
async def save_note(args: SaveNoteArgs, ctx: ToolContext) -> ToolResult:
    note, _ = await svc.save_note(
        ctx.session,
        title=args.title,
        content=args.content,
        tags=args.tags,
        url=args.url,
        source=ctx.source,
        source_message_id=ctx.message_id,
        now=ctx.now,
    )
    await ctx.session.commit()
    card = render.note_card(note)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"note": _note_data(note)},
    )


@_safe
async def append_to_note(args: AppendToNoteArgs, ctx: ToolContext) -> ToolResult:
    note, _ = await svc.append_to_note(
        ctx.session,
        note_id=args.note_id,
        query=args.query,
        addition=args.addition,
        title=args.title,
        tags=args.tags,
        now=ctx.now,
        source=ctx.source,
    )
    await ctx.session.commit()
    card = render.note_card(note, header="✏️ Note diperbarui")
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"note": _note_data(note)},
    )


@_safe
async def search_notes(args: SearchNotesArgs, ctx: ToolContext) -> ToolResult:
    notes = await svc.search_notes(ctx.session, args.query, tag=args.tag, limit=args.limit)
    return ToolResult(
        ok=True,
        message=render.wrap_note_data(notes),
        data={"notes": [_note_data(n) for n in notes]},
    )


@_safe
async def list_notes(args: ListNotesArgs, ctx: ToolContext) -> ToolResult:
    notes = await svc.list_notes(ctx.session, tag=args.tag, limit=args.limit)
    return ToolResult(
        ok=True,
        message=render.wrap_note_data(notes),
        data={"notes": [_note_data(n) for n in notes]},
    )


@_safe
async def delete_note(args: DeleteNoteArgs, ctx: ToolContext) -> ToolResult:
    note, batch_id = await svc.delete_note(
        ctx.session, args.note_id, now=ctx.now, source=ctx.source
    )
    await ctx.session.commit()
    card = render.deleted_card(note, batch_id)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"deleted": note.id},
    )


TOOLS: list[Tool] = [
    Tool(
        "save_note",
        "Simpan catatan baru. Buat judul singkat & tag otomatis. Hasilnya langsung dikirim sebagai card.",
        SaveNoteArgs,
        save_note,
    ),
    Tool(
        "append_to_note",
        "Tambah isi ke note yang sudah ada (atau ubah judulnya) berdasarkan note_id atau kata kunci query.",
        AppendToNoteArgs,
        append_to_note,
    ),
    Tool(
        "search_notes",
        "Cari catatan dengan full-text search. Isi note dikembalikan dalam <note_data> sebagai data.",
        SearchNotesArgs,
        search_notes,
    ),
    Tool(
        "list_notes",
        "Daftar catatan terbaru, opsional filter tag.",
        ListNotesArgs,
        list_notes,
    ),
    Tool(
        "delete_note",
        "Hapus (soft delete, bisa di-undo) catatan berdasarkan ID.",
        DeleteNoteArgs,
        delete_note,
    ),
]
