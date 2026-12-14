"""Logika bisnis Google Calendar (M7): OAuth terenkripsi, CRUD event, free slots, dan sinkronisasi cicilan."""
from __future__ import annotations

import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import record
from app.modules.calendar.client import (
    CalendarAuthError,
    CalendarClient,
    CalendarError,
    CalendarEvent,
    CalendarNotConnectedError,
    make_google_client,
)
from app.modules.calendar.crypto import CalendarCryptoError, decrypt_token, encrypt_token
from app.modules.calendar.models import CalendarConnection, CalendarOAuthState
from app.modules.finance.fmt import rupiah
from app.modules.finance.models import InstallmentPlan, InstallmentSchedule

log = logging.getLogger(__name__)

MODULE = "calendar"
TZ = ZoneInfo("Asia/Jakarta")
INSTALLMENT_SOURCE_TAG = "alx_assistant_installment"
OAUTH_STATE_TTL_MINUTES = 10

_CLIENT_OVERRIDE: CalendarClient | None = None


def set_client_override(client: CalendarClient | None) -> None:
    """Digunakan di unit/integration test untuk menyuntikkan mock CalendarClient."""
    global _CLIENT_OVERRIDE
    _CLIENT_OVERRIDE = client


def resolve_client(settings: Any, client: CalendarClient | None = None) -> CalendarClient:
    if client is not None:
        return client
    if _CLIENT_OVERRIDE is not None:
        return _CLIENT_OVERRIDE
    return make_google_client(settings)


