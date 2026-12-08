"""Slash command /notes (tanpa LLM) & callback tombol inline (prefix `note`)."""
from __future__ import annotations

import uuid

from app.core.contracts import CallbackContext, CallbackResult, CommandContext, Reply
from app.core.memory.models import Message
from app.modules.notes import render
from app.modules.notes import service as svc


async def cmd_notes(ctx: CommandContext) -> Reply:
    query = ctx.args.strip()
    notes = await svc.search_notes(ctx.session, query, limit=10) if query else await svc.list_notes(ctx.session, limit=10)
    return Reply(render.search_command_text(query, notes))


COMMANDS = {"notes": cmd_notes}
HELP_LINES = ["/notes <kata> – cari catatan"]


async def _on_edit(ctx: CallbackContext) -> CallbackResult:
    nid = int(ctx.parts[1])
    n = await svc.get_note(ctx.session, nid)
    return CallbackResult(
        answer="Balas pesan berikutnya",
        send=Reply(
            f"✏️ Balas pesan ini dengan judul baru untuk #n{n.id} ({n.title}).",
            force_reply=True,
        ),
    )


async def _on_delete(ctx: CallbackContext) -> CallbackResult:
    nid = int(ctx.parts[1])
    n, batch = await svc.delete_note(ctx.session, nid, now=ctx.now)
    await ctx.session.commit()
    return CallbackResult(answer="Note dihapus", edit=render.deleted_card(n, batch))


async def _on_undo(ctx: CallbackContext) -> CallbackResult:
    batch = uuid.UUID(hex=ctx.parts[1])
    res = await svc.undo_note_batch(ctx.session, batch, now=ctx.now)
    if res is None:
        return CallbackResult(answer="Sudah dibatalkan sebelumnya")
    await ctx.session.commit()
    note, act = res
    if note.deleted_at is None:
        return CallbackResult(answer="Dipulihkan", edit=render.note_card(note, header="↩️ Note dipulihkan"))
    return CallbackResult(answer="Dibatalkan", edit=Reply(f"↩️ Note #n{note.id} {act}: {note.title}"))


async def _on_forward_yes(ctx: CallbackContext) -> CallbackResult:
    msg_id = int(ctx.parts[1])
    msg = await ctx.session.get(Message, msg_id)
    if msg is None or not (msg.content or "").strip():
        return CallbackResult(answer="Pesan tidak ditemukan")
    content = msg.content.strip()
    first_line = next((ln.strip() for ln in content.splitlines() if ln.strip()), content)
    title = first_line[:80] + ("…" if len(first_line) > 80 else "")
    note, _ = await svc.save_note(
        ctx.session,
        title=title,
        content=content,
        tags=["forward"],
        source="telegram",
        source_message_id=msg.id,
        now=ctx.now,
    )
    await ctx.session.commit()
    return CallbackResult(answer="Disimpan ke notes", edit=render.note_card(note))


async def _on_forward_no(ctx: CallbackContext) -> CallbackResult:
    return CallbackResult(answer="Tidak disimpan", edit=Reply("Oke, tidak disimpan ke notes."))


CALLBACK_ROUTES = {
    "edit": _on_edit,
    "del": _on_delete,
    "u": _on_undo,
    "fyes": _on_forward_yes,
    "fno": _on_forward_no,
}


async def on_callback(ctx: CallbackContext) -> CallbackResult:
    fn = CALLBACK_ROUTES.get(ctx.parts[0]) if ctx.parts else None
    if fn is None:
        return CallbackResult(answer="Tombol tidak dikenal")
    try:
        return await fn(ctx)
    except svc.NoteError as exc:
        await ctx.session.rollback()
        return CallbackResult(answer=str(exc)[:190], edit=Reply(f"⚠️ {exc}"))
    except (ValueError, IndexError):
        return CallbackResult(answer="Tombol tidak valid")
