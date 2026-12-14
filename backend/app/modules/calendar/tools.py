"""Tools Google Calendar untuk LLM (argumen Pydantic, delete_event memakai pending confirmation)."""
from __future__ import annotations

import functools
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from app.config import get_settings
from app.core.confirmations.service import register_executor
from app.core.contracts import PendingRequest, Reply, Tool, ToolContext, ToolResult
from app.modules.calendar import render
from app.modules.calendar import service as svc
from app.modules.calendar.client import CalendarError
from app.modules.finance.fmt import TZ


def _settings(ctx: ToolContext) -> Any:
    return getattr(ctx, "settings", None) or get_settings()


def _safe(fn):
    @functools.wraps(fn)
    async def wrapper(args, ctx: ToolContext) -> ToolResult:
        try:
            return await fn(args, ctx)
        except CalendarError as exc:
            await ctx.session.rollback()
            return ToolResult(ok=False, message=str(exc))

    return wrapper


# --------------------------------------------------------------------------- args


class ListEventsArgs(BaseModel):
    start_at: datetime = Field(description="Awal rentang waktu ISO 8601 (+07:00)")
    end_at: datetime = Field(description="Akhir rentang waktu ISO 8601 (+07:00)")


class CreateEventArgs(BaseModel):
    summary: str = Field(min_length=1, max_length=200, description="Judul acara/meeting")
    start_at: datetime = Field(description="Waktu mulai ISO 8601 (+07:00)")
    end_at: datetime | None = Field(
        None, description="Waktu selesai ISO 8601 (+07:00); kosong = otomatis +1 jam"
    )
    all_day: bool = Field(False, description="True jika acara sepanjang hari")
    location: str | None = Field(None, description="Lokasi atau link meeting opsional")
    description: str | None = Field(None, description="Deskripsi opsional")


class UpdateEventArgs(BaseModel):
    event_id: str = Field(min_length=1, description="ID event Google Calendar (dari list_events)")
    summary: str | None = Field(None, min_length=1, max_length=200)
    start_at: datetime | None = Field(None, description="Waktu mulai baru ISO 8601 (+07:00)")
    end_at: datetime | None = Field(None, description="Waktu selesai baru ISO 8601 (+07:00)")
    location: str | None = None
    description: str | None = None


class DeleteEventArgs(BaseModel):
    event_id: str = Field(min_length=1, description="ID event Google Calendar yang akan dihapus")
    summary: str | None = Field(None, description="Judul event untuk ditampilkan di preview konfirmasi")


class FindFreeSlotsArgs(BaseModel):
    start_at: datetime = Field(description="Awal rentang pencarian ISO 8601 (+07:00)")
    end_at: datetime = Field(description="Akhir rentang pencarian ISO 8601 (+07:00)")
    duration_minutes: int = Field(60, ge=5, le=720, description="Durasi minimal yang dicari (menit)")


# --------------------------------------------------------------------------- handlers


@_safe
async def list_events_tool(args: ListEventsArgs, ctx: ToolContext) -> ToolResult:
    start = args.start_at.astimezone(TZ) if args.start_at.tzinfo else args.start_at.replace(tzinfo=TZ)
    end = args.end_at.astimezone(TZ) if args.end_at.tzinfo else args.end_at.replace(tzinfo=TZ)
    if end <= start:
        end = start + timedelta(days=1)
    events = await svc.list_events(
        ctx.session, _settings(ctx), start_dt=start, end_dt=end, now=ctx.now
    )
    heading = f"📅 Agenda {start:%d/%m} – {end:%d/%m}"
    raw_text = render.agenda_text(events, heading=heading)
    return ToolResult(
        ok=True,
        message=svc.wrap_calendar_data(raw_text),
        data={
            "count": len(events),
            "events": [
                {
                    "id": e.id,
                    "summary": e.summary,
                    "start": e.start,
                    "end": e.end,
                    "all_day": e.all_day,
                    "location": e.location,
                    "meet_link": e.meet_link,
                }
                for e in events
            ],
        },
    )


