"""Logika bisnis modul Reminders."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.core.audit.models import record
from app.core.contracts import JobContext
from app.core.scheduler.engine import next_cron_time
from app.modules.finance.fmt import d_mon_year
from app.modules.reminders.models import Reminder, ReminderRun

log = logging.getLogger(__name__)

MODULE = "reminders"
TZ = ZoneInfo("Asia/Jakarta")
_DAYS = {
    "0": "Minggu",
    "1": "Senin",
    "2": "Selasa",
    "3": "Rabu",
    "4": "Kamis",
    "5": "Jumat",
    "6": "Sabtu",
    "7": "Minggu",
}


class ReminderError(Exception):
    """Kesalahan yang aman ditampilkan ke LLM/pengguna."""


def _snapshot(r: Reminder) -> dict[str, Any]:
    return {
        "id": r.id,
        "title": r.title,
        "message": r.message,
        "schedule_type": r.schedule_type,
        "run_at": r.run_at.isoformat() if r.run_at else None,
        "cron_expr": r.cron_expr,
        "next_run_at": r.next_run_at.isoformat() if r.next_run_at else None,
        "status": r.status,
        "deleted_at": r.deleted_at.isoformat() if r.deleted_at else None,
    }


def _with_tz(dt: datetime) -> datetime:
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def next_occurrences(r: Reminder, after: datetime, count: int = 3) -> list[datetime]:
    if r.schedule_type == "once":
        target = r.next_run_at or r.run_at
        return [_with_tz(target)] if target else []
    if not r.cron_expr:
        return []
    base = _with_tz(after)
    it = croniter(r.cron_expr, base)
    out: list[datetime] = []
    for _ in range(count):
        nxt = it.get_next(datetime)
        out.append(nxt.replace(tzinfo=TZ) if nxt.tzinfo is None else nxt.astimezone(TZ))
    return out


def human_schedule(
    schedule_type: str, run_at: datetime | None, cron_expr: str | None
) -> str:
    if schedule_type == "once":
        if run_at is None:
            return "Sekali jalan"
        dt = _with_tz(run_at)
        return f"Sekali pada {d_mon_year(dt.date())}, jam {dt:%H:%M} WIB"

    if not cron_expr:
        return "Berulang"
    parts = cron_expr.strip().split()
    if len(parts) == 5:
        minute, hour, dom, mon, dow = parts
        if minute.isdigit() and hour.isdigit() and mon == "*":
            hhmm = f"{int(hour):02d}:{int(minute):02d}"
            if dom == "*" and dow == "*":
                return f"Tiap hari, jam {hhmm} WIB"
            if dom.isdigit() and dow == "*":
                return f"Tiap tanggal {int(dom)}, jam {hhmm} WIB"
            if dom == "*" and dow == "1-5":
                return f"Tiap hari kerja, jam {hhmm} WIB"
            if dom == "*" and dow in _DAYS:
                return f"Tiap {_DAYS[dow]}, jam {hhmm} WIB"
    return f"Jadwal cron ({cron_expr}) WIB"


def _validate_schedule(
    schedule_type: str, run_at: datetime | None, cron_expr: str | None, now: datetime
) -> tuple[datetime | None, str | None, datetime]:
    if schedule_type == "once":
        if run_at is None:
            raise ReminderError("schedule_type='once' wajib punya run_at")
        dt = _with_tz(run_at)
        if dt < _with_tz(now) - timedelta(minutes=1):
            raise ReminderError("waktu reminder sudah lewat")
        return dt, None, dt
    if schedule_type == "recurring":
        if not cron_expr or len(cron_expr.strip().split()) != 5 or not croniter.is_valid(cron_expr.strip()):
            raise ReminderError(f"cron_expr tidak valid: {cron_expr!r} (butuh 5 field cron)")
        expr = cron_expr.strip()
        return None, expr, next_cron_time(expr, now)
    raise ReminderError(f"schedule_type tidak valid: {schedule_type!r}")


async def create_reminder(
    session: AsyncSession,
    *,
    title: str,
    message: str | None = None,
    schedule_type: str,
    run_at: datetime | None = None,
    cron_expr: str | None = None,
    action_type: str = "notify",
    action_payload: dict[str, Any] | None = None,
    now: datetime,
    source: str = "telegram",
    source_message_id: int | None = None,
) -> Reminder:
    if action_type != "notify":
        raise ReminderError("action_type 'run_action' baru tersedia di M5; saat ini hanya 'notify'")
    clean_title = title.strip()
    if not clean_title:
        raise ReminderError("title tidak boleh kosong")
    norm_run_at, norm_cron, nxt = _validate_schedule(schedule_type, run_at, cron_expr, now)
    r = Reminder(
        title=clean_title,
        message=(message or "").strip() or None,
        schedule_type=schedule_type,
        run_at=norm_run_at,
        cron_expr=norm_cron,
        timezone="Asia/Jakarta",
        action_type="notify",
        action_payload=action_payload,
        next_run_at=nxt,
        status="active",
        source_message_id=source_message_id,
    )
    session.add(r)
    await session.flush()
    await record(
        session,
        module=MODULE,
        action="create",
        entity="reminder",
        entity_id=r.id,
        snapshot=None,
        source=source,
        batch_id=uuid.uuid4(),
    )
    return r


async def get_reminder(session: AsyncSession, reminder_id: int) -> Reminder:
    r = await session.get(Reminder, reminder_id)
    if r is None or r.deleted_at is not None:
        raise ReminderError(f"reminder #r{reminder_id} tidak ditemukan")
    return r


async def list_reminders(session: AsyncSession, *, include_done: bool = False) -> list[Reminder]:
    stmt = select(Reminder).where(Reminder.deleted_at.is_(None))
    if not include_done:
        stmt = stmt.where(Reminder.status.in_(("active", "paused")))
    stmt = stmt.order_by(Reminder.next_run_at.asc().nulls_last(), Reminder.id.asc())
    return list((await session.scalars(stmt)).all())


async def update_reminder(
    session: AsyncSession,
    reminder_id: int,
    *,
    title: str | None = None,
    message: str | None = None,
    run_at: datetime | None = None,
    cron_expr: str | None = None,
    now: datetime,
    source: str = "telegram",
) -> Reminder:
    r = await get_reminder(session, reminder_id)
    before = _snapshot(r)
    if title is not None:
        if not title.strip():
            raise ReminderError("title tidak boleh kosong")
        r.title = title.strip()
    if message is not None:
        r.message = message.strip() or None
    if run_at is not None or cron_expr is not None:
        stype = "recurring" if cron_expr is not None else "once"
        norm_run_at, norm_cron, nxt = _validate_schedule(
            stype,
            run_at if stype == "once" else None,
            cron_expr if stype == "recurring" else None,
            now,
        )
        r.schedule_type = stype
        r.run_at = norm_run_at
        r.cron_expr = norm_cron
        r.next_run_at = nxt
        if r.status == "done":
            r.status = "active"
    r.updated_at = now
    await record(
        session,
        module=MODULE,
        action="update",
        entity="reminder",
        entity_id=r.id,
        snapshot=before,
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return r


async def pause_reminder(
    session: AsyncSession,
    reminder_id: int,
    *,
    pause: bool | None = None,
    now: datetime,
    source: str = "telegram",
) -> Reminder:
    r = await get_reminder(session, reminder_id)
    if r.status == "done":
        raise ReminderError(f"reminder #r{r.id} sudah selesai")
    before = _snapshot(r)
    want_pause = (r.status == "active") if pause is None else pause
    if want_pause:
        r.status = "paused"
    else:
        r.status = "active"
        if r.schedule_type == "recurring" and r.cron_expr:
            r.next_run_at = next_cron_time(r.cron_expr, now)
    r.updated_at = now
    await record(
        session,
        module=MODULE,
        action="update",
        entity="reminder",
        entity_id=r.id,
        snapshot=before,
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return r


async def delete_reminder(
    session: AsyncSession, reminder_id: int, *, now: datetime, source: str = "telegram"
) -> Reminder:
    r = await get_reminder(session, reminder_id)
    before = _snapshot(r)
    r.deleted_at = now
    r.updated_at = now
    await record(
        session,
        module=MODULE,
        action="delete",
        entity="reminder",
        entity_id=r.id,
        snapshot=before,
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return r


async def snooze_reminder(
    session: AsyncSession,
    reminder_id: int,
    mode: Literal["10m", "1h", "tomorrow"],
    *,
    now: datetime,
) -> Reminder:
    r = await get_reminder(session, reminder_id)
    ref = _with_tz(now)
    if mode == "10m":
        nxt = ref + timedelta(minutes=10)
    elif mode == "1h":
        nxt = ref + timedelta(hours=1)
    elif mode == "tomorrow":
        nxt = datetime.combine(ref.date() + timedelta(days=1), time(9, 0), tzinfo=TZ)
    else:
        raise ReminderError(f"mode snooze tidak dikenal: {mode!r}")
    r.next_run_at = nxt
    r.status = "active"
    r.updated_at = ref
    await session.flush()
    return r


async def mark_done(session: AsyncSession, reminder_id: int, *, now: datetime) -> Reminder:
    r = await get_reminder(session, reminder_id)
    if r.schedule_type == "once":
        r.status = "done"
        r.next_run_at = None
    else:
        r.status = "active"
    r.updated_at = _with_tz(now)
    await session.flush()
    return r


async def run_due_reminders(ctx: JobContext) -> int:
    """Tick hook (tiap 30 detik): kirim notifikasi untuk reminder aktif yang jatuh tempo."""
    from app.modules.reminders.render import fired_reply

    now = _with_tz(ctx.now)
    due = (
        await ctx.session.scalars(
            select(Reminder)
            .where(
                Reminder.deleted_at.is_(None),
                Reminder.status == "active",
                Reminder.next_run_at.is_not(None),
                Reminder.next_run_at <= now,
            )
            .order_by(Reminder.next_run_at)
            .with_for_update(skip_locked=True)
        )
    ).all()
    if not due:
        return 0

    fired = 0
    for r in due:
        reply = fired_reply(r)
        markup = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(label, callback_data=data) for label, data in row]
                for row in reply.buttons
            ]
        )
        run_status = "ok"
        run_output: str | None = None
        try:
            await ctx.bot.send_message(chat_id=ctx.chat_id, text=reply.text, reply_markup=markup)
        except Exception as exc:  # noqa: BLE001
            log.exception("gagal mengirim reminder #r%s", r.id)
            run_status = "failed"
            run_output = str(exc)[:500]

        ctx.session.add(
            ReminderRun(reminder_id=r.id, ran_at=now, result=run_status, output=run_output)
        )
        r.last_run_at = now
        r.updated_at = now
        if r.schedule_type == "once":
            r.status = "done"
            r.next_run_at = None
        elif r.cron_expr:
            r.next_run_at = next_cron_time(r.cron_expr, now)
        fired += 1

    await ctx.session.commit()
    return fired


async def purge_deleted_reminders(ctx: JobContext) -> None:
    """Hapus permanen reminder di Trash yang soft-delete > 30 hari."""
    cutoff = ctx.now - timedelta(days=30)
    res = await ctx.session.execute(
        delete(Reminder).where(Reminder.deleted_at.is_not(None), Reminder.deleted_at < cutoff)
    )
    if res.rowcount:
        log.info("reminders.purge_trash: %d reminder dihapus permanen", res.rowcount)
