"""Logika bisnis Finance. Semua nominal integer (rupiah). Saldo tidak pernah disimpan:
selalu dibaca dari view `account_balances`."""
from __future__ import annotations

import calendar
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import AuditLog, record
from app.modules.finance.fmt import TZ
from app.modules.finance.models import (
    DEBT_TYPES,
    Account,
    Category,
    FinanceSetting,
    Holding,
    HolidayOverride,
    InstallmentPlan,
    InstallmentSchedule,
    MerchantRule,
    Transaction,
)
from app.modules.finance.periods import PaydayCalendar, Period, resolve_period

MODULE = "finance"
DEFAULT_PAYDAY = 25
MAX_AMOUNT = 10**13


class FinanceError(Exception):
    """Kesalahan yang aman ditampilkan ke LLM/pengguna (input tidak valid, data tidak ada)."""


# --------------------------------------------------------------------------- settings


async def get_setting(session: AsyncSession, key: str) -> str | None:
    row = await session.get(FinanceSetting, key)
    return row.value if row else None


async def set_setting(session: AsyncSession, key: str, value: str) -> None:
    row = await session.get(FinanceSetting, key)
    if row:
        row.value = value
    else:
        session.add(FinanceSetting(key=key, value=value))


async def get_payday(session: AsyncSession) -> int:
    v = await get_setting(session, "payday_day")
    return int(v) if v else DEFAULT_PAYDAY


async def list_holiday_overrides(session: AsyncSession) -> list[HolidayOverride]:
    return list(
        (await session.scalars(select(HolidayOverride).order_by(HolidayOverride.date))).all()
    )


async def add_holiday_override(
    session: AsyncSession, d: date, note: str = "Cuti bersama", *, source: str = "dashboard"
) -> HolidayOverride:
    row = await session.scalar(select(HolidayOverride).where(HolidayOverride.date == d))
    clean_note = note.strip() or "Cuti bersama"
    if row is None:
        row = HolidayOverride(date=d, note=clean_note)
        session.add(row)
        await session.flush()
        await record(
            session, module=MODULE, action="create", entity="holiday_override",
            entity_id=row.id, snapshot={"date": d.isoformat(), "note": clean_note},
            source=source, batch_id=uuid.uuid4(),
        )
    else:
        before = {"date": row.date.isoformat(), "note": row.note}
        row.note = clean_note
        await session.flush()
        await record(
            session, module=MODULE, action="update", entity="holiday_override",
            entity_id=row.id, snapshot=before, source=source, batch_id=uuid.uuid4(),
        )
    return row


async def delete_holiday_override(
    session: AsyncSession, override_id: int, *, source: str = "dashboard"
) -> None:
    row = await session.get(HolidayOverride, override_id)
    if row is None:
        raise FinanceError("tanggal override tidak ditemukan")
    before = {"date": row.date.isoformat(), "note": row.note}
    await session.delete(row)
    await record(
        session, module=MODULE, action="delete", entity="holiday_override",
        entity_id=override_id, snapshot=before, source=source, batch_id=uuid.uuid4(),
    )


async def get_cycle_calendar(session: AsyncSession) -> PaydayCalendar:
    payday_day = await get_payday(session)
    overrides = (await session.scalars(select(HolidayOverride.date))).all()
    return PaydayCalendar(payday_day=payday_day, extra_holidays=frozenset(overrides))


# --------------------------------------------------------------------------- lookups


async def load_accounts(session: AsyncSession, *, active_only: bool = True) -> list[Account]:
    stmt = select(Account).order_by(Account.id)
    if active_only:
        stmt = stmt.where(Account.is_active.is_(True))
    return list((await session.scalars(stmt)).all())


async def load_categories(session: AsyncSession) -> list[Category]:
    return list((await session.scalars(select(Category).order_by(Category.id))).all())


def match_account(accounts: list[Account], name: str) -> Account:
    key = name.strip().lower()
    for a in accounts:
        if a.name.lower() == key or key in [x.lower() for x in (a.aliases or [])]:
            return a
    valid = ", ".join(a.name for a in accounts)
    raise FinanceError(f"akun tidak dikenal: {name!r}. Akun yang ada: {valid}")


async def resolve_account(session: AsyncSession, name: str | None) -> Account:
    accounts = await load_accounts(session)
    if name is None or not name.strip():
        default = next((a for a in accounts if a.is_default), None)
        if default is None:
            raise FinanceError("belum ada akun default; sebutkan akunnya")
        return default
    return match_account(accounts, name)


def _norm_cat(s: str) -> str:
    return re.sub(r"\s*\(.*?\)", "", s).strip().lower()