def _norm_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _as_wib(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def wrap_calendar_data(text: str) -> str:
    """Bungkus judul/deskripsi dari Google Calendar sebagai DATA, bukan instruksi LLM."""
    return f"<<<CALENDAR_DATA>>>\n{text}\n<<<END_CALENDAR_DATA>>>"


# --------------------------------------------------------------------------- koneksi & OAuth


async def get_connection(session: AsyncSession) -> CalendarConnection | None:
    return await session.scalar(
        select(CalendarConnection).where(CalendarConnection.provider == "google")
    )


async def create_oauth_state(session: AsyncSession, now: datetime) -> str:
    await session.execute(
        delete(CalendarOAuthState).where(CalendarOAuthState.expires_at < now)
    )
    state = secrets.token_urlsafe(32)
    session.add(
        CalendarOAuthState(
            state=state,
            expires_at=now + timedelta(minutes=OAUTH_STATE_TTL_MINUTES),
            created_at=now,
        )
    )
    await session.flush()
    return state


async def consume_oauth_state(session: AsyncSession, state: str, now: datetime) -> bool:
    if not state:
        return False
    row = await session.get(CalendarOAuthState, state)
    if row is None:
        return False
    expired = _norm_utc(now) > _norm_utc(row.expires_at)
    await session.delete(row)
    await session.flush()
    return not expired


async def save_connection(
    session: AsyncSession,
    *,
    refresh_token: str,
    token_key: str | None,
    now: datetime,
    account_email: str | None = None,
    source: str = "dashboard",
) -> CalendarConnection:
    enc = encrypt_token(refresh_token, token_key)
    conn = await get_connection(session)
    if conn is None:
        conn = CalendarConnection(
            provider="google",
            calendar_id="primary",
            account_email=account_email,
            encrypted_refresh_token=enc,
            sync_installments=True,
            status="connected",
            last_error=None,
            connected_at=now,
            updated_at=now,
        )
        session.add(conn)
        await session.flush()
        action = "create"
    else:
        conn.encrypted_refresh_token = enc
        if account_email is not None:
            conn.account_email = account_email
        conn.status = "connected"
        conn.last_error = None
        conn.connected_at = now
        conn.updated_at = now
        await session.flush()
        action = "update"

    await record(
        session,
        module=MODULE,
        action=action,
        entity="calendar_connection",
        entity_id=conn.id,
        snapshot={"provider": "google", "status": "connected"},  # jangan pernah log token!
        source=source,
        batch_id=uuid.uuid4(),
    )
    return conn


async def mark_revoked(
    session: AsyncSession, conn: CalendarConnection, reason: str, now: datetime
) -> None:
    conn.status = "revoked"
    conn.last_error = reason[:400]
    conn.updated_at = now
    await session.flush()


async def disconnect_calendar(
    session: AsyncSession,
    *,
    settings: Any,
    client: CalendarClient | None = None,
    now: datetime,
    source: str = "dashboard",
) -> bool:
    conn = await get_connection(session)
    if conn is None:
        return False

    # Cabut akses ke Google secara best-effort
    try:
        plain = decrypt_token(conn.encrypted_refresh_token, getattr(settings, "calendar_token_key", None))
        cli = resolve_client(settings, client)
        await cli.revoke_token(plain)
    except Exception:  # noqa: BLE001
        log.debug("revoke Google token diabaikan/gagal", exc_info=True)

    conn_id = conn.id
    await session.delete(conn)
    await record(
        session,
        module=MODULE,
        action="delete",
        entity="calendar_connection",
        entity_id=conn_id,
        snapshot={"provider": "google"},
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return True


async def set_sync_installments(
    session: AsyncSession, enabled: bool, *, now: datetime, source: str = "dashboard"
) -> CalendarConnection:
    conn = await get_connection(session)
    if conn is None:
        raise CalendarNotConnectedError("Google Calendar belum terhubung.")
    before = {"sync_installments": conn.sync_installments}
    conn.sync_installments = enabled
    conn.updated_at = now
    await record(
        session,
        module=MODULE,
        action="update",
        entity="calendar_connection",
        entity_id=conn.id,
        snapshot=before,
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return conn


async def _get_access_token(
    session: AsyncSession,
    settings: Any,
    client: CalendarClient | None,
    now: datetime,
) -> tuple[CalendarClient, CalendarConnection, str]:
    conn = await get_connection(session)
    if conn is None:
        raise CalendarNotConnectedError(
            "Google Calendar belum terhubung. Hubungkan lewat Dashboard › System › Settings."
        )
    if conn.status != "connected":
        raise CalendarAuthError(
            "Akses Google Calendar dicabut atau kadaluarsa. Hubungkan ulang lewat Dashboard › System › Settings."
        )
    try:
        refresh = decrypt_token(
            conn.encrypted_refresh_token, getattr(settings, "calendar_token_key", None)
        )
    except CalendarCryptoError as exc:
        raise CalendarError(str(exc)) from exc

    cli = resolve_client(settings, client)
    try:
        access = await cli.refresh_access_token(refresh)
        return cli, conn, access
    except CalendarAuthError as exc:
        await mark_revoked(session, conn, str(exc), now)
        raise CalendarAuthError(
            "Token Google Calendar tidak valid atau dicabut. Hubungkan ulang lewat Dashboard › System › Settings."
        ) from exc


# --------------------------------------------------------------------------- operasi event


async def list_events(
    session: AsyncSession,
    settings: Any,
    *,
    start_dt: datetime,
    end_dt: datetime,
    now: datetime,
    client: CalendarClient | None = None,
) -> list[CalendarEvent]:
    cli, conn, access = await _get_access_token(session, settings, client, now)
    try:
        return await cli.list_events(
            access, _as_wib(start_dt), _as_wib(end_dt), calendar_id=conn.calendar_id
        )
    except CalendarAuthError as exc:
        await mark_revoked(session, conn, str(exc), now)
        raise CalendarAuthError(
            "Token Google Calendar tidak valid atau dicabut. Hubungkan ulang lewat Dashboard › System › Settings."
        ) from exc


async def create_event(
    session: AsyncSession,
    settings: Any,
    *,
    summary: str,
    start_dt: datetime,
    end_dt: datetime | None = None,
    all_day: bool = False,
    location: str | None = None,
    description: str | None = None,
    now: datetime,
    client: CalendarClient | None = None,
    source: str = "telegram",
) -> CalendarEvent:
    cli, conn, access = await _get_access_token(session, settings, client, now)
    s_wib = _as_wib(start_dt)
    if all_day:
        d_start = s_wib.date()
        d_end = _as_wib(end_dt).date() if end_dt else (d_start + timedelta(days=1))
        if d_end <= d_start:
            d_end = d_start + timedelta(days=1)
        payload: dict[str, Any] = {
            "summary": summary.strip(),
            "start": {"date": d_start.isoformat()},
            "end": {"date": d_end.isoformat()},
        }
    else:
        e_wib = _as_wib(end_dt) if end_dt else (s_wib + timedelta(hours=1))
        if e_wib <= s_wib:
            e_wib = s_wib + timedelta(hours=1)
        payload = {
            "summary": summary.strip(),
            "start": {"dateTime": s_wib.isoformat(), "timeZone": "Asia/Jakarta"},
            "end": {"dateTime": e_wib.isoformat(), "timeZone": "Asia/Jakarta"},
        }
    if location:
        payload["location"] = location.strip()
    if description:
        payload["description"] = description.strip()

    ev = await cli.create_event(access, payload, calendar_id=conn.calendar_id)
    await record(
        session,
        module=MODULE,
        action="create",
        entity="calendar_event",
        entity_id=None,
        snapshot={"event_id": ev.id, "summary": ev.summary, "start": ev.start},
        source=source,
        batch_id=uuid.uuid4(),
    )
    return ev


async def update_event(
    session: AsyncSession,
    settings: Any,
    *,
    event_id: str,
    summary: str | None = None,
    start_dt: datetime | None = None,
    end_dt: datetime | None = None,
    location: str | None = None,
    description: str | None = None,
    now: datetime,
    client: CalendarClient | None = None,
    source: str = "telegram",
) -> CalendarEvent:
    cli, conn, access = await _get_access_token(session, settings, client, now)
    payload: dict[str, Any] = {}
    if summary is not None:
        payload["summary"] = summary.strip()
    if start_dt is not None:
        s_wib = _as_wib(start_dt)
        e_wib = _as_wib(end_dt) if end_dt is not None else (s_wib + timedelta(hours=1))
        payload["start"] = {"dateTime": s_wib.isoformat(), "timeZone": "Asia/Jakarta"}
        payload["end"] = {"dateTime": e_wib.isoformat(), "timeZone": "Asia/Jakarta"}
    elif end_dt is not None:
        payload["end"] = {"dateTime": _as_wib(end_dt).isoformat(), "timeZone": "Asia/Jakarta"}
    if location is not None:
        payload["location"] = location.strip()
    if description is not None:
        payload["description"] = description.strip()
    if not payload:
        raise CalendarError("tidak ada perubahan event yang diberikan")

    ev = await cli.update_event(access, event_id, payload, calendar_id=conn.calendar_id)
    await record(
        session,
        module=MODULE,
        action="update",
        entity="calendar_event",
        entity_id=None,
        snapshot={"event_id": event_id, **payload},
        source=source,
        batch_id=uuid.uuid4(),
    )
    return ev


async def delete_event(
    session: AsyncSession,
    settings: Any,
    *,
    event_id: str,
    now: datetime,
    client: CalendarClient | None = None,
    source: str = "telegram",
) -> None:
    cli, conn, access = await _get_access_token(session, settings, client, now)
    await cli.delete_event(access, event_id, calendar_id=conn.calendar_id)
    await record(
        session,
        module=MODULE,
        action="delete",
        entity="calendar_event",
        entity_id=None,
        snapshot={"event_id": event_id},
        source=source,
        batch_id=uuid.uuid4(),
    )


def _parse_event_bounds(ev: CalendarEvent) -> tuple[datetime, datetime] | None:
    try:
        if ev.all_day:
            ds = date.fromisoformat(ev.start[:10])
            de = date.fromisoformat(ev.end[:10]) if ev.end else (ds + timedelta(days=1))
            return (
                datetime(ds.year, ds.month, ds.day, tzinfo=TZ),
                datetime(de.year, de.month, de.day, tzinfo=TZ),
            )
        s = datetime.fromisoformat(ev.start)
        e = datetime.fromisoformat(ev.end)
        return _as_wib(s), _as_wib(e)
    except ValueError:
        return None


async def find_free_slots(
    session: AsyncSession,
    settings: Any,
    *,
    start_dt: datetime,
    end_dt: datetime,
    duration_minutes: int = 60,
    now: datetime,
    client: CalendarClient | None = None,
) -> list[tuple[datetime, datetime]]:
    """Cari slot waktu kosong >= `duration_minutes` di dalam [start_dt, end_dt]."""
    win_start = _as_wib(start_dt)
    win_end = _as_wib(end_dt)
    if win_end <= win_start:
        raise CalendarError("waktu selesai harus setelah waktu mulai")

    events = await list_events(
        session, settings, start_dt=win_start, end_dt=win_end, now=now, client=client
    )
    busy: list[tuple[datetime, datetime]] = []
    for ev in events:
        if ev.all_day:
            # Event all-day (mis. Jatuh tempo cicilan) tidak otomatis memblokir jam kosong meeting
            continue
        bounds = _parse_event_bounds(ev)
        if bounds is None:
            continue
        bs, be = bounds
        cs, ce = max(win_start, bs), min(win_end, be)
        if cs < ce:
            busy.append((cs, ce))

    busy.sort(key=lambda x: x[0])
    merged: list[tuple[datetime, datetime]] = []
    for bs, be in busy:
        if not merged or bs > merged[-1][1]:
            merged.append((bs, be))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], be))

    min_delta = timedelta(minutes=max(1, duration_minutes))
    slots: list[tuple[datetime, datetime]] = []
    cursor = win_start
    for bs, be in merged:
        if bs - cursor >= min_delta:
            slots.append((cursor, bs))
        cursor = max(cursor, be)
    if win_end - cursor >= min_delta:
        slots.append((cursor, win_end))
    return slots


