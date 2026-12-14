"""Logika domain Finance M6: cicilan baru lewat chat, budget per siklus, rencana gajian,
transaksi berulang, laporan siklus, dan insight otomatis."""
from __future__ import annotations

import calendar
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import record
from app.modules.finance import savings as sav_svc
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ, d_mon, d_mon_year, mon_year, rupiah
from app.modules.finance.models import (
    Account,
    Budget,
    Category,
    CyclePlan,
    FinanceSetting,
    InstallmentPlan,
    InstallmentSchedule,
    RecurringRule,
    Transaction,
)
from app.modules.finance.periods import PaydayCalendar, _day_in_month, _shift_month

DEFAULT_ACCOUNT_DUE_DAYS: dict[str, int] = {
    "spaylater": 11,
}
LIQUID_ACCOUNT_TYPES = ("cash", "bank", "ewallet")
DEBT_AND_CC_TYPES = ("credit_card", "paylater", "loan")


# --------------------------------------------------------------------------- A. Cicilan baru


@dataclass
class CreatedInstallment:
    needs_due_date: bool
    account_name: str
    description: str
    principal: int
    tenor_months: int
    monthly_amount: int
    monthly_fee: int
    expense_txn: Transaction | None = None
    plan: InstallmentPlan | None = None
    schedules: list[InstallmentSchedule] | None = None
    category_name: str | None = None
    budget_alerts: list[str] | None = None

    @property
    def last_due_date(self) -> date | None:
        if not self.schedules:
            return None
        return max(s.due_date for s in self.schedules)


async def resolve_account_due_day(session: AsyncSession, acc: Account) -> int | None:
    """Aturan tanggal jatuh tempo pertama per akun: finance_settings -> accounts.due_day -> default."""
    key = f"due_day:{acc.name.lower()}"
    row = await session.get(FinanceSetting, key)
    if row and row.value.isdigit():
        d = int(row.value)
        if 1 <= d <= 31:
            return d
    if acc.due_day is not None and 1 <= acc.due_day <= 31:
        return acc.due_day
    names = [acc.name.lower(), *(a.lower() for a in (acc.aliases or []))]
    for n in names:
        if n in DEFAULT_ACCOUNT_DUE_DAYS:
            return DEFAULT_ACCOUNT_DUE_DAYS[n]
    return None


async def create_installment(
    session: AsyncSession,
    *,
    description: str,
    principal: int,
    account: str,
    tenor_months: int,
    monthly_fee: int = 0,
    category: str | None = None,
    first_due_date: date | None = None,
    pay_from_account: str | None = None,
    now: datetime,
    source: str = "telegram",
    message_id: int | None = None,
) -> CreatedInstallment:
    """Buat cicilan baru: expense pokok di akun utang + installment_plan + jadwal otomatis."""
    svc._check_amount(principal)
    if tenor_months < 1 or tenor_months > 120:
        raise svc.FinanceError("tenor cicilan harus antara 1 sampai 120 bulan")
    if monthly_fee < 0:
        raise svc.FinanceError("bunga/biaya per bulan tidak boleh negatif")

    desc = description.strip()
    if not desc:
        raise svc.FinanceError("deskripsi barang cicilan wajib diisi")

    acc = await svc.resolve_account(session, account)
    today = now.astimezone(TZ).date()

    # Tentukan tanggal jatuh tempo pertama
    due_first = first_due_date
    if due_first is None:
        due_day = await resolve_account_due_day(session, acc)
        if due_day is None:
            monthly_amt = principal // tenor_months
            return CreatedInstallment(
                needs_due_date=True,
                account_name=acc.name,
                description=desc,
                principal=principal,
                tenor_months=tenor_months,
                monthly_amount=monthly_amt,
                monthly_fee=monthly_fee,
            )
        ny, nm = _shift_month(today.year, today.month, 1)
        due_first = _day_in_month(ny, nm, due_day)

    cats = await svc.load_categories(session)
    cat_name = category or "Shopping"
    try:
        cat = svc.match_category(cats, cat_name, "expense")
    except svc.FinanceError:
        cat = next(
            (c for c in cats if c.kind == "expense" and c.name.lower() in ("misc", "others")),
            next(c for c in cats if c.kind == "expense"),
        )

    pay_from_id: int | None = None
    if pay_from_account:
        pay_from_id = (await svc.resolve_account(session, pay_from_account)).id
    else:
        accounts = await svc.load_accounts(session)
        default_acc = next((a for a in accounts if a.is_default), None)
        pay_from_id = default_acc.id if default_acc else None

    # Pastikan nama plan unik untuk akun ini
    existing = await session.scalar(
        select(InstallmentPlan).where(
            InstallmentPlan.account_id == acc.id,
            InstallmentPlan.description == desc,
        )
    )
    plan_desc = desc
    if existing is not None:
        plan_desc = f"{desc} ({d_mon(today)})"

    batch_id = uuid.uuid4()
    # 1. Catat expense pokok dari akun utang/paylater
    batch = await svc.create_transactions(
        session,
        [
            svc.TxnInput(
                type="expense",
                amount=principal,
                account=acc.name,
                category=cat.name,
                description=desc,
                occurred_at=now,
            )
        ],
        now=now,
        source=source,
        message_id=message_id,
        batch_id=batch_id,
    )
    expense_txn = batch.txns[0]

    # 2. Buat installment_plan & jadwal otomatis
    base_principal = principal // tenor_months
    remainder = principal - base_principal * tenor_months

    plan = InstallmentPlan(
        account_id=acc.id,
        description=plan_desc,
        principal=principal,
        tenor_months=tenor_months,
        monthly_amount=base_principal,
        monthly_fee=monthly_fee,
        first_due_date=due_first,
        status="active",
        pay_from_account_id=pay_from_id,
        source_txn_id=expense_txn.id,
    )
    session.add(plan)
    await session.flush()

    schedules: list[InstallmentSchedule] = []
    for i in range(tenor_months):
        y, m = _shift_month(due_first.year, due_first.month, i)
        due_i = _day_in_month(y, m, due_first.day)
        part_principal = base_principal + (remainder if i == 0 else 0)
        sched = InstallmentSchedule(
            plan_id=plan.id,
            due_date=due_i,
            amount=part_principal + monthly_fee,
        )
        session.add(sched)
        schedules.append(sched)
    await session.flush()

    await record(
        session,
        module=svc.MODULE,
        action="create",
        entity="installment_plan",
        entity_id=plan.id,
        snapshot={
            "description": plan.description,
            "principal": principal,
            "tenor_months": tenor_months,
            "monthly_amount": base_principal,
            "monthly_fee": monthly_fee,
            "source_txn_id": expense_txn.id,
        },
        source=source,
        batch_id=batch_id,
    )

    alerts = await check_budget_alerts(session, now, [expense_txn])
    return CreatedInstallment(
        needs_due_date=False,
        account_name=acc.name,
        description=plan.description,
        principal=principal,
        tenor_months=tenor_months,
        monthly_amount=base_principal,
        monthly_fee=monthly_fee,
        expense_txn=expense_txn,
        plan=plan,
        schedules=schedules,
        category_name=svc.category_path({c.id: c for c in cats}, cat),
        budget_alerts=alerts,
    )