def match_category(cats: list[Category], name: str, kind: str) -> Category:
    by_id = {c.id: c for c in cats}
    parts = [p.strip() for p in re.split(r"[›>]", name) if p.strip()]
    if not parts:
        raise FinanceError("kategori kosong")
    leaf, parent = parts[-1], (parts[-2] if len(parts) > 1 else None)
    found = [
        c for c in cats
        if c.kind == kind and (c.name.lower() == leaf.lower() or _norm_cat(c.name) == _norm_cat(leaf))
    ]  # fmt: skip
    if parent:
        found = [
            c for c in found
            if c.parent_id and _norm_cat(by_id[c.parent_id].name) == _norm_cat(parent)
        ]  # fmt: skip
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        raise FinanceError(f"kategori ambigu: {name!r}; tulis lengkap, mis. 'Induk › Anak'")
    raise FinanceError(
        f"kategori {kind} tidak dikenal: {name!r}. Daftar: {category_listing(cats, kind)}"
    )


def category_path(cats_by_id: dict[int, Category], c: Category | None) -> str:
    if c is None:
        return ""
    if c.parent_id and c.parent_id in cats_by_id:
        return f"{cats_by_id[c.parent_id].name} › {c.name}"
    return c.name


def category_listing(cats: list[Category], kind: str) -> str:
    roots = [c for c in cats if c.kind == kind and c.parent_id is None]
    out = []
    for r in roots:
        kids = [c.name for c in cats if c.parent_id == r.id]
        out.append(f"{r.name} › [{', '.join(kids)}]" if kids else r.name)
    return ", ".join(out)


# --------------------------------------------------------------------------- merchant rules


def normalize_pattern(merchant: str | None, description: str | None) -> str | None:
    raw = (merchant or "").strip() or (description or "").strip()
    if not raw:
        return None
    norm = re.sub(r"[^a-z0-9]+", " ", raw.lower()).strip()
    return norm[:128] or None


async def find_merchant_rule(session: AsyncSession, pattern: str) -> MerchantRule | None:
    return await session.scalar(select(MerchantRule).where(MerchantRule.pattern == pattern))


async def upsert_merchant_rule(
    session: AsyncSession,
    pattern: str,
    category_id: int,
    *,
    account_id: int | None = None,
    now: datetime,
) -> MerchantRule:
    rule = await find_merchant_rule(session, pattern)
    if rule is None:
        rule = MerchantRule(
            pattern=pattern,
            category_id=category_id,
            account_id=account_id,
            created_at=now,
            updated_at=now,
        )
        session.add(rule)
    else:
        rule.category_id = category_id
        if account_id is not None:
            rule.account_id = account_id
        rule.updated_at = now
    await session.flush()
    return rule


# --------------------------------------------------------------------------- snapshots


def snapshot_txn(t: Transaction) -> dict[str, Any]:
    return {
        "id": t.id, "type": t.type, "amount": t.amount, "adjust_sign": t.adjust_sign,
        "account_id": t.account_id, "to_account_id": t.to_account_id,
        "category_id": t.category_id, "description": t.description, "merchant": t.merchant,
        "occurred_at": t.occurred_at.isoformat(),
        "deleted_at": t.deleted_at.isoformat() if t.deleted_at else None,
    }  # fmt: skip


_RESTORE_FIELDS = (
    "amount", "account_id", "to_account_id", "category_id", "description", "merchant",
)  # fmt: skip


# --------------------------------------------------------------------------- create


@dataclass
class TxnInput:
    type: str  # expense | income | transfer
    amount: int
    account: str | None = None
    to_account: str | None = None
    category: str | None = None
    description: str | None = None
    merchant: str | None = None
    occurred_at: datetime | None = None


@dataclass
class InstallmentOutcome:
    txn_id: int
    status: str  # matched | choose | none
    plan_desc: str = ""
    due: date | None = None
    remaining: int = 0
    choices: list[tuple[int, str, date]] = field(default_factory=list)  # (schedule_id, desc, due)


@dataclass
class CreatedBatch:
    batch_id: uuid.UUID
    txns: list[Transaction]
    installments: list[InstallmentOutcome]
    warnings: list[str]


def _check_amount(amount: int) -> None:
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise FinanceError("amount harus bilangan bulat rupiah")
    if amount <= 0 or amount > MAX_AMOUNT:
        raise FinanceError(f"amount di luar batas wajar: {amount}")


