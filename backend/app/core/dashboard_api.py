"""Endpoint Overview & System (/api/overview, /api/system/*) untuk dashboard."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import AuditLog, record
from app.core.auth.service import get_db
from app.core.memory.models import Message, UserFact
from app.core.scheduler.engine import next_cron_time
from app.core.scheduler.models import ScheduledJob
from app.modules.finance import m6 as fin_m6
from app.modules.finance import savings as fin_sav
from app.modules.finance import service as fin_svc
from app.modules.finance.fmt import TZ, d_mon, d_mon_year, mon_year
from app.modules.finance.models import (
    Account,
    Category,
    InstallmentPlan,
    InstallmentSchedule,
    Transaction,
)
from app.modules.finance.periods import cycle_bounds, cycle_start_for
from app.modules.notes.models import Note
from app.modules.reminders.models import Reminder

router = APIRouter(prefix="/api", tags=["dashboard"])


def _now() -> datetime:
    return datetime.now(TZ)


# --------------------------------------------------------------------------- Overview


@router.get("/overview")
async def overview_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    now = _now()
    today = now.date()
    rep = await fin_svc.get_balances(session)
    this_cycle = await fin_svc.summarize(session, "this_cycle", now, type="expense")
    last_cycle = await fin_svc.summarize(session, "last_cycle", now, type="expense")

    # Tagihan cicilan 7 hari ke depan
    bills_rows = (
        await session.execute(
            select(InstallmentSchedule, InstallmentPlan, Account.name)
            .join(InstallmentPlan, InstallmentPlan.id == InstallmentSchedule.plan_id)
            .join(Account, Account.id == InstallmentPlan.account_id)
            .where(
                InstallmentPlan.status == "active",
                InstallmentSchedule.paid_txn_id.is_(None),
                InstallmentSchedule.due_date >= today,
                InstallmentSchedule.due_date <= today + timedelta(days=7),
            )
            .order_by(InstallmentSchedule.due_date, InstallmentPlan.id)
        )
    ).all()

    # Reminder 7 hari ke depan
    rem_rows = (
        await session.scalars(
            select(Reminder)
            .where(
                Reminder.deleted_at.is_(None),
                Reminder.status == "active",
                Reminder.next_run_at.is_not(None),
                Reminder.next_run_at >= now,
                Reminder.next_run_at <= now + timedelta(days=7),
            )
            .order_by(Reminder.next_run_at)
            .limit(10)
        )
    ).all()

    # 10 aktivitas terakhir
    accs = {a.id: a for a in await fin_svc.load_accounts(session, active_only=False)}
    cats = {c.id: c for c in await fin_svc.load_categories(session)}
    recent = (
        await session.scalars(
            select(Transaction)
            .where(
                Transaction.deleted_at.is_(None),
                Transaction.type.in_(("expense", "income", "transfer", "adjustment")),
            )
            .order_by(Transaction.occurred_at.desc(), Transaction.id.desc())
            .limit(10)
        )
    ).all()

    # Siklus gajian & ringkasan cicilan + seri net worth 30 hari
    cal = await fin_svc.get_cycle_calendar(session)
    cycle_start, cycle_end = cal.cycle_bounds(cal.cycle_start_for(today))

    tracked_ids = {r.account_id for r in rep.rows}
    start_30_date = today - timedelta(days=29)
    hist_start_date = min(start_30_date, cycle_start)
    hist_start_dt = datetime(hist_start_date.year, hist_start_date.month, hist_start_date.day, tzinfo=TZ)
    hist_txns = (
        await session.scalars(
            select(Transaction).where(
                Transaction.deleted_at.is_(None),
                Transaction.type.in_(("expense", "income", "transfer", "adjustment")),
                Transaction.occurred_at >= hist_start_dt,
            )
        )
    ).all()

    def _nw_effect(t: Transaction) -> int:
        if t.type == "income":
            return t.amount if t.account_id in tracked_ids else 0
        if t.type == "expense":
            return -t.amount if t.account_id in tracked_ids else 0
        if t.type == "adjustment":
            return ((t.adjust_sign or 1) * t.amount) if t.account_id in tracked_ids else 0
        if t.type == "transfer":
            out_amt = -t.amount if t.account_id in tracked_ids else 0
            in_amt = t.amount if t.to_account_id in tracked_ids else 0
            return out_amt + in_amt
        return 0

    net_worth_delta = 0
    daily_delta: dict[date, int] = {}
    for t in hist_txns:
        eff = _nw_effect(t)
        d_local = t.occurred_at.astimezone(TZ).date()
        if d_local >= cycle_start:
            net_worth_delta += eff
        daily_delta[d_local] = daily_delta.get(d_local, 0) + eff

    net_worth_series_rev: list[dict[str, Any]] = []
    running = rep.net_worth
    for i in range(30):
        d_i = today - timedelta(days=i)
        net_worth_series_rev.append({"date": d_i.isoformat(), "label": d_mon(d_i), "value": running})
        running -= daily_delta.get(d_i, 0)
    net_worth_series = list(reversed(net_worth_series_rev))

    active_plans = (
        await session.scalars(select(InstallmentPlan).where(InstallmentPlan.status == "active"))
    ).all()
    active_plan_ids = [p.id for p in active_plans]
    all_scheds: list[InstallmentSchedule] = []
    if active_plan_ids:
        all_scheds = list(
            (
                await session.scalars(
                    select(InstallmentSchedule).where(InstallmentSchedule.plan_id.in_(active_plan_ids))
                )
            ).all()
        )
    initial_total = sum(s.amount for s in all_scheds)
    paid_total = sum(s.amount for s in all_scheds if s.paid_txn_id is not None)
    unpaid_scheds = [s for s in all_scheds if s.paid_txn_id is None]
    remaining_total = sum(s.amount for s in unpaid_scheds)
    unpaid_dates = [s.due_date for s in unpaid_scheds]
    max_due = max(unpaid_dates, default=None)
    months_left = len({(d.year, d.month) for d in unpaid_dates})
    active_count = len({s.plan_id for s in unpaid_scheds})
    budgets = await fin_m6.budget_statuses(session, now)
    earmarks = await fin_sav.account_earmarks(session)
    goals = await fin_sav.list_goals(session, now)

    return {
        "net_worth": rep.net_worth,
        "net_worth_delta": net_worth_delta,
        "net_worth_series": net_worth_series,
        "assets": rep.assets,
        "debt": rep.debt,
        "payday": {
            "day": cal.payday_day,
            "effective_start": cycle_start.isoformat(),
            "days_remaining": max(0, (cycle_end - today).days),
            "cycle_days": max(1, (cycle_end - cycle_start).days),
            "elapsed_days": max(0, (today - cycle_start).days),
            "next_payday_label": d_mon(cycle_end),
        },
        "installment_summary": {
            "initial_total": initial_total,
            "paid_total": paid_total,
            "remaining_total": remaining_total,
            "months_left": months_left,
            "payoff_label": mon_year(max_due) if max_due else None,
            "active_count": active_count,
        },
        "budgets": [
            {
                "id": b.id,
                "category_id": b.category_id,
                "category_name": b.category_name,
                "limit": b.limit,
                "spent": b.spent,
                "remaining": b.remaining,
                "pct": b.pct,
            }
            for b in budgets
        ],
        "savings_goals": [
            {
                "id": g.id,
                "name": g.name,
                "account_id": g.account_id,
                "account_name": g.account_name,
                "target_amount": g.target_amount,
                "target_date": g.target_date.isoformat(),
                "allocated": g.allocated,
                "remaining": g.remaining,
                "pct": g.pct,
                "cycles_remaining": g.cycles_remaining,
                "suggested_per_cycle": g.suggested_per_cycle,
                "estimated_label": g.estimated_label,
                "status": g.status,
            }
            for g in goals
        ],
        "accounts": [
            {
                "id": r.account_id,
                "name": r.name,
                "type": r.type,
                "balance": r.balance,
                "allocated": earmarks.get(r.account_id, 0),
                "free_balance": r.balance - earmarks.get(r.account_id, 0),
            }
            for r in rep.rows
        ],
        "this_cycle": {
            "label": this_cycle.period.label,
            "total": this_cycle.total,
            "count": this_cycle.count,
            "groups": [{"name": g.name, "total": g.total, "count": g.count} for g in this_cycle.groups],
        },
        "last_cycle": {
            "label": last_cycle.period.label,
            "total": last_cycle.total,
            "count": last_cycle.count,
        },
        "upcoming_bills": [
            {
                "schedule_id": s.id,
                "plan_description": p.description,
                "account_name": acc_name,
                "due_date": s.due_date.isoformat(),
                "due_label": d_mon_year(s.due_date),
                "days_until": (s.due_date - today).days,
                "amount": s.amount,
            }
            for s, p, acc_name in bills_rows
        ],
        "upcoming_reminders": [
            {
                "id": r.id,
                "title": r.title,
                "next_run_at": r.next_run_at.isoformat() if r.next_run_at else None,
            }
            for r in rem_rows
        ],
        "recent_activity": [
            {
                "id": t.id,
                "type": t.type,
                "amount": t.amount,
                "adjust_sign": t.adjust_sign,
                "account_name": accs[t.account_id].name if t.account_id in accs else "?",
                "to_account_name": accs[t.to_account_id].name if t.to_account_id in accs else None,
                "category_name": fin_svc.category_path(cats, cats.get(t.category_id)) if t.category_id else None,
                "description": t.description,
                "occurred_at": t.occurred_at.isoformat(),
            }
            for t in recent
        ],
    }


# --------------------------------------------------------------------------- System: Trash


@router.get("/system/trash")
async def list_trash_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    items: list[dict[str, Any]] = []

    txns = (
        await session.scalars(
            select(Transaction).where(Transaction.deleted_at.is_not(None)).limit(100)
        )
    ).all()
    for t in txns:
        items.append(
            {
                "entity": "transaction",
                "id": t.id,
                "title": t.description or t.type,
                "detail": f"{t.type} · Rp{t.amount:,}".replace(",", "."),
                "deleted_at": t.deleted_at.isoformat() if t.deleted_at else None,
            }
        )

    rems = (
        await session.scalars(select(Reminder).where(Reminder.deleted_at.is_not(None)).limit(100))
    ).all()
    for r in rems:
        items.append(
            {
                "entity": "reminder",
                "id": r.id,
                "title": r.title,
                "detail": r.schedule_type,
                "deleted_at": r.deleted_at.isoformat() if r.deleted_at else None,
            }
        )

    notes = (
        await session.scalars(select(Note).where(Note.deleted_at.is_not(None)).limit(100))
    ).all()
    for n in notes:
        items.append(
            {
                "entity": "note",
                "id": n.id,
                "title": n.title,
                "detail": ", ".join(f"#{t}" for t in (n.tags or [])) or "note",
                "deleted_at": n.deleted_at.isoformat() if n.deleted_at else None,
            }
        )

    facts = (
        await session.scalars(select(UserFact).where(UserFact.deleted_at.is_not(None)).limit(100))
    ).all()
    for f in facts:
        items.append(
            {
                "entity": "user_fact",
                "id": f.id,
                "title": f.fact,
                "detail": "memori",
                "deleted_at": f.deleted_at.isoformat() if f.deleted_at else None,
            }
        )

    items.sort(key=lambda x: x["deleted_at"] or "", reverse=True)
    return {"items": items}


_TRASH_MODELS: dict[str, tuple[type, str]] = {
    "transaction": (Transaction, "finance"),
    "reminder": (Reminder, "reminders"),
    "note": (Note, "notes"),
    "user_fact": (UserFact, "memory"),
}


@router.post("/system/trash/{entity}/{item_id}/restore")
async def restore_trash_api(
    entity: Literal["transaction", "reminder", "note", "user_fact"],
    item_id: int,
    session: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    model, mod_name = _TRASH_MODELS[entity]
    row = await session.get(model, item_id)
    if row is None or row.deleted_at is None:
        raise HTTPException(status_code=404, detail="Item tidak ada di Trash")
    before = {"id": item_id, "deleted_at": row.deleted_at.isoformat()}
    row.deleted_at = None
    if hasattr(row, "updated_at"):
        row.updated_at = _now()
    await record(
        session,
        module=mod_name,
        action="restore",
        entity=entity,
        entity_id=item_id,
        snapshot=before,
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.commit()
    return {"ok": True}


@router.delete("/system/trash/{entity}/{item_id}")
async def purge_trash_item_api(
    entity: Literal["transaction", "reminder", "note", "user_fact"],
    item_id: int,
    session: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    model, mod_name = _TRASH_MODELS[entity]
    row = await session.get(model, item_id)
    if row is None or row.deleted_at is None:
        raise HTTPException(status_code=404, detail="Item tidak ada di Trash")
    if entity == "transaction":
        await session.execute(
            update(InstallmentSchedule)
            .where(InstallmentSchedule.paid_txn_id == item_id)
            .values(paid_txn_id=None)
        )
    await record(
        session,
        module=mod_name,
        action="purge",
        entity=entity,
        entity_id=item_id,
        snapshot={"id": item_id, "deleted_at": row.deleted_at.isoformat()},
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.execute(delete(model).where(model.id == item_id))
    await session.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- System: Audit Log


@router.get("/system/audit-log")
async def audit_log_api(
    module: str | None = Query(None),
    action: str | None = Query(None),
    source: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    conds = []
    if module:
        conds.append(AuditLog.module == module)
    if action:
        conds.append(AuditLog.action == action)
    if source:
        conds.append(AuditLog.source == source)

    total = int(await session.scalar(select(func.count()).select_from(AuditLog).where(*conds)) or 0)
    rows = (
        await session.scalars(
            select(AuditLog)
            .where(*conds)
            .order_by(AuditLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "at": r.at.isoformat(),
                "module": r.module,
                "action": r.action,
                "entity": r.entity,
                "entity_id": r.entity_id,
                "snapshot": r.snapshot,
                "source": r.source,
                "undone_at": r.undone_at.isoformat() if r.undone_at else None,
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# --------------------------------------------------------------------------- System: Gemini Cost


def _parse_pricing(raw: str) -> dict[str, dict[str, float]]:
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {
                str(k): {
                    "input": float(v.get("input", 0)),
                    "output": float(v.get("output", 0)),
                    "thinking": float(v.get("thinking", v.get("output", 0))),
                }
                for k, v in parsed.items()
                if isinstance(v, dict)
            }
    except Exception:  # noqa: BLE001
        pass
    return {}


@router.get("/system/gemini-cost")
async def gemini_cost_api(
    request: Request, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    settings = request.app.state.settings
    pricing = _parse_pricing(settings.gemini_pricing_json)
    rate = settings.usd_idr_rate
    cal = await fin_svc.get_cycle_calendar(session)

    rows = (
        await session.scalars(
            select(Message)
            .where(
                Message.role == "assistant",
                (
                    Message.input_tokens.is_not(None)
                    | Message.output_tokens.is_not(None)
                    | Message.thinking_tokens.is_not(None)
                ),
            )
            .order_by(Message.created_at.desc())
        )
    ).all()

    daily_map: dict[str, dict[str, Any]] = {}
    cycle_map: dict[str, dict[str, Any]] = {}
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cost_usd": 0.0, "cost_idr": 0}

    for m in rows:
        dt = m.created_at.astimezone(TZ).date()
        day_key = dt.isoformat()
        c_start = cal.cycle_start_for(dt)
        _, c_next = cal.cycle_bounds(c_start)
        c_end = c_next - timedelta(days=1)
        cycle_key = c_start.isoformat()
        cycle_label = f"Siklus {d_mon(c_start)} - {d_mon(c_end)}"

        in_t = int(m.input_tokens or 0)
        out_t = int(m.output_tokens or 0)
        thk_t = int(m.thinking_tokens or 0)
        p = pricing.get(m.model or settings.gemini_model) or next(iter(pricing.values()), {"input": 0.0, "output": 0.0, "thinking": 0.0})
        usd = (in_t * p["input"] + out_t * p["output"] + thk_t * p["thinking"]) / 1_000_000.0

        for bucket, key, extra in (
            (daily_map, day_key, {"date": day_key, "label": d_mon_year(dt)}),
            (cycle_map, cycle_key, {"cycle_start": cycle_key, "label": cycle_label}),
        ):
            b = bucket.setdefault(
                key,
                {
                    **extra,
                    "requests": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "thinking_tokens": 0,
                    "cost_usd": 0.0,
                },
            )
            b["requests"] += 1
            b["input_tokens"] += in_t
            b["output_tokens"] += out_t
            b["thinking_tokens"] += thk_t
            b["cost_usd"] += usd

        totals["requests"] += 1
        totals["input_tokens"] += in_t
        totals["output_tokens"] += out_t
        totals["thinking_tokens"] += thk_t
        totals["cost_usd"] += usd

    def _finalize(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for item in items:
            item["cost_usd"] = round(item["cost_usd"], 6)
            item["cost_idr"] = int(round(item["cost_usd"] * rate))
            out.append(item)
        return out

    totals["cost_usd"] = round(totals["cost_usd"], 6)
    totals["cost_idr"] = int(round(totals["cost_usd"] * rate))

    return {
        "pricing": pricing,
        "usd_idr_rate": rate,
        "totals": totals,
        "daily": _finalize(sorted(daily_map.values(), key=lambda x: x["date"], reverse=True)),
        "cycles": _finalize(sorted(cycle_map.values(), key=lambda x: x["cycle_start"], reverse=True)),
    }


# --------------------------------------------------------------------------- System: Settings


class SettingsPatchBody(BaseModel):
    default_account_id: int | None = None
    recap_hour: int | None = Field(None, ge=0, le=23)
    confirm_threshold_idr: int | None = Field(None, ge=0)
    gemini_model: str | None = Field(None, min_length=1, max_length=64)


@router.get("/system/settings")
async def get_system_settings_api(
    request: Request, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    settings = request.app.state.settings
    accounts = await fin_svc.load_accounts(session)
    default_acc = next((a for a in accounts if a.is_default), None)
    recap_hour = await fin_svc.get_setting(session, "recap_hour")
    threshold = await fin_svc.get_setting(session, "confirm_threshold_idr")
    model = await fin_svc.get_setting(session, "gemini_model")
    return {
        "default_account_id": default_acc.id if default_acc else None,
        "recap_hour": int(recap_hour) if recap_hour is not None else 22,
        "confirm_threshold_idr": int(threshold) if threshold is not None else settings.confirm_threshold_idr,
        "gemini_model": model or settings.gemini_model,
        "gemini_model_advisor": getattr(settings, "gemini_model_advisor", None) or settings.gemini_model,
        "payday_day": await fin_svc.get_payday(session),
        "holiday_overrides": [
            {"id": h.id, "date": h.date.isoformat(), "note": h.note}
            for h in await fin_svc.list_holiday_overrides(session)
        ],
    }


@router.patch("/system/settings")
async def patch_system_settings_api(
    body: SettingsPatchBody, request: Request, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    if body.default_account_id is not None:
        acc = await session.get(Account, body.default_account_id)
        if acc is None:
            raise HTTPException(status_code=400, detail="Akun tidak ditemukan")
        await session.execute(update(Account).values(is_default=False))
        acc.is_default = True
    if body.recap_hour is not None:
        await fin_svc.set_setting(session, "recap_hour", str(body.recap_hour))
        job = await session.get(ScheduledJob, "finance.daily_recap")
        if job is not None:
            job.cron_expr = f"0 {body.recap_hour} * * *"
            job.next_run_at = next_cron_time(job.cron_expr, now)
    if body.confirm_threshold_idr is not None:
        await fin_svc.set_setting(session, "confirm_threshold_idr", str(body.confirm_threshold_idr))
    if body.gemini_model is not None:
        await fin_svc.set_setting(session, "gemini_model", body.gemini_model.strip())

    await record(
        session,
        module="system",
        action="update",
        entity="settings",
        entity_id=None,
        snapshot=body.model_dump(exclude_none=True),
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.commit()
    return await get_system_settings_api(request, session)


# --------------------------------------------------------------------------- System: Health


@router.get("/system/health")
async def system_health_api(
    request: Request, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    settings = request.app.state.settings
    sched = getattr(request.app.state, "scheduler", None)
    jobs = (await session.scalars(select(ScheduledJob).order_by(ScheduledJob.name))).all()

    latest_backup = None
    bdir = Path(settings.backup_dir)
    if bdir.exists() and bdir.is_dir():
        dumps = sorted(bdir.glob("assistant-*.dump"), key=lambda p: p.stat().st_mtime, reverse=True)
        if dumps:
            st = dumps[0].stat()
            latest_backup = {
                "filename": dumps[0].name,
                "size_bytes": st.st_size,
                "modified_at": datetime.fromtimestamp(st.st_mtime, tz=TZ).isoformat(),
            }

    return {
        "status": "ok",
        "scheduler_last_tick": sched.last_tick_at.isoformat() if (sched and sched.last_tick_at) else None,
        "scheduler_stale": sched.is_stale() if sched else None,
        "prompt_tokens_est": getattr(request.app.state, "prompt_tokens_est", None),
        "jobs": [
            {
                "name": j.name,
                "module": j.module,
                "cron_expr": j.cron_expr,
                "next_run_at": j.next_run_at.isoformat() if j.next_run_at else None,
                "last_run_at": j.last_run_at.isoformat() if j.last_run_at else None,
                "last_status": j.last_status,
                "last_error": j.last_error,
                "enabled": j.enabled,
            }
            for j in jobs
        ],
        "latest_backup": latest_backup,
    }