async def undo_installment(
    session: AsyncSession,
    plan_id: int,
    *,
    now: datetime,
    source: str = "telegram",
) -> str:
    """Undo cicilan baru: hapus expense + plan + seluruh jadwal sekaligus."""
    plan = await session.get(InstallmentPlan, plan_id)
    if plan is None:
        raise svc.FinanceError("cicilan tidak ditemukan atau sudah dihapus")

    batch_id = uuid.uuid4()
    desc = plan.description
    src_txn_id = plan.source_txn_id

    synced_ids = list(
        (
            await session.scalars(
                select(InstallmentSchedule.google_event_id).where(
                    InstallmentSchedule.plan_id == plan.id,
                    InstallmentSchedule.google_event_id.is_not(None),
                )
            )
        ).all()
    )
    if synced_ids:
        try:
            from app.config import get_settings
            from app.modules.calendar import service as cal_svc

            await cal_svc.delete_synced_event_ids(
                session, get_settings(), [str(x) for x in synced_ids], now=now
            )
        except Exception:  # noqa: BLE001
            pass

    await record(
        session,
        module=svc.MODULE,
        action="delete",
        entity="installment_plan",
        entity_id=plan.id,
        snapshot={
            "description": plan.description,
            "principal": plan.principal,
            "source_txn_id": src_txn_id,
        },
        source=source,
        batch_id=batch_id,
    )

    # Hapus plan (cascade ke installment_schedule)
    await session.delete(plan)
    await session.flush()

    # Soft-delete expense awal
    if src_txn_id is not None:
        txn = await session.get(Transaction, src_txn_id)
        if txn is not None and txn.deleted_at is None:
            txn.deleted_at = now
            await record(
                session,
                module=svc.MODULE,
                action="delete",
                entity="transaction",
                entity_id=txn.id,
                snapshot=svc.snapshot_txn(txn),
                source=source,
                batch_id=batch_id,
            )
            await session.flush()

    return desc


async def pay_installment_schedule(
    session: AsyncSession,
    schedule_id: int,
    *,
    from_account: str | None = None,
    now: datetime,
    source: str = "telegram",
) -> tuple[Transaction, Transaction | None, InstallmentPlan]:
    """Bayar satu jadwal cicilan: pokok -> transfer ke akun utang, bunga -> expense Fees & Interest."""
    sched = await session.get(InstallmentSchedule, schedule_id)
    if sched is None:
        raise svc.FinanceError("jadwal cicilan tidak ditemukan")
    if sched.paid_txn_id is not None:
        raise svc.FinanceError("jadwal cicilan ini sudah lunas")

    plan = await session.get(InstallmentPlan, sched.plan_id)
    assert plan is not None
    accounts = await svc.load_accounts(session, active_only=False)
    by_id = {a.id: a for a in accounts}
    dest = by_id[plan.account_id]

    if from_account:
        payer = await svc.resolve_account(session, from_account)
    elif plan.pay_from_account_id and plan.pay_from_account_id in by_id:
        payer = by_id[plan.pay_from_account_id]
    else:
        payer = next((a for a in accounts if a.is_default), None)
    if payer is None:
        raise svc.FinanceError("akun pembayar belum ditentukan")

    fee = plan.monthly_fee or 0
    if fee > 0 and sched.amount > fee:
        principal_part = sched.amount - fee
    else:
        principal_part = sched.amount
        fee = 0

    items = [
        svc.TxnInput(
            type="transfer",
            amount=max(1, principal_part),
            account=payer.name,
            to_account=dest.name,
            description=f"Bayar {plan.description}",
            occurred_at=now,
        )
    ]
    if fee > 0:
        items.append(
            svc.TxnInput(
                type="expense",
                amount=fee,
                account=payer.name,
                category="Fees & Interest",
                description=f"Bunga/biaya {plan.description}",
                occurred_at=now,
            )
        )

    batch = await svc.create_transactions(session, items, now=now, source=source)
    transfer_txn = batch.txns[0]
    fee_txn = batch.txns[1] if len(batch.txns) > 1 else None

    if sched.paid_txn_id is None:
        await svc.link_schedule(session, sched.id, transfer_txn.id)
    await session.flush()
    return transfer_txn, fee_txn, plan