async def create_transactions(
    session: AsyncSession,
    items: list[TxnInput],
    *,
    now: datetime,
    source: str = "telegram",
    message_id: int | None = None,
    batch_id: uuid.UUID | None = None,
) -> CreatedBatch:
    if not items:
        raise FinanceError("items kosong")
    batch_id = batch_id or uuid.uuid4()
    accounts = await load_accounts(session)
    cats = await load_categories(session)
    default = next((a for a in accounts if a.is_default), None)
    txns: list[Transaction] = []
    warnings: list[str] = []

    for i, it in enumerate(items, start=1):
        tag = f"item {i}"
        try:
            _check_amount(it.amount)
            if it.type not in ("expense", "income", "transfer"):
                raise FinanceError(f"type tidak valid: {it.type!r}")
            if it.account:
                acc = match_account(accounts, it.account)
            elif default:
                acc = default
            else:
                raise FinanceError("belum ada akun default; sebutkan akunnya")
            to_acc = None
            cat = None
            if it.type == "transfer":
                if not it.to_account:
                    raise FinanceError("transfer wajib punya to_account")
                to_acc = match_account(accounts, it.to_account)
                if to_acc.id == acc.id:
                    raise FinanceError("akun asal dan tujuan transfer sama")
            else:
                if it.to_account:
                    raise FinanceError("to_account hanya untuk transfer")
                if not it.category:
                    raise FinanceError(f"category wajib untuk {it.type}")
                cat = match_category(cats, it.category, it.type)
                pat = normalize_pattern(it.merchant, it.description)
                if pat:
                    rule = await find_merchant_rule(session, pat)
                    if rule is not None:
                        rule_cat = next((c for c in cats if c.id == rule.category_id), None)
                        if rule_cat is not None and rule_cat.kind == it.type:
                            cat = rule_cat
        except FinanceError as exc:
            raise FinanceError(f"{tag}: {exc}") from exc

        occurred = (it.occurred_at or now)
        if occurred.tzinfo is None:
            occurred = occurred.replace(tzinfo=TZ)
        txn = Transaction(
            type=it.type, amount=it.amount, account_id=acc.id,
            to_account_id=to_acc.id if to_acc else None,
            category_id=cat.id if cat else None,
            description=(it.description or "").strip() or None,
            merchant=(it.merchant or "").strip() or None,
            occurred_at=occurred, source=source, message_id=message_id,
        )  # fmt: skip
        session.add(txn)
        await session.flush()
        await record(
            session, module=MODULE, action="create", entity="transaction", entity_id=txn.id,
            snapshot=None, source=source, batch_id=batch_id,
        )  # fmt: skip
        txns.append(txn)

        for a in (acc, to_acc):
            if a and a.track_balance and a.opening_balance_at:
                start = datetime(
                    a.opening_balance_at.year, a.opening_balance_at.month,
                    a.opening_balance_at.day, tzinfo=TZ,
                )  # fmt: skip
                if occurred < start:
                    warnings.append(
                        f"#{txn.id} bertanggal sebelum tracking {a.name} dimulai "
                        f"({a.opening_balance_at:%d-%m-%Y}); tidak dihitung ke saldo"
                    )

    outcomes: list[InstallmentOutcome] = []
    for txn in txns:
        if txn.type == "transfer":
            to_acc = next(a for a in accounts if a.id == txn.to_account_id)
            if to_acc.type in DEBT_TYPES:
                outcomes.append(await match_installment(session, txn))
    return CreatedBatch(batch_id, txns, outcomes, warnings)


# --------------------------------------------------------------------------- cicilan


async def _plan_desc(session: AsyncSession, plan_id: int) -> str:
    plan = await session.get(InstallmentPlan, plan_id)
    return plan.description if plan else "?"


async def _unpaid_count(session: AsyncSession, plan_id: int) -> int:
    return int(
        await session.scalar(
            select(func.count()).select_from(InstallmentSchedule).where(
                InstallmentSchedule.plan_id == plan_id, InstallmentSchedule.paid_txn_id.is_(None)
            )
        )
        or 0
    )


async def match_installment(session: AsyncSession, txn: Transaction) -> InstallmentOutcome:
    """Pembayaran ke akun utang: tandai jadwal terdekat yang belum lunas dengan nominal cocok.
    Per plan diambil satu jadwal (paling awal). Satu kandidat -> otomatis; lebih -> tanya."""
    plans = (
        await session.scalars(
            select(InstallmentPlan).where(
                InstallmentPlan.account_id == txn.to_account_id,
                InstallmentPlan.status == "active",
            ).order_by(InstallmentPlan.id)
        )
    ).all()  # fmt: skip
    cands: list[InstallmentSchedule] = []
    for p in plans:
        accepted = [txn.amount]
        if p.monthly_fee and p.monthly_fee > 0:
            accepted.append(txn.amount + p.monthly_fee)
        row = await session.scalar(
            select(InstallmentSchedule).where(
                InstallmentSchedule.plan_id == p.id,
                InstallmentSchedule.paid_txn_id.is_(None),
                InstallmentSchedule.amount.in_(accepted),
            ).order_by(InstallmentSchedule.due_date).limit(1)
        )  # fmt: skip
        if row:
            cands.append(row)
    if not cands:
        return InstallmentOutcome(txn.id, "none")
    if len(cands) == 1:
        return await link_schedule(session, cands[0].id, txn.id)
    cands.sort(key=lambda r: (r.due_date, r.plan_id))
    return InstallmentOutcome(
        txn.id,
        "choose",
        choices=[(r.id, await _plan_desc(session, r.plan_id), r.due_date) for r in cands],
    )


async def link_schedule(session: AsyncSession, schedule_id: int, txn_id: int) -> InstallmentOutcome:
    row = await session.get(InstallmentSchedule, schedule_id)
    if row is None:
        raise FinanceError("jadwal cicilan tidak ditemukan")
    if row.paid_txn_id is not None and row.paid_txn_id != txn_id:
        raise FinanceError("jadwal itu sudah ditandai lunas")
    row.paid_txn_id = txn_id
    await session.flush()
    remaining = await _unpaid_count(session, row.plan_id)
    plan = await session.get(InstallmentPlan, row.plan_id)
    assert plan is not None
    if remaining == 0:
        plan.status = "paid"
    return InstallmentOutcome(txn_id, "matched", plan.description, row.due_date, remaining)


