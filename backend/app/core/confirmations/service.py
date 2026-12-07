"""Konfirmasi aksi destruktif/write lewat `pending_actions` + tombol inline."""
from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.confirmations.models import PendingAction
from app.core.contracts import CallbackContext, CallbackResult, PendingRequest, Reply

PREFIX = "cfm"

ExecutorFn = Callable[[AsyncSession, dict[str, Any], datetime], Awaitable[Reply]]
_EXECUTORS: dict[str, ExecutorFn] = {}


def register_executor(action: str, fn: ExecutorFn) -> None:
    _EXECUTORS[action] = fn


def get_executor(action: str) -> ExecutorFn | None:
    return _EXECUTORS.get(action)


def _norm_dt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def create_pending(
    session: AsyncSession, req: PendingRequest, now: datetime
) -> tuple[PendingAction, Reply]:
    row = PendingAction(
        module=req.module,
        action=req.action,
        payload=req.payload,
        preview=req.preview,
        status="pending",
        created_at=now,
        expires_at=now + timedelta(minutes=req.ttl_minutes),
    )
    session.add(row)
    await session.flush()
    buttons = [
        [
            (req.confirm_label, f"{PREFIX}:ok:{row.id.hex}"),
            ("Batal", f"{PREFIX}:no:{row.id.hex}"),
        ]
    ]
    return row, Reply(req.preview, buttons)


async def on_callback(ctx: CallbackContext) -> CallbackResult:
    if len(ctx.parts) < 2 or ctx.parts[0] not in ("ok", "no"):
        return CallbackResult(answer="Tombol tidak valid")
    try:
        action_id = uuid.UUID(hex=ctx.parts[1])
    except ValueError:
        return CallbackResult(answer="Tombol tidak valid")

    row = await ctx.session.get(PendingAction, action_id)
    if row is None or row.status != "pending":
        return CallbackResult(answer="Konfirmasi sudah tidak berlaku")

    if _norm_dt(ctx.now) > _norm_dt(row.expires_at):
        row.status = "expired"
        row.resolved_at = ctx.now
        await ctx.session.commit()
        return CallbackResult(
            answer="Kadaluarsa",
            edit=Reply("⏱ Konfirmasi kadaluarsa (>10 menit). Kirim ulang perintah kalau masih perlu."),
        )

    if ctx.parts[0] == "no":
        row.status = "cancelled"
        row.resolved_at = ctx.now
        await ctx.session.commit()
        return CallbackResult(answer="Dibatalkan", edit=Reply("❌ Dibatalkan."))

    executor = get_executor(row.action)
    if executor is None:
        return CallbackResult(answer="Aksi tidak dikenal")

    reply = await executor(ctx.session, row.payload, ctx.now)
    row.status = "confirmed"
    row.resolved_at = ctx.now
    await ctx.session.commit()
    return CallbackResult(answer="Selesai", edit=reply)