# --------------------------------------------------------------------------- B. Budget per siklus


@dataclass
class BudgetStatus:
    id: int
    category_id: int
    category_name: str
    limit: int
    spent: int
    remaining: int
    pct: int


async def set_budget(
    session: AsyncSession,
    *,
    category: str,
    amount: int,
    source: str = "telegram",
) -> tuple[Budget, str]:
    svc._check_amount(amount)
    cats = await svc.load_categories(session)
    cat = svc.match_category(cats, category, "expense")
    existing = await session.scalar(select(Budget).where(Budget.category_id == cat.id))
    batch_id = uuid.uuid4()
    if existing is None:
        b = Budget(category_id=cat.id, amount=amount, active=True)
        session.add(b)
        await session.flush()
        await record(
            session,
            module=svc.MODULE,
            action="create",
            entity="budget",
            entity_id=b.id,
            snapshot=None,
            source=source,
            batch_id=batch_id,
        )
    else:
        before = {"amount": existing.amount, "active": existing.active}
        existing.amount = amount
        existing.active = True
        b = existing
        await session.flush()
        await record(
            session,
            module=svc.MODULE,
            action="update",
            entity="budget",
            entity_id=b.id,
            snapshot=before,
            source=source,
            batch_id=batch_id,
        )
    return b, svc.category_path({c.id: c for c in cats}, cat)


async def delete_budget(
    session: AsyncSession,
    *,
    category_or_id: str | int,
    source: str = "telegram",
) -> str:
    cats = await svc.load_categories(session)
    cat_map = {c.id: c for c in cats}
    budget: Budget | None = None
    if isinstance(category_or_id, int) or (isinstance(category_or_id, str) and category_or_id.isdigit()):
        budget = await session.get(Budget, int(category_or_id))
    else:
        cat = svc.match_category(cats, str(category_or_id), "expense")
        budget = await session.scalar(select(Budget).where(Budget.category_id == cat.id, Budget.active.is_(True)))
    if budget is None or not budget.active:
        raise svc.FinanceError(f"budget '{category_or_id}' tidak ditemukan")
    before = {"category_id": budget.category_id, "amount": budget.amount, "active": budget.active}
    budget.active = False
    await record(
        session,
        module=svc.MODULE,
        action="delete",
        entity="budget",
        entity_id=budget.id,
        snapshot=before,
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    c = cat_map.get(budget.category_id)
    return svc.category_path(cat_map, c) if c else str(budget.category_id)


def _cycle_datetimes(cycle_start: date, cal: PaydayCalendar) -> tuple[datetime, datetime, date]:
    s, nxt = cal.cycle_bounds(cycle_start)
    return (
        datetime(s.year, s.month, s.day, tzinfo=TZ),
        datetime(nxt.year, nxt.month, nxt.day, tzinfo=TZ),
        nxt,
    )


async def budget_statuses(
    session: AsyncSession,
    now: datetime,
    *,
    cycle_start_override: date | None = None,
    account_id: int | None = None,
) -> list[BudgetStatus]:
    """Hitung status semua budget aktif pada siklus gajian (termasuk sub-kategori & CC)."""
    cal = await svc.get_cycle_calendar(session)
    today = now.astimezone(TZ).date()
    c_start = cycle_start_override or cal.cycle_start_for(today)
    start_dt, end_dt, _ = _cycle_datetimes(c_start, cal)

    budgets = list(
        (await session.scalars(select(Budget).where(Budget.active.is_(True)).order_by(Budget.id))).all()
    )
    if not budgets:
        return []

    cats = await svc.load_categories(session)
    cat_map = {c.id: c for c in cats}
    children_map: dict[int, set[int]] = {}
    for c in cats:
        children_map.setdefault(c.id, set()).add(c.id)
        if c.parent_id is not None:
            children_map.setdefault(c.parent_id, set()).add(c.id)

    stmt = select(Transaction.category_id, func.coalesce(func.sum(Transaction.amount), 0)).where(
        Transaction.deleted_at.is_(None),
        Transaction.type == "expense",
        Transaction.occurred_at >= start_dt,
        Transaction.occurred_at < end_dt,
    )
    if account_id is not None:
        stmt = stmt.where(Transaction.account_id == account_id)
    rows = (await session.execute(stmt.group_by(Transaction.category_id))).all()
    spent_by_cat: dict[int, int] = {int(r[0]): int(r[1]) for r in rows if r[0] is not None}

    out: list[BudgetStatus] = []
    for b in budgets:
        ids = children_map.get(b.category_id, {b.category_id})
        spent = sum(spent_by_cat.get(cid, 0) for cid in ids)
        pct = int(round((spent / b.amount) * 100)) if b.amount > 0 else 0
        c = cat_map.get(b.category_id)
        name = svc.category_path(cat_map, c) if c else f"#{b.category_id}"
        out.append(
            BudgetStatus(
                id=b.id,
                category_id=b.category_id,
                category_name=name,
                limit=b.amount,
                spent=spent,
                remaining=b.amount - spent,
                pct=pct,
            )
        )
    return out


async def check_budget_alerts(
    session: AsyncSession,
    now: datetime,
    txns: list[Transaction],
) -> list[str]:
    """Cek peringatan 80% dan 100% (sekali per siklus per budget) setelah expense tercatat."""
    exp_cat_ids = {t.category_id for t in txns if t.type == "expense" and t.category_id is not None}
    if not exp_cat_ids:
        return []

    cal = await svc.get_cycle_calendar(session)
    today = now.astimezone(TZ).date()
    c_start = cal.cycle_start_for(today)

    cats = await svc.load_categories(session)
    cat_map = {c.id: c for c in cats}
    hit_ids = set(exp_cat_ids)
    for cid in list(exp_cat_ids):
        c = cat_map.get(cid)
        if c and c.parent_id is not None:
            hit_ids.add(c.parent_id)

    statuses = await budget_statuses(session, now, cycle_start_override=c_start)
    alerts: list[str] = []
    for st in statuses:
        if st.category_id not in hit_ids:
            continue
        b = await session.get(Budget, st.id)
        if b is None:
            continue
        if st.spent >= st.limit and b.warned_100_cycle != c_start:
            b.warned_100_cycle = c_start
            if b.warned_80_cycle != c_start:
                b.warned_80_cycle = c_start
            over = st.spent - st.limit
            alerts.append(
                f"🚨 Budget {st.category_name} sudah mencapai {st.pct}% "
                f"({rupiah(st.spent)} / {rupiah(st.limit)}"
                + (f", lewat {rupiah(over)}" if over > 0 else "")
                + ")"
            )
        elif st.spent * 100 >= st.limit * 80 and b.warned_80_cycle != c_start:
            b.warned_80_cycle = c_start
            alerts.append(
                f"⚠️ Budget {st.category_name} sudah {st.pct}% "
                f"({rupiah(st.spent)} / {rupiah(st.limit)}, sisa {rupiah(max(0, st.remaining))})"
            )
    if alerts:
        await session.flush()
    return alerts


# --------------------------------------------------------------------------- C. Rencana gajian


@dataclass
class CyclePlanView:
    cycle_start: date
    cycle_end: date
    period_label: str
    income_total: int
    installments_due: int
    recurring_total: int
    budget_total: int
    savings_total: int
    free_amount: int
    spent_so_far: int
    installments_paid_so_far: int
    has_snapshot: bool


async def is_salary_txn(session: AsyncSession, txn: Transaction) -> bool:
    if txn.type != "income" or txn.category_id is None:
        return False
    cat = await session.get(Category, txn.category_id)
    if cat is None:
        return False
    return cat.name.lower() in ("salary", "gaji")


async def _salary_category_ids(session: AsyncSession) -> list[int]:
    return list(
        (
            await session.scalars(
                select(Category.id).where(
                    Category.kind == "income",
                    func.lower(Category.name).in_(("salary", "gaji")),
                )
            )
        ).all()
    )


async def has_salary_in_cycle(
    session: AsyncSession, now: datetime, *, cycle_start_override: date | None = None
) -> bool:
    cal = await svc.get_cycle_calendar(session)
    today = now.astimezone(TZ).date()
    c_start = cycle_start_override or cal.cycle_start_for(today)
    start_dt, end_dt, _ = _cycle_datetimes(c_start, cal)
    salary_cats = await _salary_category_ids(session)
    if not salary_cats:
        return False
    # Rentang 3 hari sebelum hari gajian efektif (c_start) sampai akhir siklus sebelum 3 hari sebelum berikutnya
    win_start = start_dt - timedelta(days=3)
    win_end = end_dt - timedelta(days=3)
    cnt = await session.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(
            Transaction.deleted_at.is_(None),
            Transaction.type == "income",
            Transaction.category_id.in_(salary_cats),
            Transaction.occurred_at >= win_start,
            Transaction.occurred_at < win_end,
        )
    )
    return int(cnt or 0) > 0