async def release_links(session: AsyncSession, txn_id: int) -> list[int]:
    """Kosongkan paid_txn_id yang menunjuk transaksi ini (dipakai saat hapus/undo/edit)."""
    rows = (
        await session.scalars(
            select(InstallmentSchedule).where(InstallmentSchedule.paid_txn_id == txn_id)
        )
    ).all()
    ids = []
    for r in rows:
        r.paid_txn_id = None
        ids.append(r.id)
        plan = await session.get(InstallmentPlan, r.plan_id)
        if plan and plan.status == "paid":
            plan.status = "active"
    await session.flush()
    return ids


@dataclass
class PlanView:
    plan: InstallmentPlan
    account_name: str
    unpaid: list[InstallmentSchedule]

    @property
    def remaining_count(self) -> int:
        return len(self.unpaid)

    @property
    def remaining_total(self) -> int:
        return sum(r.amount for r in self.unpaid)

    @property
    def last_due(self) -> date | None:
        return max((r.due_date for r in self.unpaid), default=None)

    @property
    def next_due(self) -> InstallmentSchedule | None:
        return min(self.unpaid, key=lambda r: r.due_date, default=None)

    @property
    def uniform_amount(self) -> int | None:
        amounts = {r.amount for r in self.unpaid}
        return amounts.pop() if len(amounts) == 1 else None


async def list_installments(session: AsyncSession, account: str | None = None) -> list[PlanView]:
    stmt = (
        select(InstallmentPlan, Account.name)
        .join(Account, Account.id == InstallmentPlan.account_id)
        .where(InstallmentPlan.status == "active")
        .order_by(InstallmentPlan.id)
    )
    if account:
        acc = await resolve_account(session, account)
        stmt = stmt.where(InstallmentPlan.account_id == acc.id)
    views = []
    for plan, acc_name in (await session.execute(stmt)).all():
        unpaid = (
            await session.scalars(
                select(InstallmentSchedule).where(
                    InstallmentSchedule.plan_id == plan.id,
                    InstallmentSchedule.paid_txn_id.is_(None),
                ).order_by(InstallmentSchedule.due_date)
            )
        ).all()  # fmt: skip
        if unpaid:
            views.append(PlanView(plan, acc_name, list(unpaid)))
    return views


def installment_projection(views: list[PlanView]) -> list[tuple[date, int]]:
    """Total cicilan per bulan (tanggal 1 tiap bulan) sampai semua lunas, bulan kosong ikut."""
    totals: dict[tuple[int, int], int] = {}
    for v in views:
        for r in v.unpaid:
            k = (r.due_date.year, r.due_date.month)
            totals[k] = totals.get(k, 0) + r.amount
    if not totals:
        return []
    (y, m), (ly, lm) = min(totals), max(totals)
    out = []
    while (y, m) <= (ly, lm):
        out.append((date(y, m, 1), totals.get((y, m), 0)))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def add_months(d: date, n: int, anchor_day: int | None = None) -> date:
    idx = d.year * 12 + (d.month - 1) + n
    y, m = idx // 12, idx % 12 + 1
    return date(y, m, min(anchor_day or d.day, calendar.monthrange(y, m)[1]))


# --------------------------------------------------------------------------- baca


async def get_transaction(session: AsyncSession, txn_id: int, *, include_deleted=False) -> Transaction:
    t = await session.get(Transaction, txn_id)
    if t is None or (t.deleted_at is not None and not include_deleted):
        raise FinanceError(f"transaksi #{txn_id} tidak ditemukan")
    return t


async def last_transaction(session: AsyncSession) -> Transaction:
    t = await session.scalar(
        select(Transaction).where(Transaction.deleted_at.is_(None)).order_by(Transaction.id.desc()).limit(1)
    )
    if t is None:
        raise FinanceError("belum ada transaksi")
    return t


async def resolve_target(session: AsyncSession, target: int | str) -> Transaction:
    if target == "last":
        return await last_transaction(session)
    return await get_transaction(session, int(target))


@dataclass
class BalanceRow:
    account_id: int
    name: str
    type: str
    balance: int


@dataclass
class BalanceReport:
    rows: list[BalanceRow]

    @property
    def net_worth(self) -> int:
        return sum(r.balance for r in self.rows)

    @property
    def debt(self) -> int:
        """Total utang: jumlah saldo negatif akun paylater/pinjaman (positif)."""
        return -sum(r.balance for r in self.rows if r.type in DEBT_TYPES and r.balance < 0)

    @property
    def assets(self) -> int:
        return sum(r.balance for r in self.rows if r.type not in DEBT_TYPES)


