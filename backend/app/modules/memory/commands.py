"""Slash command /memory (tanpa LLM) & callback tombol inline (prefix `mem`)."""
from __future__ import annotations

import uuid

from app.core.contracts import CallbackContext, CallbackResult, CommandContext, Reply
from app.modules.memory import render
from app.modules.memory import service as svc


async def cmd_memory(ctx: CommandContext) -> Reply:
    facts = await svc.list_facts(ctx.session)
    return render.memory_command_reply(facts)


COMMANDS = {"memory": cmd_memory}
HELP_LINES = ["/memory – lihat & hapus fakta yang diingat"]


async def _on_delete(ctx: CallbackContext) -> CallbackResult:
    fid = int(ctx.parts[1])
    rows, batch = await svc.forget_fact(ctx.session, fact_id=fid, now=ctx.now)
    await ctx.session.commit()
    facts = await svc.list_facts(ctx.session)
    updated = render.memory_command_reply(facts)
    updated.text += f"\n\n🗑 Dihapus: {rows[0].fact}"
    updated.buttons.append([("↩️ Undo hapus", render.cb("u", batch.hex))])
    return CallbackResult(answer="Fakta dihapus", edit=updated)


async def _on_undo(ctx: CallbackContext) -> CallbackResult:
    batch = uuid.UUID(hex=ctx.parts[1])
    res = await svc.undo_memory_batch(ctx.session, batch, now=ctx.now)
    if res is None:
        return CallbackResult(answer="Sudah dibatalkan sebelumnya")
    await ctx.session.commit()
    facts, act = res
    summary = ", ".join(f.fact for f in facts)
    return CallbackResult(answer="Dibatalkan", edit=Reply(f"↩️ Undo ({act}): {summary}"))


CALLBACK_ROUTES = {
    "del": _on_delete,
    "u": _on_undo,
}


async def on_callback(ctx: CallbackContext) -> CallbackResult:
    fn = CALLBACK_ROUTES.get(ctx.parts[0]) if ctx.parts else None
    if fn is None:
        return CallbackResult(answer="Tombol tidak dikenal")
    try:
        return await fn(ctx)
    except svc.MemoryError as exc:
        await ctx.session.rollback()
        return CallbackResult(answer=str(exc)[:190])
    except (ValueError, IndexError):
        return CallbackResult(answer="Tombol tidak valid")