async def _compute_plan_numbers(
    session: AsyncSession,
    c_start: date,
    cal: PaydayCalendar,
    now: datetime,
) -> tuple[int, int, int, int, int, int, int, int, date]:
    start_dt, end_dt, c_end = _cycle_datetimes(c_start, cal)
    salary_cats = await _salary_category_ids(session)

    # Salary dalam rentang [c_start - 3 hari, c_end - 3 hari) masuk ke siklus c_start
    sal_start = start_dt - timedelta(days=3)
    sal_end = end_dt - timedelta(days=3)
    sal_total = 0
    if salary_cats:
        sal_total = int(
            await session.scalar(
                select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                    Transaction.deleted_at.is_(None),
                    Transaction.type == "income",
                    Transaction.category_id.in_(salary_cats),
                    Transaction.occurred_at >= sal_start,
                    Transaction.occurred_at < sal_end,
                )
            )
            or 0
        )

    other_stmt = select(func.coalesce(func.sum(Transaction.amount), 0)).where(
        Transaction.deleted_at.is_(None),
        Transaction.type == "income",
        Transaction.occurred_at >= start_dt,
        Transaction.occurred_at < end_dt,
    )
    if salary_cats:
        other_stmt = other_stmt.where(
            Transaction.category_id.is_(None) | Transaction.category_id.not_in(salary_cats)
        )
    other_income = int(await session.scalar(other_stmt) or 0)
    income_total = sal_total + other_income

    # Cicilan jatuh tempo pada siklus ini (baik sudah dibayar maupun belum)
    sched_rows = (
        await session.execute(
            select(InstallmentSchedule.amount, InstallmentSchedule.paid_txn_id)
            .join(InstallmentPlan, InstallmentPlan.id == InstallmentSchedule.plan_id)
            .where(
                InstallmentPlan.status.in_(("active", "paid")),
                InstallmentSchedule.due_date >= c_start,
                InstallmentSchedule.due_date < c_end,
            )
        )
    ).all()
    installments_due = sum(int(r[0]) for r in sched_rows)
    installments_paid_so_far = sum(int(r[0]) for r in sched_rows if r[1] is not None)

    # Transaksi berulang aktif yang nominalnya diketahui
    recurring_total = int(
        await session.scalar(
            select(func.coalesce(func.sum(RecurringRule.amount), 0)).where(
                RecurringRule.active.is_(True),
                RecurringRule.amount.is_not(None),
            )
        )
        or 0
    )

    # Total budget aktif
    budget_total = int(
        await session.scalar(
            select(func.coalesce(func.sum(Budget.amount), 0)).where(Budget.active.is_(True))
        )
        or 0
    )

    # Total saran alokasi tabungan per siklus (M6.5)
    ref_dt = datetime(c_start.year, c_start.month, c_start.day, tzinfo=TZ)
    savings_total = await sav_svc.total_suggested_for_cycle(
        session, max(now, ref_dt) if c_start > now.astimezone(TZ).date() else now
    )

    spent_so_far = int(
        await session.scalar(
            select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                Transaction.deleted_at.is_(None),
                Transaction.type == "expense",
                Transaction.occurred_at >= start_dt,
                Transaction.occurred_at < end_dt,
            )
        )
        or 0
    )

    free_amount = income_total - installments_due - recurring_total - budget_total - savings_total
    return (
        income_total,
        installments_due,
        recurring_total,
        budget_total,
        savings_total,
        free_amount,
        spent_so_far,
        installments_paid_so_far,
        c_end,
    )


