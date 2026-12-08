"""REST API modul Reminders untuk dashboard."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth.service import get_db
from app.modules.finance.fmt import TZ, d_mon_year
from app.modules.reminders import service as svc
from app.modules.reminders.models import Reminder, ReminderRun

router = APIRouter(prefix="/reminders", tags=["reminders"])


def _now() -> datetime:
    return datetime.now(TZ)


class CreateReminderBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    message: str | None = None
    schedule_type: Literal["once", "recurring"]
    run_at: datetime | None = None
    cron_expr: str | None = None


class UpdateReminderBody(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=200)
    message: str | None = None
    run_at: datetime | None = None
    cron_expr: str | None = None


class PauseBody(BaseModel):
    pause: bool | None = None


def _serialize_reminder(r: Reminder, now: datetime) -> dict[str, Any]:
    occ = svc.next_occurrences(r, now, count=3)
    return {
        "id": r.id,
        "title": r.title,
        "message": r.message,
        "schedule_type": r.schedule_type,
        "run_at": r.run_at.isoformat() if r.run_at else None,
        "cron_expr": r.cron_expr,
        "human_schedule": svc.human_schedule(r.schedule_type, r.run_at, r.cron_expr),
        "next_run_at": r.next_run_at.isoformat() if r.next_run_at else None,
        "next_occurrences": [
            {"iso": d.isoformat(), "label": f"{d_mon_year(d.date())} {d:%H:%M}"} for d in occ
        ],
        "last_run_at": r.last_run_at.isoformat() if r.last_run_at else None,
        "status": r.status,
    }


@router.get("")
async def list_reminders_api(
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    now = _now()
    conds = [Reminder.deleted_at.is_(None)]
    if status:
        conds.append(Reminder.status == status)
    total = int(await session.scalar(select(func.count()).select_from(Reminder).where(*conds)) or 0)
    rows = (
        await session.scalars(
            select(Reminder)
            .where(*conds)
            .order_by(Reminder.next_run_at.asc().nulls_last(), Reminder.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [_serialize_reminder(r, now) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/preview")
async def preview_cron_api(cron_expr: str = Query(...)) -> dict[str, Any]:
    now = _now()
    try:
        _, expr, _ = svc._validate_schedule("recurring", None, cron_expr, now)
    except svc.ReminderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    dummy = Reminder(
        title="",
        schedule_type="recurring",
        cron_expr=expr,
        status="active",
    )
    occ = svc.next_occurrences(dummy, now, count=3)
    return {
        "human_schedule": svc.human_schedule("recurring", None, expr),
        "next_occurrences": [
            {"iso": d.isoformat(), "label": f"{d_mon_year(d.date())} {d:%H:%M} WIB"} for d in occ
        ],
    }


@router.post("")
async def create_reminder_api(
    body: CreateReminderBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    try:
        r = await svc.create_reminder(
            session,
            title=body.title,
            message=body.message,
            schedule_type=body.schedule_type,
            run_at=body.run_at,
            cron_expr=body.cron_expr,
            now=now,
            source="dashboard",
        )
        await session.commit()
    except svc.ReminderError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"item": _serialize_reminder(r, now)}


@router.patch("/{reminder_id}")
async def update_reminder_api(
    reminder_id: int, body: UpdateReminderBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    try:
        r = await svc.update_reminder(
            session,
            reminder_id,
            title=body.title,
            message=body.message,
            run_at=body.run_at,
            cron_expr=body.cron_expr,
            now=now,
            source="dashboard",
        )
        await session.commit()
    except svc.ReminderError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"item": _serialize_reminder(r, now)}


@router.post("/{reminder_id}/pause")
async def pause_reminder_api(
    reminder_id: int, body: PauseBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    try:
        r = await svc.pause_reminder(
            session, reminder_id, pause=body.pause, now=now, source="dashboard"
        )
        await session.commit()
    except svc.ReminderError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"item": _serialize_reminder(r, now)}


@router.delete("/{reminder_id}")
async def delete_reminder_api(
    reminder_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    try:
        await svc.delete_reminder(session, reminder_id, now=_now(), source="dashboard")
        await session.commit()
    except svc.ReminderError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {"ok": True}


@router.get("/{reminder_id}/runs")
async def list_reminder_runs_api(
    reminder_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    rows = (
        await session.scalars(
            select(ReminderRun)
            .where(ReminderRun.reminder_id == reminder_id)
            .order_by(ReminderRun.ran_at.desc())
            .limit(30)
        )
    ).all()
    return {
        "items": [
            {
                "id": run.id,
                "ran_at": run.ran_at.isoformat(),
                "result": run.result,
                "output": run.output,
            }
            for run in rows
        ]
    }