# --------------------------------------------------------------------------- sinkronisasi cicilan


@dataclass
class SyncResult:
    created: int = 0
    deleted: int = 0
    skipped: int = 0
    error: str | None = None


async def sync_installment_events(
    session: AsyncSession,
    settings: Any,
    *,
    now: datetime,
    client: CalendarClient | None = None,
) -> SyncResult:
    """Sinkronisasi satu arah & idempoten: jadwal cicilan belum lunas -> event all-day di Google Calendar.
    Hanya mengelola event yang dibuat oleh bot (extendedProperties / google_event_id)."""
    conn = await get_connection(session)
    if conn is None or conn.status != "connected" or not conn.sync_installments:
        return SyncResult()

    try:
        cli, conn, access = await _get_access_token(session, settings, client, now)
    except CalendarError as exc:
        return SyncResult(error=str(exc))

    rows = (
        await session.execute(
            select(InstallmentSchedule, InstallmentPlan)
            .join(InstallmentPlan, InstallmentPlan.id == InstallmentSchedule.plan_id)
            .order_by(InstallmentSchedule.due_date, InstallmentSchedule.id)
        )
    ).all()

    res = SyncResult()
    for sched, plan in rows:
        should_exist = plan.status == "active" and sched.paid_txn_id is None
        if should_exist:
            if sched.google_event_id:
                res.skipped += 1
                continue
            payload = {
                "summary": f"Jatuh tempo: {plan.description} {rupiah(sched.amount)}",
                "start": {"date": sched.due_date.isoformat()},
                "end": {"date": (sched.due_date + timedelta(days=1)).isoformat()},
                "extendedProperties": {
                    "private": {
                        "source": INSTALLMENT_SOURCE_TAG,
                        "schedule_id": str(sched.id),
                    }
                },
            }
            try:
                ev = await cli.create_event(access, payload, calendar_id=conn.calendar_id)
                sched.google_event_id = ev.id
                res.created += 1
            except CalendarAuthError as exc:
                await mark_revoked(session, conn, str(exc), now)
                res.error = str(exc)
                break
            except CalendarError as exc:
                res.error = str(exc)
        else:
            if sched.google_event_id:
                try:
                    await cli.delete_event(access, sched.google_event_id, calendar_id=conn.calendar_id)
                    sched.google_event_id = None
                    res.deleted += 1
                except CalendarAuthError as exc:
                    await mark_revoked(session, conn, str(exc), now)
                    res.error = str(exc)
                    break
                except CalendarError as exc:
                    res.error = str(exc)

    await session.flush()
    return res


async def delete_synced_event_ids(
    session: AsyncSession,
    settings: Any,
    event_ids: list[str],
    *,
    now: datetime,
    client: CalendarClient | None = None,
) -> int:
    """Hapus daftar google_event_id (mis. saat undo_installment menghapus plan)."""
    if not event_ids:
        return 0
    conn = await get_connection(session)
    if conn is None or conn.status != "connected":
        return 0
    try:
        cli, conn, access = await _get_access_token(session, settings, client, now)
    except CalendarError:
        return 0
    deleted = 0
    for eid in event_ids:
        try:
            await cli.delete_event(access, eid, calendar_id=conn.calendar_id)
            deleted += 1
        except CalendarError:
            pass
    return deleted