async def build_or_update_cycle_plan(
    session: AsyncSession, now: datetime, *, cycle_start_override: date | None = None
) -> CyclePlanView:
    """Buat atau perbarui snapshot rencana gajian untuk siklus berjalan/target."""
    cal = await svc.get_cycle_calendar(session)
    c_start = cycle_start_override or cal.cycle_start_for(now.astimezone(TZ).date())
    (
        income_total,
        installments_due,
        recurring_total,
        budget_total,
        savings_total,
        free_amount,
        spent_so_far,
        installments_paid,
        c_end,
    ) = await _compute_plan_numbers(session, c_start, cal, now)

    plan = await session.scalar(select(CyclePlan).where(CyclePlan.cycle_start == c_start))
    if plan is None:
        plan = CyclePlan(
            cycle_start=c_start,
            income_total=income_total,
            installments_due=installments_due,
            recurring_total=recurring_total,
            budget_total=budget_total,
            savings_total=savings_total,
            free_amount=free_amount,
        )
        session.add(plan)
    else:
        plan.income_total = income_total
        plan.installments_due = installments_due
        plan.recurring_total = recurring_total
        plan.budget_total = budget_total
        plan.savings_total = savings_total
        plan.free_amount = free_amount
    await session.flush()

    last_day = c_end - timedelta(days=1)
    return CyclePlanView(
        cycle_start=c_start,
        cycle_end=c_end,
        period_label=f"Siklus {d_mon(c_start)} - {d_mon(last_day)}",
        income_total=income_total,
        installments_due=installments_due,
        recurring_total=recurring_total,
        budget_total=budget_total,
        savings_total=savings_total,
        free_amount=free_amount,
        spent_so_far=spent_so_far,
        installments_paid_so_far=installments_paid,
        has_snapshot=True,
    )


async def get_cycle_plan_status(
    session: AsyncSession, now: datetime, *, cycle_start_override: date | None = None
) -> CyclePlanView:
    """Ambil rencana siklus berjalan (snapshot jika ada, plus realisasi sejauh ini)."""
    cal = await svc.get_cycle_calendar(session)
    c_start = cycle_start_override or cal.cycle_start_for(now.astimezone(TZ).date())
    (
        income_total,
        installments_due,
        recurring_total,
        budget_total,
        savings_total,
        free_amount,
        spent_so_far,
        installments_paid,
        c_end,
    ) = await _compute_plan_numbers(session, c_start, cal, now)
    snap = await session.scalar(select(CyclePlan).where(CyclePlan.cycle_start == c_start))
    last_day = c_end - timedelta(days=1)
    if snap is not None:
        return CyclePlanView(
            cycle_start=c_start,
            cycle_end=c_end,
            period_label=f"Siklus {d_mon(c_start)} - {d_mon(last_day)}",
            income_total=snap.income_total,
            installments_due=snap.installments_due,
            recurring_total=snap.recurring_total,
            budget_total=snap.budget_total,
            savings_total=snap.savings_total,
            free_amount=snap.free_amount,
            spent_so_far=spent_so_far,
            installments_paid_so_far=installments_paid,
            has_snapshot=True,
        )
    return CyclePlanView(
        cycle_start=c_start,
        cycle_end=c_end,
        period_label=f"Siklus {d_mon(c_start)} - {d_mon(last_day)}",
        income_total=income_total,
        installments_due=installments_due,
        recurring_total=recurring_total,
        budget_total=budget_total,
        savings_total=savings_total,
        free_amount=free_amount,
        spent_so_far=spent_so_far,
        installments_paid_so_far=installments_paid,
        has_snapshot=False,
    )


# --------------------------------------------------------------------------- D. Transaksi berulang


