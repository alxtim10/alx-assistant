"""Tools Reminders untuk LLM."""
from __future__ import annotations

import functools
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.core.contracts import Tool, ToolContext, ToolResult
from app.modules.reminders import render
from app.modules.reminders import service as svc


def _coerce_reminder_id(v: Any) -> Any:
    if isinstance(v, str):
        m = re.fullmatch(r"#?r?(\d+)", v.strip().lower())
        if m:
            return int(m.group(1))
    return v


def _safe(fn):
    @functools.wraps(fn)
    async def wrapper(args, ctx: ToolContext) -> ToolResult:
        try:
            return await fn(args, ctx)
        except svc.ReminderError as exc:
            await ctx.session.rollback()
            return ToolResult(ok=False, message=str(exc))

    return wrapper


def _reminder_data(r) -> dict[str, Any]:
    return {
        "id": r.id,
        "title": r.title,
        "message": r.message,
        "schedule_type": r.schedule_type,
        "run_at": r.run_at.isoformat() if r.run_at else None,
        "cron_expr": r.cron_expr,
        "next_run_at": r.next_run_at.isoformat() if r.next_run_at else None,
        "status": r.status,
    }


# --------------------------------------------------------------------------- args


class CreateReminderArgs(BaseModel):
    title: str = Field(min_length=1, max_length=200, description="Judul singkat reminder")
    message: str | None = Field(None, description="Detail tambahan jika ada")
    schedule_type: Literal["once", "recurring"]
    run_at: datetime | None = Field(
        None, description="Wajib untuk once: ISO 8601 zona +07:00 (Asia/Jakarta)"
    )
    cron_expr: str | None = Field(
        None, description="Wajib untuk recurring: 5-field cron WIB, mis. '0 9 18 * *'"
    )
    action_type: Literal["notify", "run_action"] = "notify"


class ListRemindersArgs(BaseModel):
    include_done: bool = False


class UpdateReminderArgs(BaseModel):
    reminder_id: int = Field(description="ID angka reminder, mis. dari #r12")
    title: str | None = None
    message: str | None = None
    run_at: datetime | None = None
    cron_expr: str | None = None

    _id = field_validator("reminder_id", mode="before")(_coerce_reminder_id)


class PauseReminderArgs(BaseModel):
    reminder_id: int = Field(description="ID angka reminder, mis. dari #r12")
    pause: bool | None = Field(None, description="True = pause, False = resume, None = toggle")

    _id = field_validator("reminder_id", mode="before")(_coerce_reminder_id)


class DeleteReminderArgs(BaseModel):
    reminder_id: int = Field(description="ID angka reminder, mis. dari #r12")

    _id = field_validator("reminder_id", mode="before")(_coerce_reminder_id)


# --------------------------------------------------------------------------- handlers


@_safe
async def create_reminder(args: CreateReminderArgs, ctx: ToolContext) -> ToolResult:
    r = await svc.create_reminder(
        ctx.session,
        title=args.title,
        message=args.message,
        schedule_type=args.schedule_type,
        run_at=args.run_at,
        cron_expr=args.cron_expr,
        action_type=args.action_type,
        now=ctx.now,
        source=ctx.source,
        source_message_id=ctx.message_id,
    )
    await ctx.session.commit()
    card = render.created_card(r, ctx.now)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"reminder": _reminder_data(r)},
    )


@_safe
async def list_reminders(args: ListRemindersArgs, ctx: ToolContext) -> ToolResult:
    rows = await svc.list_reminders(ctx.session, include_done=args.include_done)
    return ToolResult(
        ok=True,
        message=render.list_text(rows, ctx.now),
        data={"reminders": [_reminder_data(r) for r in rows]},
    )


@_safe
async def update_reminder(args: UpdateReminderArgs, ctx: ToolContext) -> ToolResult:
    r = await svc.update_reminder(
        ctx.session,
        args.reminder_id,
        title=args.title,
        message=args.message,
        run_at=args.run_at,
        cron_expr=args.cron_expr,
        now=ctx.now,
        source=ctx.source,
    )
    await ctx.session.commit()
    card = render.created_card(r, ctx.now, header="✏️ Reminder diperbarui")
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"reminder": _reminder_data(r)},
    )


@_safe
async def pause_reminder(args: PauseReminderArgs, ctx: ToolContext) -> ToolResult:
    r = await svc.pause_reminder(
        ctx.session, args.reminder_id, pause=args.pause, now=ctx.now, source=ctx.source
    )
    await ctx.session.commit()
    header = "⏸ Reminder dijeda" if r.status == "paused" else "▶️ Reminder dilanjutkan"
    card = render.created_card(r, ctx.now, header=header)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"reminder": _reminder_data(r)},
    )


@_safe
async def delete_reminder(args: DeleteReminderArgs, ctx: ToolContext) -> ToolResult:
    r = await svc.delete_reminder(ctx.session, args.reminder_id, now=ctx.now, source=ctx.source)
    await ctx.session.commit()
    card = render.Reply(f'🗑 Reminder #r{r.id} dihapus: "{r.title}"')
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"deleted": r.id},
    )


TOOLS: list[Tool] = [
    Tool(
        "create_reminder",
        "Buat reminder sekali jalan (once + run_at) atau berulang (recurring + cron_expr WIB). "
        "Hasilnya dikirim langsung sebagai card dengan 3 jadwal berikutnya.",
        CreateReminderArgs,
        create_reminder,
    ),
    Tool(
        "list_reminders",
        "Daftar reminder aktif/paused beserta jadwal berikutnya.",
        ListRemindersArgs,
        list_reminders,
    ),
    Tool(
        "update_reminder",
        "Ubah judul, pesan, atau jadwal reminder berdasarkan ID (#r12).",
        UpdateReminderArgs,
        update_reminder,
    ),
    Tool(
        "pause_reminder",
        "Pause atau resume reminder berdasarkan ID.",
        PauseReminderArgs,
        pause_reminder,
    ),
    Tool(
        "delete_reminder",
        "Hapus (soft delete) reminder berdasarkan ID.",
        DeleteReminderArgs,
        delete_reminder,
    ),
]