@_safe
async def create_event_tool(args: CreateEventArgs, ctx: ToolContext) -> ToolResult:
    ev = await svc.create_event(
        ctx.session,
        _settings(ctx),
        summary=args.summary,
        start_dt=args.start_at,
        end_dt=args.end_at,
        all_day=args.all_day,
        location=args.location,
        description=args.description,
        now=ctx.now,
        source=ctx.source,
    )
    await ctx.session.commit()
    card = render.event_card(ev, prefix="✅")
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"id": ev.id, "summary": ev.summary, "start": ev.start, "end": ev.end},
    )


@_safe
async def update_event_tool(args: UpdateEventArgs, ctx: ToolContext) -> ToolResult:
    ev = await svc.update_event(
        ctx.session,
        _settings(ctx),
        event_id=args.event_id,
        summary=args.summary,
        start_dt=args.start_at,
        end_dt=args.end_at,
        location=args.location,
        description=args.description,
        now=ctx.now,
        source=ctx.source,
    )
    await ctx.session.commit()
    card = render.event_card(ev, prefix="✏️")
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"id": ev.id, "summary": ev.summary, "start": ev.start, "end": ev.end},
    )


@_safe
async def delete_event_tool(args: DeleteEventArgs, ctx: ToolContext) -> ToolResult:
    label = f"{args.summary} ({args.event_id})" if args.summary else args.event_id
    preview = f"🗑 Hapus event Google Calendar?\n• {label}"
    return ToolResult(
        ok=True,
        terminal=True,
        message=preview,
        data={"event_id": args.event_id},
        pending=PendingRequest(
            module=svc.MODULE,
            action="calendar.delete_event",
            payload={"event_id": args.event_id, "summary": args.summary or args.event_id},
            preview=preview,
            confirm_label="Hapus Event",
        ),
    )


async def _exec_delete_event(session, payload: dict[str, Any], now: datetime) -> Reply:
    eid = str(payload["event_id"])
    summary = str(payload.get("summary") or eid)
    try:
        await svc.delete_event(session, get_settings(), event_id=eid, now=now, source="telegram")
    except CalendarError as exc:
        return Reply(f"⚠️ Gagal menghapus event '{summary}': {exc}")
    return Reply(f"🗑 Event dihapus: {summary}")


register_executor("calendar.delete_event", _exec_delete_event)


@_safe
async def find_free_slots_tool(args: FindFreeSlotsArgs, ctx: ToolContext) -> ToolResult:
    slots = await svc.find_free_slots(
        ctx.session,
        _settings(ctx),
        start_dt=args.start_at,
        end_dt=args.end_at,
        duration_minutes=args.duration_minutes,
        now=ctx.now,
    )
    text = render.free_slots_text(slots, args.duration_minutes)
    return ToolResult(
        ok=True,
        message=text,
        data={
            "slots": [{"start": s.isoformat(), "end": e.isoformat()} for s, e in slots],
        },
    )


TOOLS: list[Tool] = [
    Tool(
        "list_events",
        "Baca daftar event Google Calendar pada rentang tanggal/jam (Asia/Jakarta).",
        ListEventsArgs,
        list_events_tool,
    ),
    Tool(
        "create_event",
        "Buat event baru di Google Calendar; durasi default 1 jam jika end_at kosong.",
        CreateEventArgs,
        create_event_tool,
    ),
    Tool(
        "update_event",
        "Ubah judul, waktu, atau lokasi event yang sudah ada berdasarkan event_id.",
        UpdateEventArgs,
        update_event_tool,
    ),
    Tool(
        "delete_event",
        "Hapus event Google Calendar berdasarkan event_id (destructive -> perlu konfirmasi tombol).",
        DeleteEventArgs,
        delete_event_tool,
        destructive=True,
    ),
    Tool(
        "find_free_slots",
        "Cari slot waktu kosong dengan durasi tertentu di rentang waktu yang diminta.",
        FindFreeSlotsArgs,
        find_free_slots_tool,
    ),
]