async def create_recurring_rule(
    session: AsyncSession,
    *,
    description: str,
    day_of_month: int,
    account: str | None = None,
    category: str | None = None,
    amount: int | None = None,
    merchant: str | None = None,
    ask_amount: bool = False,
    source: str = "telegram",
) -> tuple[RecurringRule, str, str]:
    desc = description.strip()
    if not desc:
        raise svc.FinanceError("deskripsi transaksi berulang wajib diisi")
    if day_of_month < 1 or day_of_month > 31:
        raise svc.FinanceError("tanggal berulang harus antara 1 sampai 31")
    if amount is not None:
        svc._check_amount(amount)
    if amount is None:
        ask_amount = True

    acc = await svc.resolve_account(session, account)
    cats = await svc.load_categories(session)
    cat_name = category or "Subscriptions"
    try:
        cat = svc.match_category(cats, cat_name, "expense")
    except svc.FinanceError:
        cat = next(
            (c for c in cats if c.kind == "expense" and c.name.lower() in ("misc", "others")),
            next(c for c in cats if c.kind == "expense"),
        )

    rule = RecurringRule(
        description=desc,
        merchant=(merchant or desc).strip(),
        amount=amount,
        account_id=acc.id,
        category_id=cat.id,
        day_of_month=day_of_month,
        ask_amount=ask_amount,
        active=True,
    )
    session.add(rule)
    await session.flush()
    await record(
        session,
        module=svc.MODULE,
        action="create",
        entity="recurring_rule",
        entity_id=rule.id,
        snapshot=None,
        source=source,
        batch_id=uuid.uuid4(),
    )
    return rule, acc.name, svc.category_path({c.id: c for c in cats}, cat)


async def list_recurring_rules(
    session: AsyncSession, *, active_only: bool = True
) -> list[dict[str, Any]]:
    stmt = select(RecurringRule).order_by(RecurringRule.day_of_month, RecurringRule.id)
    if active_only:
        stmt = stmt.where(RecurringRule.active.is_(True))
    rules = list((await session.scalars(stmt)).all())
    accs = {a.id: a for a in await svc.load_accounts(session, active_only=False)}
    cats = {c.id: c for c in await svc.load_categories(session)}
    return [
        {
            "id": r.id,
            "description": r.description,
            "merchant": r.merchant,
            "amount": r.amount,
            "account_id": r.account_id,
            "account_name": accs[r.account_id].name if r.account_id in accs else "?",
            "category_id": r.category_id,
            "category_name": svc.category_path(cats, cats.get(r.category_id)) if r.category_id in cats else "?",
            "day_of_month": r.day_of_month,
            "ask_amount": r.ask_amount,
            "active": r.active,
            "last_triggered_on": r.last_triggered_on.isoformat() if r.last_triggered_on else None,
        }
        for r in rules
    ]


async def delete_recurring_rule(
    session: AsyncSession,
    *,
    rule_id: int,
    source: str = "telegram",
) -> str:
    rule = await session.get(RecurringRule, rule_id)
    if rule is None or not rule.active:
        raise svc.FinanceError(f"aturan berulang #{rule_id} tidak ditemukan")
    before = {"description": rule.description, "amount": rule.amount, "day_of_month": rule.day_of_month}
    rule.active = False
    await record(
        session,
        module=svc.MODULE,
        action="delete",
        entity="recurring_rule",
        entity_id=rule.id,
        snapshot=before,
        source=source,
        batch_id=uuid.uuid4(),
    )
    await session.flush()
    return rule.description


def _rule_due_today(rule: RecurringRule, today: date) -> bool:
    last_dom = calendar.monthrange(today.year, today.month)[1]
    effective_day = min(rule.day_of_month, last_dom)
    return today.day == effective_day


async def find_similar_recent_txn(
    session: AsyncSession,
    rule: RecurringRule,
    target_date: date,
) -> Transaction | None:
    """Cek transaksi serupa (merchant/deskripsi sama, nominal sama, +-3 hari) untuk cegah dobel."""
    if rule.amount is None:
        return None
    start_dt = datetime(target_date.year, target_date.month, target_date.day, tzinfo=TZ) - timedelta(days=3)
    end_dt = datetime(target_date.year, target_date.month, target_date.day, tzinfo=TZ) + timedelta(days=4)
    cands = (
        await session.scalars(
            select(Transaction).where(
                Transaction.deleted_at.is_(None),
                Transaction.type == "expense",
                Transaction.amount == rule.amount,
                Transaction.occurred_at >= start_dt,
                Transaction.occurred_at < end_dt,
            )
        )
    ).all()
    keys = {k.strip().lower() for k in (rule.merchant, rule.description) if k and k.strip()}
    for t in cands:
        t_keys = {k.strip().lower() for k in (t.merchant, t.description) if k and k.strip()}
        if keys & t_keys or any(k in tk or tk in k for k in keys for tk in t_keys):
            return t
    return None


@dataclass
class RecurringRunResult:
    created: list[tuple[RecurringRule, Transaction, str, str, list[str]]]  # (rule, txn, acc_name, cat_name, budget_alerts)
    ask_amount_rules: list[tuple[RecurringRule, str, str]]  # (rule, acc_name, cat_name)
    skipped_duplicates: list[RecurringRule]


