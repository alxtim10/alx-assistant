"""Target tabungan virtual (M6.5): alokasi di akun yang ada, BUKAN transaksi."""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import record
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ, d_mon_year, mon_year, rupiah
from app.modules.finance.models import Account, GoalAllocation, SavingsGoal
from app.modules.finance.periods import PaydayCalendar


@dataclass
class GoalView:
    id: int
    name: str
    target_amount: int
    target_date: date
    account_id: int
    account_name: str
    status: str
    allocated: int
    remaining: int
    pct: int
    cycles_remaining: int
    suggested_per_cycle: int
    avg_per_cycle: int
    estimated_date: date | None
    estimated_label: str


def count_cycles_until(cal: PaydayCalendar, from_date: date, target_date: date) -> int:
    """Jumlah siklus gajian dari siklus saat ini hingga siklus yang memuat target_date (minimal 1)."""
    cur = cal.cycle_start_for(from_date)
    if target_date < from_date:
        return 1
    count = 0
    probe = cur
    for _ in range(240):
        count += 1
        _, nxt = cal.cycle_bounds(probe)
        if nxt > target_date:
            break
        probe = nxt
    return max(1, count)


async def account_earmarks(session: AsyncSession) -> dict[int, int]:
    """Total dana yang sedang disisihkan per account_id (untuk goal active & achieved)."""
    rows = (
        await session.execute(
            select(
                SavingsGoal.account_id,
                GoalAllocation.kind,
                func.coalesce(func.sum(GoalAllocation.amount), 0),
            )
            .join(GoalAllocation, GoalAllocation.goal_id == SavingsGoal.id)
            .where(SavingsGoal.status.in_(("active", "achieved")))
            .group_by(SavingsGoal.account_id, GoalAllocation.kind)
        )
    ).all()
    out: dict[int, int] = {}
    for acc_id, kind, total in rows:
        delta = int(total) if kind == "allocate" else -int(total)
        out[int(acc_id)] = out.get(int(acc_id), 0) + delta
    return {k: v for k, v in out.items() if v > 0}


async def goal_allocated_map(session: AsyncSession) -> dict[int, int]:
    rows = (
        await session.execute(
            select(
                GoalAllocation.goal_id,
                GoalAllocation.kind,
                func.coalesce(func.sum(GoalAllocation.amount), 0),
            ).group_by(GoalAllocation.goal_id, GoalAllocation.kind)
        )
    ).all()
    out: dict[int, int] = {}
    for gid, kind, total in rows:
        delta = int(total) if kind == "allocate" else -int(total)
        out[int(gid)] = out.get(int(gid), 0) + delta
    return {k: max(0, v) for k, v in out.items()}


async def _find_goal(session: AsyncSession, goal_ref: int | str) -> SavingsGoal:
    if isinstance(goal_ref, int) or (isinstance(goal_ref, str) and goal_ref.strip().lstrip("#").isdigit()):
        gid = int(str(goal_ref).strip().lstrip("#"))
        g = await session.get(SavingsGoal, gid)
        if g is None or g.status == "cancelled":
            raise svc.FinanceError(f"target tabungan #{gid} tidak ditemukan")
        return g
    key = str(goal_ref).strip().lower()
    goals = list(
        (
            await session.scalars(
                select(SavingsGoal)
                .where(SavingsGoal.status != "cancelled")
                .order_by(SavingsGoal.id)
            )
        ).all()
    )
    exact = [g for g in goals if g.name.lower() == key]
    if len(exact) == 1:
        return exact[0]
    partial = [g for g in goals if key in g.name.lower() or g.name.lower() in key]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        names = ", ".join(g.name for g in partial)
        raise svc.FinanceError(f"target tabungan ambigu ({names}); sebutkan lebih spesifik")
    avail = ", ".join(g.name for g in goals) or "belum ada target"
    raise svc.FinanceError(f"target tabungan '{goal_ref}' tidak ditemukan ({avail})")


async def create_goal(
    session: AsyncSession,
    *,
    name: str,
    target_amount: int,
    target_date: date,
    account: str | None = None,
    now: datetime,
    source: str = "telegram",
) -> tuple[SavingsGoal, Account, int, int]:
    svc._check_amount(target_amount)
    clean_name = name.strip()
    if not clean_name:
        raise svc.FinanceError("nama target tabungan wajib diisi")
    acc = await svc.resolve_account(session, account)
    if not acc.track_balance:
        raise svc.FinanceError(f"target tabungan tidak bisa dibuat di {acc.name} (saldo tidak dilacak)")

    goal = SavingsGoal(
        name=clean_name,
        target_amount=target_amount,
        target_date=target_date,
        account_id=acc.id,
        status="active",
    )
    session.add(goal)
    await session.flush()
    await record(
        session,
        module=svc.MODULE,
        action="create",
        entity="savings_goal",
        entity_id=goal.id,
        snapshot={
            "name": clean_name,
            "target_amount": target_amount,
            "target_date": target_date.isoformat(),
            "account_id": acc.id,
        },
        source=source,
        batch_id=uuid.uuid4(),
    )

    cal = await svc.get_cycle_calendar(session)
    cycles_rem = count_cycles_until(cal, now.astimezone(TZ).date(), target_date)
    suggested = math.ceil(target_amount / cycles_rem)
    return goal, acc, cycles_rem, suggested


