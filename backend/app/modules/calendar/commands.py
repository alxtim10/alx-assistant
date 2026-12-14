"""Slash command /agenda (tanpa LLM) & callback tombol inline Calendar (`cal`)."""
from __future__ import annotations

from datetime import datetime, timedelta

from app.config import get_settings
from app.core.confirmations import service as confirmations_service
from app.core.contracts import (
    CallbackContext,
    CallbackResult,
    CommandContext,
    PendingRequest,
    Reply,
)
from app.modules.calendar import render
from app.modules.calendar import service as svc
from app.modules.calendar.client import CalendarError
from app.modules.finance.fmt import TZ, d_mon_year


async def cmd_agenda(ctx: CommandContext) -> Reply:
    today = ctx.now.astimezone(TZ).date()
    start_dt = datetime(today.year, today.month, today.day, 0, 0, tzinfo=TZ)
    end_dt = start_dt + timedelta(days=1)
    try:
        events = await svc.list_events(
            ctx.session, get_settings(), start_dt=start_dt, end_dt=end_dt, now=ctx.now
        )
    except CalendarError as exc:
        return Reply(f"⚠️ {exc}")
    heading = f"📅 Agenda hari ini ({render.DAYS_ID[today.weekday()]}, {d_mon_year(today)})"
    return Reply(render.agenda_text(events, heading=heading))


COMMANDS = {
    "agenda": cmd_agenda,
}

HELP_LINES = [
    "/agenda – jadwal Google Calendar hari ini",
]


async def _on_edit(ctx: CallbackContext) -> CallbackResult:
    event_id = ctx.parts[1]
    return CallbackResult(
        answer="Balas pesan berikutnya",
        send=Reply(
            f"✏️ Balas pesan ini untuk mengubah event [{event_id}] "
            "(mis. 'geser ke Kamis jam 10' atau 'ubah judul jadi Review').",
            force_reply=True,
        ),
    )


async def _on_delete(ctx: CallbackContext) -> CallbackResult:
    event_id = ctx.parts[1]
    summary = (ctx.message_text or event_id).splitlines()[0].lstrip("✅✏️📅 ").strip()
    req = PendingRequest(
        module=svc.MODULE,
        action="calendar.delete_event",
        payload={"event_id": event_id, "summary": summary},
        preview=f"🗑 Hapus event Google Calendar?\n• {summary}",
        confirm_label="Hapus Event",
    )
    _, card = await confirmations_service.create_pending(ctx.session, req, ctx.now)
    await ctx.session.commit()
    return CallbackResult(answer="Konfirmasi hapus", send=card)


CALLBACK_ROUTES = {
    "e": _on_edit,
    "d": _on_delete,
}


async def on_callback(ctx: CallbackContext) -> CallbackResult:
    fn = CALLBACK_ROUTES.get(ctx.parts[0]) if ctx.parts else None
    if fn is None:
        return CallbackResult(answer="Tombol tidak dikenal")
    try:
        return await fn(ctx)
    except (ValueError, IndexError):
        return CallbackResult(answer="Tombol tidak valid")