async def run_recurring_for_day(session: AsyncSession, now: datetime) -> RecurringRunResult:
    """Eksekusi semua recurring_rules yang jatuh tempo hari ini."""
    today = now.astimezone(TZ).date()
    rules = list(
        (
            await session.scalars(
                select(RecurringRule)
                .where(RecurringRule.active.is_(True))
                .order_by(RecurringRule.id)
            )
        ).all()
    )
    accs = {a.id: a for a in await svc.load_accounts(session, active_only=False)}
    cats = {c.id: c for c in await svc.load_categories(session)}

    created: list[tuple[RecurringRule, Transaction, str, str, list[str]]] = []
    ask_rules: list[tuple[RecurringRule, str, str]] = []
    skipped: list[RecurringRule] = []

    for rule in rules:
        if not _rule_due_today(rule, today):
            continue
        if rule.last_triggered_on == today:
            continue

        acc = accs.get(rule.account_id)
        cat = cats.get(rule.category_id)
        if acc is None or cat is None:
            continue
        cat_path = svc.category_path(cats, cat)

        if rule.ask_amount or rule.amount is None:
            rule.last_triggered_on = today
            ask_rules.append((rule, acc.name, cat_path))
            continue

        dup = await find_similar_recent_txn(session, rule, today)
        if dup is not None:
            rule.last_triggered_on = today
            skipped.append(rule)
            continue

        batch = await svc.create_transactions(
            session,
            [
                svc.TxnInput(
                    type="expense",
                    amount=rule.amount,
                    account=acc.name,
                    category=cat.name,
                    description=rule.description,
                    merchant=rule.merchant or rule.description,
                    occurred_at=now,
                )
            ],
            now=now,
            source="recurring",
        )
        txn = batch.txns[0]
        rule.last_triggered_on = today
        alerts = await check_budget_alerts(session, now, [txn])
        created.append((rule, txn, acc.name, cat_path, alerts))

    await session.flush()
    return RecurringRunResult(created=created, ask_amount_rules=ask_rules, skipped_duplicates=skipped)


# --------------------------------------------------------------------------- E. Laporan & Insight


@dataclass
class CategoryInsight:
    category: str
    current: int
    avg_prev_3: int
    pct_change: int
    direction: str  # "up" | "down"


def _shifted_cycle_start(base_cycle_start: date, cal: PaydayCalendar, offset: int) -> date:
    return cal.shift_cycle(base_cycle_start, offset)


async def _expense_by_parent_category(
    session: AsyncSession,
    start_dt: datetime,
    end_dt: datetime,
    cats: list[Category],
    account_id: int | None = None,
) -> tuple[int, dict[str, int], dict[str, int]]:
    cat_map = {c.id: c for c in cats}
    stmt = select(Transaction).where(
        Transaction.deleted_at.is_(None),
        Transaction.type == "expense",
        Transaction.occurred_at >= start_dt,
        Transaction.occurred_at < end_dt,
    )
    if account_id is not None:
        stmt = stmt.where(Transaction.account_id == account_id)
    txns = (await session.scalars(stmt)).all()
    totals: dict[str, int] = {}
    counts: dict[str, int] = {}
    grand = 0
    for t in txns:
        c = cat_map.get(t.category_id) if t.category_id else None
        if c and c.parent_id and c.parent_id in cat_map:
            name = cat_map[c.parent_id].name
        elif c:
            name = c.name
        else:
            name = "Lainnya"
        totals[name] = totals.get(name, 0) + t.amount
        counts[name] = counts.get(name, 0) + 1
        grand += t.amount
    return grand, totals, counts


async def compute_insights(
    session: AsyncSession,
    now: datetime,
    *,
    cycle_offset: int = 0,
    account_id: int | None = None,
) -> list[CategoryInsight]:
    """Kategori naik/turun > 30% dibanding rata-rata 3 siklus sebelumnya (hanya jika data >= 3 siklus)."""
    cal = await svc.get_cycle_calendar(session)
    base_start = cal.cycle_start_for(now.astimezone(TZ).date())
    cur_start = _shifted_cycle_start(base_start, cal, cycle_offset)
    cats = await svc.load_categories(session)

    cur_s, cur_e, _ = _cycle_datetimes(cur_start, cal)
    _, cur_by_cat, _ = await _expense_by_parent_category(session, cur_s, cur_e, cats, account_id)

    prev_maps: list[dict[str, int]] = []
    cycles_with_data = 0
    for back in (1, 2, 3):
        p_start = _shifted_cycle_start(cur_start, cal, -back)
        ps, pe, _ = _cycle_datetimes(p_start, cal)
        tot, by_cat, _ = await _expense_by_parent_category(session, ps, pe, cats, account_id)
        if tot > 0:
            cycles_with_data += 1
        prev_maps.append(by_cat)

    if cycles_with_data < 3:
        return []

    all_cats = set(cur_by_cat.keys())
    for pm in prev_maps:
        all_cats.update(pm.keys())

    insights: list[CategoryInsight] = []
    for name in sorted(all_cats):
        avg_prev = sum(pm.get(name, 0) for pm in prev_maps) / 3.0
        if avg_prev <= 0:
            continue
        cur_val = cur_by_cat.get(name, 0)
        pct = int(round(((cur_val - avg_prev) / avg_prev) * 100))
        if abs(pct) > 30:
            insights.append(
                CategoryInsight(
                    category=name,
                    current=cur_val,
                    avg_prev_3=int(round(avg_prev)),
                    pct_change=pct,
                    direction="up" if pct > 0 else "down",
                )
            )
    insights.sort(key=lambda x: abs(x.pct_change), reverse=True)
    return insights