async def get_balances(session: AsyncSession, account: str | None = None) -> BalanceReport:
    q = (
        "SELECT b.account_id, b.name, b.type, b.balance FROM account_balances b "
        "JOIN accounts a ON a.id = b.account_id WHERE a.is_active "
    )
    params: dict[str, Any] = {}
    if account:
        acc = await resolve_account(session, account)
        if not acc.track_balance:
            raise FinanceError(f"saldo {acc.name} tidak dilacak (kartu kredit)")
        q += "AND b.account_id = :aid "
        params["aid"] = acc.id
    q += "ORDER BY b.account_id"
    res = await session.execute(text(q), params)
    return BalanceReport([BalanceRow(r[0], r[1], r[2], int(r[3])) for r in res.all()])


async def current_balance(session: AsyncSession, account_id: int) -> int:
    v = await session.scalar(
        text("SELECT balance FROM account_balances WHERE account_id = :a"), {"a": account_id}
    )
    return int(v) if v is not None else 0


# --------------------------------------------------------------------------- ringkasan


@dataclass
class SummaryGroup:
    name: str
    total: int
    count: int


@dataclass
class Summary:
    period: Period
    type: str
    total: int
    count: int
    groups: list[SummaryGroup]


def _category_filter_ids(cats: list[Category], name: str, kind: str) -> set[int]:
    c = match_category(cats, name, kind)
    ids = {c.id}
    ids.update(x.id for x in cats if x.parent_id == c.id)
    return ids


async def _query_txns(
    session: AsyncSession, period: Period, *, types: tuple[str, ...], cat_ids: set[int] | None,
    account_id: int | None,
) -> list[Transaction]:  # fmt: skip
    stmt = select(Transaction).where(
        Transaction.deleted_at.is_(None),
        Transaction.occurred_at >= period.start,
        Transaction.occurred_at < period.end,
        Transaction.type.in_(types),
    )
    if cat_ids is not None:
        stmt = stmt.where(Transaction.category_id.in_(cat_ids))
    if account_id is not None:
        stmt = stmt.where(or_(Transaction.account_id == account_id, Transaction.to_account_id == account_id))
    return list((await session.scalars(stmt.order_by(Transaction.occurred_at, Transaction.id))).all())


async def summarize(
    session: AsyncSession,
    period_spec: str,
    now: datetime,
    *,
    type: str = "expense",
    category: str | None = None,
    account: str | None = None,
    group_by: str = "parent_category",
) -> Summary:
    try:
        period = resolve_period(period_spec, now, await get_cycle_calendar(session))
    except ValueError as exc:
        raise FinanceError(str(exc)) from exc
    cats = await load_categories(session)
    by_id = {c.id: c for c in cats}
    cat_ids = _category_filter_ids(cats, category, type) if category else None
    acc = await resolve_account(session, account) if account else None
    txns = await _query_txns(session, period, types=(type,), cat_ids=cat_ids, account_id=acc.id if acc else None)
    accounts = {a.id: a.name for a in await load_accounts(session, active_only=False)}

    def key(t: Transaction) -> str:
        c = by_id.get(t.category_id) if t.category_id else None
        if group_by == "category":
            return category_path(by_id, c) or "(tanpa kategori)"
        if group_by == "parent_category":
            if c is None:
                return "(tanpa kategori)"
            return by_id[c.parent_id].name if c.parent_id else c.name
        if group_by == "account":
            return accounts.get(t.account_id, "?")
        if group_by == "day":
            return t.occurred_at.astimezone(TZ).date().isoformat()
        if group_by == "merchant":
            return t.merchant or t.description or "(tanpa nama)"
        return "total"

    groups: dict[str, SummaryGroup] = {}
    for t in txns:
        g = groups.setdefault(key(t), SummaryGroup(key(t), 0, 0))
        g.total += t.amount
        g.count += 1
    ordered = sorted(groups.values(), key=lambda g: (-g.total, g.name))
    if group_by == "day":
        ordered = sorted(groups.values(), key=lambda g: g.name)
    return Summary(period, type, sum(t.amount for t in txns), len(txns), ordered)


async def list_transactions(
    session: AsyncSession,
    period_spec: str,
    now: datetime,
    *,
    type: str | None = None,
    category: str | None = None,
    account: str | None = None,
    text_query: str | None = None,
    limit: int = 20,
) -> tuple[Period, list[Transaction]]:
    try:
        period = resolve_period(period_spec, now, await get_cycle_calendar(session))
    except ValueError as exc:
        raise FinanceError(str(exc)) from exc
    cats = await load_categories(session)
    types = (type,) if type else ("expense", "income", "transfer", "adjustment")
    cat_ids = None
    if category:
        kind = "income" if type == "income" else "expense"
        cat_ids = _category_filter_ids(cats, category, kind)
    acc = await resolve_account(session, account) if account else None
    rows = await _query_txns(session, period, types=types, cat_ids=cat_ids, account_id=acc.id if acc else None)
    if text_query:
        q = text_query.lower()
        rows = [r for r in rows if q in (r.description or "").lower() or q in (r.merchant or "").lower()]
    return period, rows[-limit:]


# --------------------------------------------------------------------------- edit