async def allocate_to_goal(
    session: AsyncSession,
    *,
    goal: int | str,
    amount: int,
    note: str | None = None,
    now: datetime,
    source: str = "telegram",
) -> tuple[SavingsGoal, GoalAllocation, Account, int, bool]:
    """Sisihkan dana ke target tabungan (BUKAN transaksi). Tolak jika melebihi saldo bebas akun."""
    svc._check_amount(amount)
    g = await _find_goal(session, goal)
    acc = await session.get(Account, g.account_id)
    assert acc is not None

    acc_bal = await svc.current_balance(session, acc.id)
    earmarks = await account_earmarks(session)
    currently_earmarked = earmarks.get(acc.id, 0)
    free_before = acc_bal - currently_earmarked
    if currently_earmarked + amount > acc_bal:
        raise svc.FinanceError(
            f"Saldo {acc.name} tidak cukup untuk alokasi {rupiah(amount)}: "
            f"saldo total {rupiah(acc_bal)}, sudah tersisihkan {rupiah(currently_earmarked)}, "
            f"saldo bebas tinggal {rupiah(max(0, free_before))}."
        )

    today = now.astimezone(TZ).date()
    alloc = GoalAllocation(
        goal_id=g.id,
        kind="allocate",
        amount=amount,
        date=today,
        note=(note or "").strip() or None,
    )
    session.add(alloc)
    await session.flush()

    alloc_map = await goal_allocated_map(session)
    new_total = alloc_map.get(g.id, 0)
    achieved_now = False
    if g.status != "achieved" and new_total >= g.target_amount:
        g.status = "achieved"
        achieved_now = True

    await record(
        session,
        module=svc.MODULE,
        action="create",
        entity="goal_allocation",
        entity_id=alloc.id,
        snapshot={"goal_id": g.id, "kind": "allocate", "amount": amount},
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return g, alloc, acc, new_total, achieved_now


async def withdraw_from_goal(
    session: AsyncSession,
    *,
    goal: int | str,
    amount: int,
    note: str | None = None,
    now: datetime,
    source: str = "telegram",
) -> tuple[SavingsGoal, GoalAllocation, Account, int]:
    """Ambil/pakai dana yang sudah disisihkan dari target tabungan (BUKAN transaksi)."""
    svc._check_amount(amount)
    g = await _find_goal(session, goal)
    acc = await session.get(Account, g.account_id)
    assert acc is not None

    alloc_map = await goal_allocated_map(session)
    current = alloc_map.get(g.id, 0)
    if amount > current:
        raise svc.FinanceError(
            f"Dana tersisihkan di '{g.name}' hanya {rupiah(current)}, tidak cukup untuk pakai {rupiah(amount)}."
        )

    today = now.astimezone(TZ).date()
    alloc = GoalAllocation(
        goal_id=g.id,
        kind="withdraw",
        amount=amount,
        date=today,
        note=(note or "").strip() or None,
    )
    session.add(alloc)
    await session.flush()

    new_total = current - amount
    if g.status == "achieved" and new_total < g.target_amount:
        g.status = "active"

    await record(
        session,
        module=svc.MODULE,
        action="create",
        entity="goal_allocation",
        entity_id=alloc.id,
        snapshot={"goal_id": g.id, "kind": "withdraw", "amount": amount},
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return g, alloc, acc, new_total


async def undo_allocation(session: AsyncSession, alloc_id: int, *, source: str = "telegram") -> str:
    alloc = await session.get(GoalAllocation, alloc_id)
    if alloc is None:
        raise svc.FinanceError("alokasi tidak ditemukan atau sudah dibatalkan")
    g = await session.get(SavingsGoal, alloc.goal_id)
    label = f"{g.name if g else '?'} ({rupiah(alloc.amount)})"
    await record(
        session,
        module=svc.MODULE,
        action="delete",
        entity="goal_allocation",
        entity_id=alloc.id,
        snapshot={"goal_id": alloc.goal_id, "kind": alloc.kind, "amount": alloc.amount},
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.delete(alloc)
    await session.flush()
    if g is not None and g.status != "cancelled":
        alloc_map = await goal_allocated_map(session)
        cur = alloc_map.get(g.id, 0)
        g.status = "achieved" if cur >= g.target_amount else "active"
        await session.flush()
    return label


async def list_goals(
    session: AsyncSession,
    now: datetime,
    *,
    include_achieved: bool = True,
) -> list[GoalView]:
    statuses = ("active", "achieved") if include_achieved else ("active",)
    goals = list(
        (
            await session.scalars(
                select(SavingsGoal)
                .where(SavingsGoal.status.in_(statuses))
                .order_by(SavingsGoal.target_date, SavingsGoal.id)
            )
        ).all()
    )
    if not goals:
        return []

    cal = await svc.get_cycle_calendar(session)
    today = now.astimezone(TZ).date()
    accs = {a.id: a for a in await svc.load_accounts(session, active_only=False)}
    alloc_map = await goal_allocated_map(session)

    # Rata-rata alokasi 3 siklus terakhir per goal untuk perkiraan tercapai
    cur_c = cal.cycle_start_for(today)
    c_m2 = cal.shift_cycle(cur_c, -2)
    all_allocs = list(
        (
            await session.scalars(
                select(GoalAllocation).where(
                    GoalAllocation.goal_id.in_([g.id for g in goals]),
                    GoalAllocation.date >= c_m2,
                )
            )
        ).all()
    )
    by_goal_cycle: dict[int, dict[date, int]] = {}
    for a in all_allocs:
        cs = cal.cycle_start_for(a.date)
        delta = a.amount if a.kind == "allocate" else -a.amount
        gmap = by_goal_cycle.setdefault(a.goal_id, {})
        gmap[cs] = gmap.get(cs, 0) + delta

    out: list[GoalView] = []
    for g in goals:
        allocated = alloc_map.get(g.id, 0)
        remaining = max(0, g.target_amount - allocated)
        pct = min(100, int(round((allocated / g.target_amount) * 100))) if g.target_amount > 0 else 100
        cycles_rem = count_cycles_until(cal, today, g.target_date)
        suggested = math.ceil(remaining / cycles_rem) if remaining > 0 and g.status == "active" else 0

        cycle_totals = [v for v in by_goal_cycle.get(g.id, {}).values() if v > 0]
        avg_cycle = int(round(sum(cycle_totals) / len(cycle_totals))) if cycle_totals else 0

        est_date: date | None = None
        if g.status == "achieved" or remaining == 0:
            est_date = today
            est_label = "Sudah tercapai"
        elif avg_cycle > 0:
            cycles_needed = math.ceil(remaining / avg_cycle)
            est_cycle = cal.shift_cycle(cur_c, max(0, cycles_needed - 1))
            _, next_c = cal.cycle_bounds(est_cycle)
            est_date = next_c - timedelta(days=1)
            est_label = mon_year(est_date)
        else:
            est_label = "Belum bisa diperkirakan"

        acc_name = accs[g.account_id].name if g.account_id in accs else "?"
        out.append(
            GoalView(
                id=g.id,
                name=g.name,
                target_amount=g.target_amount,
                target_date=g.target_date,
                account_id=g.account_id,
                account_name=acc_name,
                status=g.status,
                allocated=allocated,
                remaining=remaining,
                pct=pct,
                cycles_remaining=cycles_rem,
                suggested_per_cycle=suggested,
                avg_per_cycle=avg_cycle,
                estimated_date=est_date,
                estimated_label=est_label,
            )
        )
    return out


async def total_suggested_for_cycle(session: AsyncSession, now: datetime) -> int:
    views = await list_goals(session, now, include_achieved=False)
    return sum(v.suggested_per_cycle for v in views if v.status == "active")


async def cancel_goal(
    session: AsyncSession, goal_id: int, *, source: str = "dashboard"
) -> str:
    g = await session.get(SavingsGoal, goal_id)
    if g is None or g.status == "cancelled":
        raise svc.FinanceError("target tabungan tidak ditemukan")
    before = {"status": g.status, "name": g.name}
    g.status = "cancelled"
    await record(
        session,
        module=svc.MODULE,
        action="delete",
        entity="savings_goal",
        entity_id=g.id,
        snapshot=before,
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return g.name


async def goal_allocations_history(session: AsyncSession, goal_id: int) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(
            select(GoalAllocation)
            .where(GoalAllocation.goal_id == goal_id)
            .order_by(GoalAllocation.date.desc(), GoalAllocation.id.desc())
            .limit(30)
        )
    ).all()
    return [
        {
            "id": a.id,
            "goal_id": a.goal_id,
            "kind": a.kind,
            "amount": a.amount,
            "date": a.date.isoformat(),
            "date_label": d_mon_year(a.date),
            "note": a.note,
        }
        for a in rows
    ]
