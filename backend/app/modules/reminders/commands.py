"""Slash command /reminders (tanpa LLM) & callback tombol inline (prefix `rem`)."""
from __future__ import annotations

from app.core.contracts import CallbackContext, CallbackResult, CommandContext, Reply
from app.modules.finance.fmt import d_mon_year
from app.modules.reminders import render
from app.modules.reminders import service as svc


async def cmd_reminders(ctx: CommandContext) -> Reply:
    rows = await svc.list_reminders(ctx.session)
    return Reply(render.list_text(rows, ctx.now))


COMMANDS = {"reminders": cmd_reminders}
HELP_LINES = ["/reminders – daftar reminder aktif"]


async def _on_edit(ctx: CallbackContext) -> CallbackResult:
    rid = int(ctx.parts[1])
    r = await svc.get_reminder(ctx.session, rid)
    return CallbackResult(
        answer="Balas pesan berikutnya",
        send=Reply(
            f"✏️ Balas pesan ini untuk mengubah #r{r.id} "
            "(mis. 'ubah jadi jam 10', 'ganti judul ...').",
            force_reply=True,
        ),
    )


async def _on_pause(ctx: CallbackContext) -> CallbackResult:
    rid = int(ctx.parts[1])
    r = await svc.pause_reminder(ctx.session, rid, now=ctx.now)
    await ctx.session.commit()
    header = "⏸ Reminder dijeda" if r.status == "paused" else "▶️ Reminder dilanjutkan"
    toast = "Dijeda" if r.status == "paused" else "Dilanjutkan"
    return CallbackResult(answer=toast, edit=render.created_card(r, ctx.now, header=header))


async def _on_delete(ctx: CallbackContext) -> CallbackResult:
    rid = int(ctx.parts[1])
    r = await svc.delete_reminder(ctx.session, rid, now=ctx.now)
    await ctx.session.commit()
    return CallbackResult(
        answer="Dihapus",
        edit=Reply(f'🗑 Reminder #r{r.id} dihapus: "{r.title}"'),
    )


async def _on_done(ctx: CallbackContext) -> CallbackResult:
    rid = int(ctx.parts[1])
    r = await svc.mark_done(ctx.session, rid, now=ctx.now)
    await ctx.session.commit()
    return CallbackResult(answer="Selesai", edit=Reply(f"✅ Selesai (#r{r.id}): {r.title}"))


async def _snooze(ctx: CallbackContext, mode: str) -> CallbackResult:
    rid = int(ctx.parts[1])
    r = await svc.snooze_reminder(ctx.session, rid, mode, now=ctx.now)  # type: ignore[arg-type]
    await ctx.session.commit()
    assert r.next_run_at is not None
    nxt = r.next_run_at.astimezone(svc.TZ)
    return CallbackResult(
        answer="Di-snooze",
        edit=Reply(
            f"⏱ Di-snooze ke {d_mon_year(nxt.date())} {nxt:%H:%M} WIB\n#r{r.id}: {r.title}"
        ),
    )


CALLBACK_ROUTES = {
    "edit": _on_edit,
    "pause": _on_pause,
    "del": _on_delete,
    "done": _on_done,
    "s10": lambda ctx: _snooze(ctx, "10m"),
    "s60": lambda ctx: _snooze(ctx, "1h"),
    "stom": lambda ctx: _snooze(ctx, "tomorrow"),
}


async def on_callback(ctx: CallbackContext) -> CallbackResult:
    fn = CALLBACK_ROUTES.get(ctx.parts[0]) if ctx.parts else None
    if fn is None:
        return CallbackResult(answer="Tombol tidak dikenal")
    try:
        return await fn(ctx)
    except svc.ReminderError as exc:
        await ctx.session.rollback()
        return CallbackResult(answer=str(exc)[:190])
    except (ValueError, IndexError):
        return CallbackResult(answer="Tombol tidak valid")