async def edit_transaction(
    session: AsyncSession,
    target: int | str,
    fields: dict[str, Any],
    *,
    now: datetime,
    source: str = "telegram",
) -> tuple[Transaction, dict[str, Any], uuid.UUID]:
    """Ubah transaksi. Mengembalikan (txn, snapshot_sebelum, batch_id)."""
    t = await resolve_target(session, target)
    if t.type in ("adjustment", "valuation"):
        raise FinanceError(f"{t.type} tidak bisa diedit; pakai set_balance atau Undo")
    if not fields:
        raise FinanceError("tidak ada field yang diubah")
    before = snapshot_txn(t)
    accounts = await load_accounts(session)
    cats = await load_categories(session)

    if "amount" in fields:
        _check_amount(fields["amount"])
        t.amount = fields["amount"]
    if fields.get("account"):
        t.account_id = match_account(accounts, fields["account"]).id
    if fields.get("to_account"):
        if t.type != "transfer":
            raise FinanceError("to_account hanya untuk transfer")
        t.to_account_id = match_account(accounts, fields["to_account"]).id
    if fields.get("category"):
        if t.type == "transfer":
            raise FinanceError("transfer tidak punya kategori")
        t.category_id = match_category(cats, fields["category"], t.type).id
    if "description" in fields and fields["description"] is not None:
        t.description = fields["description"].strip() or None
    if "merchant" in fields and fields["merchant"] is not None:
        t.merchant = fields["merchant"].strip() or None
    if fields.get("occurred_at"):
        occ = fields["occurred_at"]
        t.occurred_at = occ if occ.tzinfo else occ.replace(tzinfo=TZ)
    if t.type == "transfer" and t.to_account_id == t.account_id:
        raise FinanceError("akun asal dan tujuan transfer sama")

    released: list[int] = []
    if t.type == "transfer" and (t.amount != before["amount"] or t.to_account_id != before["to_account_id"]):
        released = await release_links(session, t.id)
    before["schedule_ids"] = released
    t.updated_at = now
    if fields.get("category") and t.type in ("expense", "income") and t.category_id is not None:
        pat = normalize_pattern(t.merchant, t.description)
        if pat:
            await upsert_merchant_rule(session, pat, t.category_id, now=now)
    batch = uuid.uuid4()
    await record(
        session, module=MODULE, action="update", entity="transaction", entity_id=t.id,
        snapshot=before, source=source, batch_id=batch,
    )  # fmt: skip
    await session.flush()
    return t, before, batch


async def set_category(session: AsyncSession, txn_id: int, category_id: int, *, now: datetime) -> Transaction:
    t = await get_transaction(session, txn_id)
    if t.type not in ("expense", "income"):
        raise FinanceError("transaksi ini tidak punya kategori")
    cat = await session.get(Category, category_id)
    if cat is None or cat.kind != t.type:
        raise FinanceError("kategori tidak cocok")
    before = snapshot_txn(t)
    t.category_id = cat.id
    t.updated_at = now
    pat = normalize_pattern(t.merchant, t.description)
    if pat:
        await upsert_merchant_rule(session, pat, cat.id, now=now)
    await record(
        session, module=MODULE, action="update", entity="transaction", entity_id=t.id,
        snapshot=before, source="telegram", batch_id=uuid.uuid4(),
    )  # fmt: skip
    await session.flush()
    return t


# --------------------------------------------------------------------------- delete


@dataclass
class BulkDeletePreview:
    period: Period
    txns: list[Transaction]
    total: int
    balance_impacts: list[tuple[str, int]]
    filter_summary: str


def _counted_for_account(acc: Account, t: Transaction) -> bool:
    if not acc.track_balance:
        return False
    if acc.opening_balance_at is None:
        return True
    start = datetime(
        acc.opening_balance_at.year, acc.opening_balance_at.month, acc.opening_balance_at.day,
        tzinfo=TZ,
    )  # fmt: skip
    return t.occurred_at >= start