async def build_cycle_report(
    session: AsyncSession,
    now: datetime,
    *,
    cycle_offset: int = 0,
    account_id: int | None = None,
) -> dict[str, Any]:
    """Satu fungsi perhitungan laporan untuk /laporan, laporan akhir siklus, dan halaman Laporan."""
    cal = await svc.get_cycle_calendar(session)
    base_start = cal.cycle_start_for(now.astimezone(TZ).date())
    c_start = _shifted_cycle_start(base_start, cal, cycle_offset)
    start_dt, end_dt, c_end = _cycle_datetimes(c_start, cal)
    last_day = c_end - timedelta(days=1)
    period_label = f"Siklus {d_mon(c_start)} - {d_mon(last_day)}"

    prev_start = _shifted_cycle_start(c_start, cal, -1)
    prev_s, prev_e, _ = _cycle_datetimes(prev_start, cal)

    cats = await svc.load_categories(session)
    accs = {a.id: a for a in await svc.load_accounts(session, active_only=False)}

    total_expense, by_cat, cnt_by_cat = await _expense_by_parent_category(
        session, start_dt, end_dt, cats, account_id
    )
    last_cycle_expense, _, _ = await _expense_by_parent_category(
        session, prev_s, prev_e, cats, account_id
    )

    inc_stmt = select(func.coalesce(func.sum(Transaction.amount), 0)).where(
        Transaction.deleted_at.is_(None),
        Transaction.type == "income",
        Transaction.occurred_at >= start_dt,
        Transaction.occurred_at < end_dt,
    )
    if account_id is not None:
        inc_stmt = inc_stmt.where(Transaction.account_id == account_id)
    total_income = int(await session.scalar(inc_stmt) or 0)

    # Cicilan terbayar di siklus ini (berdasarkan waktu transaksi bayar)
    paid_inst_stmt = (
        select(func.coalesce(func.sum(InstallmentSchedule.amount), 0))
        .join(Transaction, Transaction.id == InstallmentSchedule.paid_txn_id)
        .where(
            Transaction.deleted_at.is_(None),
            Transaction.occurred_at >= start_dt,
            Transaction.occurred_at < end_dt,
        )
    )
    if account_id is not None:
        paid_inst_stmt = paid_inst_stmt.where(Transaction.account_id == account_id)
    installments_paid = int(await session.scalar(paid_inst_stmt) or 0)

    # Beban vs Cash Flow:
    # - Beban (expense saat terjadi) = total_expense (termasuk CC & PayLater)
    # - Cash flow keluar = expense dari akun likuid (cash/bank/ewallet)
    #   + transfer dari akun likuid ke akun utang/CC
    liquid_ids = {a.id for a in accs.values() if a.type in LIQUID_ACCOUNT_TYPES}
    debt_cc_ids = {a.id for a in accs.values() if a.type in DEBT_AND_CC_TYPES}
    cf_txns = (
        await session.scalars(
            select(Transaction).where(
                Transaction.deleted_at.is_(None),
                Transaction.type.in_(("expense", "transfer")),
                Transaction.occurred_at >= start_dt,
                Transaction.occurred_at < end_dt,
            )
        )
    ).all()
    cashflow_out = 0
    for t in cf_txns:
        if account_id is not None and t.account_id != account_id:
            continue
        if t.type == "expense" and t.account_id in liquid_ids:
            cashflow_out += t.amount
        elif t.type == "transfer" and t.account_id in liquid_ids and t.to_account_id in debt_cc_ids:
            cashflow_out += t.amount

    # Tren 6 siklus terakhir per kategori (terlama -> terbaru)
    trend_6: list[dict[str, Any]] = []
    for k in range(-5, 1):
        ts_start = _shifted_cycle_start(c_start, cal, k)
        ts_dt, te_dt, te_date = _cycle_datetimes(ts_start, cal)
        t_tot, t_cats, _ = await _expense_by_parent_category(session, ts_dt, te_dt, cats, account_id)
        trend_6.append(
            {
                "cycle_start": ts_start.isoformat(),
                "label": d_mon(ts_start),
                "full_label": f"{d_mon(ts_start)} - {d_mon(te_date - timedelta(days=1))}",
                "total": t_tot,
                "by_category": t_cats,
            }
        )

    categories_sorted = [
        {"name": name, "total": tot, "count": cnt_by_cat.get(name, 0)}
        for name, tot in sorted(by_cat.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    budgets = await budget_statuses(
        session, now, cycle_start_override=c_start, account_id=account_id
    )
    insights = await compute_insights(
        session, now, cycle_offset=cycle_offset, account_id=account_id
    )
    plan_view = await get_cycle_plan_status(session, now, cycle_start_override=c_start)

    return {
        "cycle_offset": cycle_offset,
        "cycle_start": c_start.isoformat(),
        "cycle_end": c_end.isoformat(),
        "period_label": period_label,
        "total_income": total_income,
        "total_expense": total_expense,
        "last_cycle_expense": last_cycle_expense,
        "expense_delta": total_expense - last_cycle_expense,
        "installments_paid": installments_paid,
        "expense_vs_cashflow": {
            "expense_basis": total_expense,
            "cashflow_out": cashflow_out,
        },
        "categories": categories_sorted,
        "trend_6_cycles": trend_6,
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
        "insights": [
            {
                "category": ins.category,
                "current": ins.current,
                "avg_prev_3": ins.avg_prev_3,
                "pct_change": ins.pct_change,
                "direction": ins.direction,
            }
            for ins in insights
        ],
        "cycle_plan": {
            "period_label": plan_view.period_label,
            "income_total": plan_view.income_total,
            "installments_due": plan_view.installments_due,
            "recurring_total": plan_view.recurring_total,
            "budget_total": plan_view.budget_total,
            "savings_total": plan_view.savings_total,
            "free_amount": plan_view.free_amount,
            "spent_so_far": plan_view.spent_so_far,
            "installments_paid_so_far": plan_view.installments_paid_so_far,
            "has_snapshot": plan_view.has_snapshot,
        },
    }