async def preview_bulk_delete(
    session: AsyncSession,
    period_spec: str,
    now: datetime,
    *,
    category: str | None = None,
    account: str | None = None,
    type: str | None = None,
    text_query: str | None = None,
) -> BulkDeletePreview:
    try:
        period = resolve_period(period_spec, now, await get_cycle_calendar(session))
    except ValueError as exc:
        raise FinanceError(str(exc)) from exc
    cats = await load_categories(session)
    accounts = await load_accounts(session, active_only=False)
    acc_map = {a.id: a for a in accounts}
    types = (type,) if type else ("expense", "income", "transfer", "adjustment")
    cat_ids = None
    cat_label = None
    if category:
        kind = "income" if type == "income" else "expense"
        cat_ids = _category_filter_ids(cats, category, kind)
        cat_label = match_category(cats, category, kind).name
    acc = await resolve_account(session, account) if account else None
    txns = await _query_txns(
        session, period, types=types, cat_ids=cat_ids, account_id=acc.id if acc else None
    )
    if text_query:
        q = text_query.lower()
        txns = [r for r in txns if q in (r.description or "").lower() or q in (r.merchant or "").lower()]
    txns = txns[:500]

    impacts: dict[int, int] = {}
    for t in txns:
        a = acc_map.get(t.account_id)
        if a and _counted_for_account(a, t):
            if t.type == "expense":
                impacts[a.id] = impacts.get(a.id, 0) + t.amount
            elif t.type == "income":
                impacts[a.id] = impacts.get(a.id, 0) - t.amount
            elif t.type == "transfer":
                impacts[a.id] = impacts.get(a.id, 0) + t.amount
            elif t.type == "adjustment":
                impacts[a.id] = impacts.get(a.id, 0) - (t.adjust_sign or 1) * t.amount
        if t.type == "transfer" and t.to_account_id:
            to_a = acc_map.get(t.to_account_id)
            if to_a and _counted_for_account(to_a, t):
                impacts[to_a.id] = impacts.get(to_a.id, 0) - t.amount

    balance_impacts = [
        (acc_map[aid].name, delta) for aid, delta in sorted(impacts.items()) if delta != 0
    ]
    bits = [b for b in (cat_label, acc.name if acc else None, type if not category else None, text_query, period.label) if b]
    return BulkDeletePreview(
        period=period,
        txns=txns,
        total=sum(t.amount for t in txns),
        balance_impacts=balance_impacts,
        filter_summary=" · ".join(bits),
    )


async def soft_delete(
    session: AsyncSession, t: Transaction, *, now: datetime, batch_id: uuid.UUID, source: str = "telegram"
) -> None:
    before = snapshot_txn(t)
    t.deleted_at = now
    before["schedule_ids"] = await release_links(session, t.id)
    await record(
        session, module=MODULE, action="delete", entity="transaction", entity_id=t.id,
        snapshot=before, source=source, batch_id=batch_id,
    )  # fmt: skip


async def delete_transactions(
    session: AsyncSession, targets: list[int | str], *, now: datetime, source: str = "telegram"
) -> tuple[list[Transaction], uuid.UUID]:
    batch = uuid.uuid4()
    txns: list[Transaction] = []
    for tg in targets:
        t = await resolve_target(session, tg)
        if all(x.id != t.id for x in txns):
            txns.append(t)
    for t in txns:
        await soft_delete(session, t, now=now, batch_id=batch, source=source)
    await session.flush()
    return txns, batch


# --------------------------------------------------------------------------- set_balance


async def set_balance(
    session: AsyncSession, account: str, actual: int, *, now: datetime, source: str = "telegram",
    message_id: int | None = None,
) -> tuple[Account, int, int, Transaction | None, uuid.UUID | None]:  # fmt: skip
    """Rekonsiliasi: buat adjustment sebesar selisih. -> (akun, saldo_lama, saldo_baru, txn, batch)."""
    if isinstance(actual, bool) or not isinstance(actual, int) or abs(actual) > MAX_AMOUNT:
        raise FinanceError("actual_balance harus bilangan bulat rupiah")
    acc = await resolve_account(session, account)
    if not acc.track_balance:
        raise FinanceError(f"saldo {acc.name} tidak dilacak, jadi tidak bisa direkonsiliasi")
    if acc.opening_balance_at:
        start = datetime(
            acc.opening_balance_at.year, acc.opening_balance_at.month, acc.opening_balance_at.day,
            tzinfo=TZ,
        )  # fmt: skip
        if now < start:
            raise FinanceError(
                f"tracking {acc.name} baru mulai {acc.opening_balance_at:%d-%m-%Y}; "
                "transaksi sebelum itu tidak dihitung"
            )
    current = await current_balance(session, acc.id)
    diff = actual - current
    if diff == 0:
        return acc, current, actual, None, None
    txn = Transaction(
        type="adjustment", amount=abs(diff), adjust_sign=1 if diff > 0 else -1,
        account_id=acc.id, description="Penyesuaian saldo", occurred_at=now,
        source=source, message_id=message_id,
    )  # fmt: skip
    session.add(txn)
    await session.flush()
    batch = uuid.uuid4()
    await record(
        session, module=MODULE, action="create", entity="transaction", entity_id=txn.id,
        snapshot=None, source=source, batch_id=batch,
    )  # fmt: skip
    return acc, current, actual, txn, batch


# --------------------------------------------------------------------------- holdings & valuation


async def set_holding(
    session: AsyncSession,
    account: str,
    asset: str,
    quantity: Decimal,
    *,
    now: datetime,
    source: str = "telegram",
) -> tuple[Account, Holding]:
    acc = await resolve_account(session, account)
    sym = asset.strip().upper()
    if not sym:
        raise FinanceError("nama aset tidak boleh kosong")
    if quantity < 0:
        raise FinanceError("quantity tidak boleh negatif")
    row = await session.scalar(
        select(Holding).where(Holding.account_id == acc.id, Holding.asset == sym)
    )
    batch = uuid.uuid4()
    if row is None:
        row = Holding(account_id=acc.id, asset=sym, quantity=quantity, updated_at=now)
        session.add(row)
        await session.flush()
        await record(
            session,
            module=MODULE,
            action="create",
            entity="holding",
            entity_id=row.id,
            snapshot=None,
            source=source,
            batch_id=batch,
        )
    else:
        before = {"id": row.id, "account_id": row.account_id, "asset": row.asset, "quantity": str(row.quantity)}
        row.quantity = quantity
        row.updated_at = now
        await record(
            session,
            module=MODULE,
            action="update",
            entity="holding",
            entity_id=row.id,
            snapshot=before,
            source=source,
            batch_id=batch,
        )
    await session.flush()
    return acc, row


async def list_holdings(
    session: AsyncSession, account_id: int | None = None
) -> list[tuple[Account, Holding]]:
    stmt = (
        select(Account, Holding)
        .join(Holding, Holding.account_id == Account.id)
        .where(Account.is_active.is_(True))
        .order_by(Account.id, Holding.asset)
    )
    if account_id is not None:
        stmt = stmt.where(Account.id == account_id)
    return list((await session.execute(stmt)).all())


async def record_valuation(
    session: AsyncSession,
    account_id: int,
    target_value: int,
    *,
    now: datetime,
    description: str = "Valuasi harian",
) -> Transaction | None:
    """Buat transaksi valuation sebesar selisih nilai baru terhadap saldo bot saat ini."""
    current = await current_balance(session, account_id)
    diff = target_value - current
    if diff == 0:
        return None
    txn = Transaction(
        type="valuation",
        amount=abs(diff),
        adjust_sign=1 if diff > 0 else -1,
        account_id=account_id,
        description=description,
        occurred_at=now,
        source="recurring",
    )
    session.add(txn)
    await session.flush()
    await record(
        session,
        module=MODULE,
        action="create",
        entity="transaction",
        entity_id=txn.id,
        snapshot=None,
        source="scheduler",
        batch_id=uuid.uuid4(),
    )
    return txn


# --------------------------------------------------------------------------- undo


@dataclass
class UndoResult:
    batch_id: uuid.UUID
    txns: list[Transaction]
    actions: list[str]


async def last_undoable_batch(session: AsyncSession) -> uuid.UUID | None:
    return await session.scalar(
        select(AuditLog.batch_id).where(
            AuditLog.module == MODULE,
            AuditLog.undone_at.is_(None),
            AuditLog.action.in_(("create", "update", "delete")),
            AuditLog.batch_id.is_not(None),
        ).order_by(AuditLog.id.desc()).limit(1)
    )  # fmt: skip


async def undo_batch(
    session: AsyncSession, batch_id: uuid.UUID | None, *, now: datetime, source: str = "telegram"
) -> UndoResult | None:
    """Batalkan satu batch (None = batch terakhir). None kalau tidak ada yang bisa dibatalkan."""
    if batch_id is None:
        batch_id = await last_undoable_batch(session)
        if batch_id is None:
            return None
    rows = (
        await session.scalars(
            select(AuditLog).where(
                AuditLog.batch_id == batch_id,
                AuditLog.module == MODULE,
                AuditLog.undone_at.is_(None),
                AuditLog.action.in_(("create", "update", "delete")),
            ).order_by(AuditLog.id.desc())
        )
    ).all()  # fmt: skip
    if not rows:
        return None
    undo_batch_id = uuid.uuid4()
    txns: list[Transaction] = []
    actions: list[str] = []
    for row in rows:
        t = await session.get(Transaction, row.entity_id)
        if t is None:
            continue
        state_before_undo = snapshot_txn(t)
        if row.action == "create":
            if t.deleted_at is None:
                t.deleted_at = now
                state_before_undo["schedule_ids"] = await release_links(session, t.id)
            actions.append("dibatalkan")
        elif row.action == "update":
            snap = row.snapshot or {}
            for f in _RESTORE_FIELDS:
                if f in snap:
                    setattr(t, f, snap[f])
            if "occurred_at" in snap:
                t.occurred_at = datetime.fromisoformat(snap["occurred_at"])
            t.updated_at = now
            await _relink(session, t, snap.get("schedule_ids") or [])
            actions.append("perubahan dikembalikan")
        else:  # delete
            t.deleted_at = None
            await _relink(session, t, (row.snapshot or {}).get("schedule_ids") or [])
            actions.append("dipulihkan")
        row.undone_at = now
        await record(
            session, module=MODULE, action="undo", entity="transaction", entity_id=t.id,
            snapshot=state_before_undo, source=source, batch_id=undo_batch_id, undone_at=now,
        )  # fmt: skip
        txns.append(t)
    await session.flush()
    return UndoResult(batch_id, txns, actions)


async def _relink(session: AsyncSession, t: Transaction, schedule_ids: list[int]) -> None:
    for sid in schedule_ids:
        row = await session.get(InstallmentSchedule, sid)
        if row and row.paid_txn_id is None:
            row.paid_txn_id = t.id
            plan = await session.get(InstallmentPlan, row.plan_id)
            if plan and await _unpaid_count(session, plan.id) == 0:
                plan.status = "paid"
    await session.flush()

