"""REST API modul Finance untuk dashboard (semua mutasi lewat service layer, source='dashboard')."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import record
from app.core.auth.service import get_db
from app.modules.finance import advisor
from app.modules.finance import m6
from app.modules.finance import savings as sav_svc
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ, d_mon_year, mon_year
from app.modules.finance.models import (
    ACCOUNT_TYPES,
    Account,
    AdvisorNote,
    Budget,
    Category,
    Holding,
    InstallmentPlan,
    InstallmentSchedule,
    MerchantRule,
    RecurringRule,
    Transaction,
)
from app.modules.finance.periods import resolve_period

router = APIRouter(prefix="/finance", tags=["finance"])


def _now() -> datetime:
    return datetime.now(TZ)


def _http_err(exc: svc.FinanceError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- schemas


class CreateTxnBody(BaseModel):
    type: Literal["expense", "income", "transfer"]
    amount: int = Field(gt=0)
    account_id: int
    to_account_id: int | None = None
    category_id: int | None = None
    description: str | None = None
    merchant: str | None = None
    occurred_at: datetime | None = None


class EditTxnBody(BaseModel):
    amount: int | None = Field(None, gt=0)
    account_id: int | None = None
    to_account_id: int | None = None
    category_id: int | None = None
    description: str | None = None
    merchant: str | None = None
    occurred_at: datetime | None = None


class BulkCategoryBody(BaseModel):
    txn_ids: list[int] = Field(min_length=1, max_length=200)
    category_id: int


class BulkDeleteBody(BaseModel):
    txn_ids: list[int] = Field(min_length=1, max_length=200)


class AccountBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    type: Literal["cash", "bank", "ewallet", "investment", "credit_card", "paylater", "loan"]
    opening_balance: int = 0
    opening_balance_at: date | None = None
    aliases: list[str] = Field(default_factory=list)
    is_default: bool = False
    is_active: bool = True
    track_balance: bool = True
    credit_limit: int | None = None
    statement_day: int | None = Field(None, ge=1, le=31)
    due_day: int | None = Field(None, ge=1, le=31)


class AccountPatchBody(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=64)
    type: Literal["cash", "bank", "ewallet", "investment", "credit_card", "paylater", "loan"] | None = None
    opening_balance: int | None = None
    opening_balance_at: date | None = None
    aliases: list[str] | None = None
    is_default: bool | None = None
    is_active: bool | None = None
    track_balance: bool | None = None
    credit_limit: int | None = None
    statement_day: int | None = Field(None, ge=1, le=31)
    due_day: int | None = Field(None, ge=1, le=31)


class SetBalanceBody(BaseModel):
    actual_balance: int


class HoldingBody(BaseModel):
    asset: str = Field(min_length=1, max_length=16)
    quantity: Decimal = Field(ge=0)


class CategoryBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: Literal["expense", "income"]
    parent_id: int | None = None
    icon: str | None = None


class CategoryPatchBody(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=64)
    parent_id: int | None = None
    icon: str | None = None


class MergeCategoryBody(BaseModel):
    source_id: int
    target_id: int


class MerchantRulePatchBody(BaseModel):
    pattern: str | None = Field(None, min_length=1, max_length=128)
    category_id: int | None = None


class MarkPaidBody(BaseModel):
    paid: bool = True
    from_account_id: int | None = None


# --------------------------------------------------------------------------- serializers


def _serialize_txn(
    t: Transaction, accs: dict[int, Account], cats: dict[int, Category]
) -> dict[str, Any]:
    return {
        "id": t.id,
        "type": t.type,
        "amount": t.amount,
        "adjust_sign": t.adjust_sign,
        "account_id": t.account_id,
        "account_name": accs[t.account_id].name if t.account_id in accs else "?",
        "to_account_id": t.to_account_id,
        "to_account_name": accs[t.to_account_id].name if t.to_account_id in accs else None,
        "category_id": t.category_id,
        "category_name": svc.category_path(cats, cats.get(t.category_id)) if t.category_id else None,
        "description": t.description,
        "merchant": t.merchant,
        "occurred_at": t.occurred_at.isoformat(),
        "source": t.source,
    }


# --------------------------------------------------------------------------- transactions


@router.get("/transactions")
async def list_transactions_api(
    period: str = Query("this_cycle"),
    type: str | None = Query(None),
    account_id: int | None = Query(None),
    category_id: int | None = Query(None),
    q: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    now = _now()
    try:
        per = resolve_period(period, now, await svc.get_cycle_calendar(session))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    cats = await svc.load_categories(session)
    cats_by_id = {c.id: c for c in cats}
    accs = {a.id: a for a in await svc.load_accounts(session, active_only=False)}

    conds = [
        Transaction.deleted_at.is_(None),
        Transaction.occurred_at >= per.start,
        Transaction.occurred_at < per.end,
    ]
    if type:
        conds.append(Transaction.type == type)
    else:
        conds.append(Transaction.type.in_(("expense", "income", "transfer", "adjustment")))
    if account_id is not None:
        conds.append(or_(Transaction.account_id == account_id, Transaction.to_account_id == account_id))
    if category_id is not None:
        cat_ids = {category_id} | {c.id for c in cats if c.parent_id == category_id}
        conds.append(Transaction.category_id.in_(cat_ids))
    if q and q.strip():
        pat = f"%{q.strip()}%"
        conds.append(or_(Transaction.description.ilike(pat), Transaction.merchant.ilike(pat)))

    total = int(
        await session.scalar(select(func.count()).select_from(Transaction).where(*conds)) or 0
    )
    rows = (
        await session.scalars(
            select(Transaction)
            .where(*conds)
            .order_by(Transaction.occurred_at.desc(), Transaction.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [_serialize_txn(t, accs, cats_by_id) for t in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "period_label": per.label,
    }


@router.post("/transactions")
async def create_transaction_api(
    body: CreateTxnBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    acc = await session.get(Account, body.account_id)
    if acc is None:
        raise HTTPException(status_code=400, detail="Akun tidak ditemukan")
    to_acc_name = None
    if body.to_account_id is not None:
        to_acc = await session.get(Account, body.to_account_id)
        if to_acc is None:
            raise HTTPException(status_code=400, detail="Akun tujuan tidak ditemukan")
        to_acc_name = to_acc.name
    cat_path = None
    if body.category_id is not None:
        cats = {c.id: c for c in await svc.load_categories(session)}
        if body.category_id not in cats:
            raise HTTPException(status_code=400, detail="Kategori tidak ditemukan")
        cat_path = svc.category_path(cats, cats[body.category_id])

    try:
        batch = await svc.create_transactions(
            session,
            [
                svc.TxnInput(
                    type=body.type,
                    amount=body.amount,
                    account=acc.name,
                    to_account=to_acc_name,
                    category=cat_path,
                    description=body.description,
                    merchant=body.merchant,
                    occurred_at=body.occurred_at,
                )
            ],
            now=now,
            source="dashboard",
        )
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None

    accs = {a.id: a for a in await svc.load_accounts(session, active_only=False)}
    cats = {c.id: c for c in await svc.load_categories(session)}
    return {"item": _serialize_txn(batch.txns[0], accs, cats)}


@router.patch("/transactions/{txn_id}")
async def edit_transaction_api(
    txn_id: int, body: EditTxnBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    fields: dict[str, Any] = {}
    if body.amount is not None:
        fields["amount"] = body.amount
    if body.account_id is not None:
        acc = await session.get(Account, body.account_id)
        if acc is None:
            raise HTTPException(status_code=400, detail="Akun tidak ditemukan")
        fields["account"] = acc.name
    if body.to_account_id is not None:
        to_acc = await session.get(Account, body.to_account_id)
        if to_acc is None:
            raise HTTPException(status_code=400, detail="Akun tujuan tidak ditemukan")
        fields["to_account"] = to_acc.name
    if body.category_id is not None:
        cats = {c.id: c for c in await svc.load_categories(session)}
        if body.category_id not in cats:
            raise HTTPException(status_code=400, detail="Kategori tidak ditemukan")
        fields["category"] = svc.category_path(cats, cats[body.category_id])
    if body.description is not None:
        fields["description"] = body.description
    if body.merchant is not None:
        fields["merchant"] = body.merchant
    if body.occurred_at is not None:
        fields["occurred_at"] = body.occurred_at

    try:
        t, _, _ = await svc.edit_transaction(
            session, txn_id, fields, now=now, source="dashboard"
        )
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None

    accs = {a.id: a for a in await svc.load_accounts(session, active_only=False)}
    cats = {c.id: c for c in await svc.load_categories(session)}
    return {"item": _serialize_txn(t, accs, cats)}


@router.post("/transactions/bulk-category")
async def bulk_category_api(
    body: BulkCategoryBody, session: AsyncSession = Depends(get_db)
) -> dict[str, int]:
    now = _now()
    cat = await session.get(Category, body.category_id)
    if cat is None:
        raise HTTPException(status_code=400, detail="Kategori tidak ditemukan")

    batch = uuid.uuid4()
    updated = 0
    for tid in dict.fromkeys(body.txn_ids):
        t = await session.get(Transaction, tid)
        if t is None or t.deleted_at is not None or t.type != cat.kind:
            continue
        before = svc.snapshot_txn(t)
        t.category_id = cat.id
        t.updated_at = now
        pat = svc.normalize_pattern(t.merchant, t.description)
        if pat:
            await svc.upsert_merchant_rule(session, pat, cat.id, now=now)
        await record(
            session,
            module=svc.MODULE,
            action="update",
            entity="transaction",
            entity_id=t.id,
            snapshot=before,
            source="dashboard",
            batch_id=batch,
        )
        updated += 1
    await session.commit()
    return {"updated": updated}


@router.post("/transactions/bulk-delete")
async def bulk_delete_api(
    body: BulkDeleteBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    try:
        txns, _ = await svc.delete_transactions(
            session, body.txn_ids, now=now, source="dashboard"
        )
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {"deleted": [t.id for t in txns]}


# --------------------------------------------------------------------------- accounts & holdings


@router.get("/accounts")
async def list_accounts_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    accounts = await svc.load_accounts(session, active_only=False)
    rep = await svc.get_balances(session)
    bal_map = {r.account_id: r.balance for r in rep.rows}
    earmarks = await sav_svc.account_earmarks(session)
    holdings = (await session.scalars(select(Holding).order_by(Holding.account_id, Holding.asset))).all()
    h_map: dict[int, list[dict[str, Any]]] = {}
    for h in holdings:
        qty = format(h.quantity.normalize(), "f") if h.quantity != 0 else "0"
        h_map.setdefault(h.account_id, []).append({"id": h.id, "asset": h.asset, "quantity": qty})

    items = []
    for a in accounts:
        bal = bal_map.get(a.id) if (a.track_balance and a.is_active) else None
        alloc = earmarks.get(a.id, 0) if bal is not None else 0
        items.append(
            {
                "id": a.id,
                "name": a.name,
                "type": a.type,
                "opening_balance": a.opening_balance,
                "opening_balance_at": a.opening_balance_at.isoformat() if a.opening_balance_at else None,
                "aliases": list(a.aliases or []),
                "is_default": a.is_default,
                "is_active": a.is_active,
                "track_balance": a.track_balance,
                "credit_limit": a.credit_limit,
                "statement_day": a.statement_day,
                "due_day": a.due_day,
                "balance": bal,
                "allocated": alloc,
                "free_balance": (bal - alloc) if bal is not None else None,
                "holdings": h_map.get(a.id, []),
            }
        )
    return {
        "items": items,
        "assets": rep.assets,
        "debt": rep.debt,
        "net_worth": rep.net_worth,
    }


@router.post("/accounts")
async def create_account_api(
    body: AccountBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert body.type in ACCOUNT_TYPES
    existing = await session.scalar(
        select(Account).where(func.lower(Account.name) == body.name.strip().lower())
    )
    if existing is not None:
        raise HTTPException(status_code=400, detail="Nama akun sudah dipakai")
    if body.is_default:
        await session.execute(update(Account).values(is_default=False))
    acc = Account(
        name=body.name.strip(),
        type=body.type,
        opening_balance=body.opening_balance,
        opening_balance_at=body.opening_balance_at or _now().date(),
        aliases=[x.strip().lower() for x in body.aliases if x.strip()],
        is_default=body.is_default,
        is_active=body.is_active,
        track_balance=body.track_balance,
        credit_limit=body.credit_limit,
        statement_day=body.statement_day,
        due_day=body.due_day,
    )
    session.add(acc)
    await session.flush()
    await record(
        session,
        module=svc.MODULE,
        action="create",
        entity="account",
        entity_id=acc.id,
        snapshot=None,
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.commit()
    return {"id": acc.id, "name": acc.name}


@router.patch("/accounts/{account_id}")
async def update_account_api(
    account_id: int, body: AccountPatchBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    acc = await session.get(Account, account_id)
    if acc is None:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    before = {
        "name": acc.name,
        "type": acc.type,
        "opening_balance": acc.opening_balance,
        "opening_balance_at": acc.opening_balance_at.isoformat() if acc.opening_balance_at else None,
        "aliases": list(acc.aliases or []),
        "is_default": acc.is_default,
        "is_active": acc.is_active,
        "track_balance": acc.track_balance,
    }
    if body.is_default is True:
        await session.execute(update(Account).where(Account.id != acc.id).values(is_default=False))
    for field in (
        "name",
        "type",
        "opening_balance",
        "opening_balance_at",
        "is_default",
        "is_active",
        "track_balance",
        "credit_limit",
        "statement_day",
        "due_day",
    ):
        val = getattr(body, field)
        if val is not None:
            setattr(acc, field, val.strip() if isinstance(val, str) else val)
    if body.aliases is not None:
        acc.aliases = [x.strip().lower() for x in body.aliases if x.strip()]

    await record(
        session,
        module=svc.MODULE,
        action="update",
        entity="account",
        entity_id=acc.id,
        snapshot=before,
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.commit()
    return {"id": acc.id, "name": acc.name}


@router.post("/accounts/{account_id}/set-balance")
async def set_balance_api(
    account_id: int, body: SetBalanceBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    acc = await session.get(Account, account_id)
    if acc is None:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    try:
        acc, old, new, txn, _ = await svc.set_balance(
            session, acc.name, body.actual_balance, now=_now(), source="dashboard"
        )
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {"account": acc.name, "old": old, "new": new, "adjustment_id": txn.id if txn else None}


@router.put("/accounts/{account_id}/holdings")
async def set_holding_api(
    account_id: int, body: HoldingBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    acc = await session.get(Account, account_id)
    if acc is None:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    try:
        acc, h = await svc.set_holding(
            session, acc.name, body.asset, body.quantity, now=_now(), source="dashboard"
        )
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    qty = format(h.quantity.normalize(), "f") if h.quantity != 0 else "0"
    return {"account": acc.name, "asset": h.asset, "quantity": qty}


# --------------------------------------------------------------------------- categories & rules


@router.get("/categories")
async def list_categories_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cats = await svc.load_categories(session)
    counts_rows = (
        await session.execute(
            select(Transaction.category_id, func.count())
            .where(Transaction.deleted_at.is_(None), Transaction.category_id.is_not(None))
            .group_by(Transaction.category_id)
        )
    ).all()
    counts = {cid: int(cnt) for cid, cnt in counts_rows}
    by_id = {c.id: c for c in cats}
    return {
        "items": [
            {
                "id": c.id,
                "name": c.name,
                "kind": c.kind,
                "parent_id": c.parent_id,
                "path": svc.category_path(by_id, c),
                "icon": c.icon,
                "txn_count": counts.get(c.id, 0),
            }
            for c in cats
        ]
    }


@router.post("/categories")
async def create_category_api(
    body: CategoryBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    if body.parent_id is not None:
        parent = await session.get(Category, body.parent_id)
        if parent is None or parent.kind != body.kind:
            raise HTTPException(status_code=400, detail="Kategori induk tidak cocok")
    c = Category(
        name=body.name.strip(),
        kind=body.kind,
        parent_id=body.parent_id,
        icon=body.icon,
    )
    session.add(c)
    await session.flush()
    await record(
        session,
        module=svc.MODULE,
        action="create",
        entity="category",
        entity_id=c.id,
        snapshot=None,
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.commit()
    return {"id": c.id, "name": c.name, "kind": c.kind, "parent_id": c.parent_id}


@router.patch("/categories/{cat_id}")
async def update_category_api(
    cat_id: int, body: CategoryPatchBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    c = await session.get(Category, cat_id)
    if c is None:
        raise HTTPException(status_code=404, detail="Kategori tidak ditemukan")
    before = {"name": c.name, "parent_id": c.parent_id, "icon": c.icon}
    if body.name is not None:
        c.name = body.name.strip()
    if body.parent_id is not None:
        if body.parent_id == c.id:
            raise HTTPException(status_code=400, detail="Kategori tidak bisa jadi induk dirinya sendiri")
        parent = await session.get(Category, body.parent_id)
        if parent is None or parent.kind != c.kind:
            raise HTTPException(status_code=400, detail="Kategori induk tidak cocok")
        c.parent_id = body.parent_id
    if body.icon is not None:
        c.icon = body.icon
    await record(
        session,
        module=svc.MODULE,
        action="update",
        entity="category",
        entity_id=c.id,
        snapshot=before,
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.commit()
    return {"id": c.id, "name": c.name, "parent_id": c.parent_id}


@router.post("/categories/merge")
async def merge_categories_api(
    body: MergeCategoryBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    if body.source_id == body.target_id:
        raise HTTPException(status_code=400, detail="Sumber dan target tidak boleh sama")
    src = await session.get(Category, body.source_id)
    dst = await session.get(Category, body.target_id)
    if src is None or dst is None:
        raise HTTPException(status_code=404, detail="Kategori tidak ditemukan")
    if src.kind != dst.kind:
        raise HTTPException(status_code=400, detail="Jenis kategori harus sama")

    await session.execute(
        update(Transaction).where(Transaction.category_id == src.id).values(category_id=dst.id)
    )
    await session.execute(
        update(MerchantRule).where(MerchantRule.category_id == src.id).values(category_id=dst.id)
    )
    await session.execute(
        update(Category).where(Category.parent_id == src.id).values(parent_id=dst.id)
    )
    await record(
        session,
        module=svc.MODULE,
        action="delete",
        entity="category",
        entity_id=src.id,
        snapshot={"name": src.name, "kind": src.kind, "merged_into": dst.id},
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.execute(delete(Category).where(Category.id == src.id))
    await session.commit()
    return {"merged": src.id, "into": dst.id}


@router.get("/merchant-rules")
async def list_merchant_rules_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cats = {c.id: c for c in await svc.load_categories(session)}
    rules = (await session.scalars(select(MerchantRule).order_by(MerchantRule.pattern))).all()
    return {
        "items": [
            {
                "id": r.id,
                "pattern": r.pattern,
                "category_id": r.category_id,
                "category_name": svc.category_path(cats, cats.get(r.category_id)),
                "updated_at": r.updated_at.isoformat(),
            }
            for r in rules
        ]
    }


@router.patch("/merchant-rules/{rule_id}")
async def update_merchant_rule_api(
    rule_id: int, body: MerchantRulePatchBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    rule = await session.get(MerchantRule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Rule tidak ditemukan")
    if body.pattern is not None:
        pat = svc.normalize_pattern(body.pattern, None)
        if not pat:
            raise HTTPException(status_code=400, detail="Pattern tidak valid")
        rule.pattern = pat
    if body.category_id is not None:
        cat = await session.get(Category, body.category_id)
        if cat is None:
            raise HTTPException(status_code=400, detail="Kategori tidak ditemukan")
        rule.category_id = cat.id
    rule.updated_at = _now()
    await session.commit()
    return {"id": rule.id, "pattern": rule.pattern, "category_id": rule.category_id}


@router.delete("/merchant-rules/{rule_id}")
async def delete_merchant_rule_api(
    rule_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    rule = await session.get(MerchantRule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Rule tidak ditemukan")
    await session.delete(rule)
    await session.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- installments


@router.get("/installments")
async def list_installments_api(
    include_paid: bool = Query(False),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    stmt = (
        select(InstallmentPlan, Account.name)
        .join(Account, Account.id == InstallmentPlan.account_id)
        .order_by(InstallmentPlan.id)
    )
    if not include_paid:
        stmt = stmt.where(InstallmentPlan.status == "active")

    plans_out = []
    active_views: list[svc.PlanView] = []
    for plan, acc_name in (await session.execute(stmt)).all():
        scheds = list(
            (
                await session.scalars(
                    select(InstallmentSchedule)
                    .where(InstallmentSchedule.plan_id == plan.id)
                    .order_by(InstallmentSchedule.due_date)
                )
            ).all()
        )
        unpaid = [s for s in scheds if s.paid_txn_id is None]
        if plan.status == "active" and unpaid:
            active_views.append(svc.PlanView(plan, acc_name, unpaid))
        last_due = max((s.due_date for s in unpaid), default=None)
        uni = {s.amount for s in unpaid}
        plans_out.append(
            {
                "id": plan.id,
                "account_id": plan.account_id,
                "account_name": acc_name,
                "description": plan.description,
                "principal": plan.principal,
                "tenor_months": plan.tenor_months,
                "status": plan.status,
                "pay_from_account_id": plan.pay_from_account_id,
                "monthly_amount": next(iter(uni)) if len(uni) == 1 else None,
                "remaining_count": len(unpaid),
                "remaining_total": sum(s.amount for s in unpaid),
                "last_due": last_due.isoformat() if last_due else None,
                "last_due_label": d_mon_year(last_due) if last_due else "-",
                "schedules": [
                    {
                        "id": s.id,
                        "due_date": s.due_date.isoformat(),
                        "due_label": d_mon_year(s.due_date),
                        "amount": s.amount,
                        "paid_txn_id": s.paid_txn_id,
                        "paid": s.paid_txn_id is not None,
                    }
                    for s in scheds
                ],
            }
        )

    projection = [
        {"month": d.strftime("%Y-%m"), "label": mon_year(d), "total": amt}
        for d, amt in svc.installment_projection(active_views)
    ]
    return {
        "plans": plans_out,
        "total_remaining": sum(v.remaining_total for v in active_views),
        "projection": projection,
    }


@router.post("/installments/schedule/{schedule_id}/mark-paid")
async def mark_schedule_paid_api(
    schedule_id: int, body: MarkPaidBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    sched = await session.get(InstallmentSchedule, schedule_id)
    if sched is None:
        raise HTTPException(status_code=404, detail="Jadwal cicilan tidak ditemukan")
    plan = await session.get(InstallmentPlan, sched.plan_id)
    assert plan is not None

    if not body.paid:
        if sched.paid_txn_id is not None:
            old_txn_id = sched.paid_txn_id
            sched.paid_txn_id = None
            if plan.status == "paid":
                plan.status = "active"
            await record(
                session,
                module=svc.MODULE,
                action="update",
                entity="installment_schedule",
                entity_id=sched.id,
                snapshot={"paid_txn_id": old_txn_id},
                source="dashboard",
                batch_id=uuid.uuid4(),
            )
            await session.commit()
        return {"id": sched.id, "paid": False, "plan_paid_off": False, "plan_description": plan.description}

    if sched.paid_txn_id is not None:
        return {
            "id": sched.id,
            "paid": True,
            "paid_txn_id": sched.paid_txn_id,
            "plan_paid_off": False,
            "plan_description": plan.description,
        }

    accounts = await svc.load_accounts(session, active_only=False)
    by_id = {a.id: a for a in accounts}
    from_acc = by_id.get(body.from_account_id) if body.from_account_id else None

    try:
        transfer_txn, fee_txn, plan = await m6.pay_installment_schedule(
            session,
            sched.id,
            from_account=from_acc.name if from_acc else None,
            now=now,
            source="dashboard",
        )
        await session.commit()
        await session.refresh(plan)
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None

    return {
        "id": sched.id,
        "paid": True,
        "paid_txn_id": transfer_txn.id,
        "fee_txn_id": fee_txn.id if fee_txn else None,
        "plan_paid_off": plan.status == "paid",
        "plan_description": plan.description,
    }


# --------------------------------------------------------------------------- M6: Budgets


class BudgetBody(BaseModel):
    category_id: int | None = None
    category: str | None = None
    amount: int = Field(gt=0)


@router.get("/budgets")
async def list_budgets_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    statuses = await m6.budget_statuses(session, _now())
    return {
        "items": [
            {
                "id": s.id,
                "category_id": s.category_id,
                "category_name": s.category_name,
                "limit": s.limit,
                "spent": s.spent,
                "remaining": s.remaining,
                "pct": s.pct,
            }
            for s in statuses
        ]
    }


@router.post("/budgets")
async def set_budget_api(body: BudgetBody, session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    cat_name = body.category
    if not cat_name and body.category_id is not None:
        cat = await session.get(Category, body.category_id)
        if cat is None:
            raise HTTPException(status_code=404, detail="Kategori tidak ditemukan")
        cat_name = cat.name
    if not cat_name:
        raise HTTPException(status_code=400, detail="Kategori wajib diisi")
    try:
        b, name = await m6.set_budget(session, category=cat_name, amount=body.amount, source="dashboard")
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {"id": b.id, "category_id": b.category_id, "category_name": name, "amount": b.amount}


@router.delete("/budgets/{budget_id}")
async def delete_budget_api(budget_id: int, session: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    try:
        await m6.delete_budget(session, category_or_id=budget_id, source="dashboard")
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {"ok": True}


# --------------------------------------------------------------------------- M6: Recurring Rules


class RecurringBody(BaseModel):
    description: str = Field(min_length=1, max_length=160)
    merchant: str | None = None
    amount: int | None = Field(None, gt=0)
    account_id: int
    category_id: int
    day_of_month: int = Field(ge=1, le=31)
    ask_amount: bool = False


class RecurringPatchBody(BaseModel):
    description: str | None = Field(None, min_length=1, max_length=160)
    amount: int | None = Field(None, gt=0)
    day_of_month: int | None = Field(None, ge=1, le=31)
    ask_amount: bool | None = None
    active: bool | None = None


@router.get("/recurring")
async def list_recurring_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    return {"items": await m6.list_recurring_rules(session, active_only=True)}


@router.post("/recurring")
async def create_recurring_api(
    body: RecurringBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    acc = await session.get(Account, body.account_id)
    cat = await session.get(Category, body.category_id)
    if acc is None or cat is None:
        raise HTTPException(status_code=400, detail="Akun atau kategori tidak ditemukan")
    try:
        rule, acc_name, cat_name = await m6.create_recurring_rule(
            session,
            description=body.description,
            merchant=body.merchant,
            amount=body.amount,
            account=acc.name,
            category=cat.name,
            day_of_month=body.day_of_month,
            ask_amount=body.ask_amount,
            source="dashboard",
        )
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {
        "id": rule.id,
        "description": rule.description,
        "account_name": acc_name,
        "category_name": cat_name,
        "day_of_month": rule.day_of_month,
        "amount": rule.amount,
        "ask_amount": rule.ask_amount,
    }


@router.patch("/recurring/{rule_id}")
async def update_recurring_api(
    rule_id: int, body: RecurringPatchBody, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    rule = await session.get(RecurringRule, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Aturan berulang tidak ditemukan")
    before = {
        "description": rule.description,
        "amount": rule.amount,
        "day_of_month": rule.day_of_month,
        "ask_amount": rule.ask_amount,
        "active": rule.active,
    }
    if body.description is not None:
        rule.description = body.description.strip()
    if body.amount is not None:
        rule.amount = body.amount
    if body.day_of_month is not None:
        rule.day_of_month = body.day_of_month
    if body.ask_amount is not None:
        rule.ask_amount = body.ask_amount
    if body.active is not None:
        rule.active = body.active
    await record(
        session,
        module=svc.MODULE,
        action="update",
        entity="recurring_rule",
        entity_id=rule.id,
        snapshot=before,
        source="dashboard",
        batch_id=uuid.uuid4(),
    )
    await session.commit()
    return {"ok": True}


@router.delete("/recurring/{rule_id}")
async def delete_recurring_api(
    rule_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    try:
        await m6.delete_recurring_rule(session, rule_id=rule_id, source="dashboard")
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {"ok": True}


# --------------------------------------------------------------------------- M6: Reports


@router.get("/reports")
async def reports_api(
    cycle_offset: int = Query(0, ge=-24, le=0),
    account_id: int | None = Query(None),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await m6.build_cycle_report(
        session, _now(), cycle_offset=cycle_offset, account_id=account_id
    )


# --------------------------------------------------------------------------- M6.5: Savings Goals


class GoalCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    target_amount: int = Field(gt=0)
    target_date: date
    account_id: int


class GoalAllocateBody(BaseModel):
    kind: Literal["allocate", "withdraw"] = "allocate"
    amount: int = Field(gt=0)
    note: str | None = None


@router.get("/goals")
async def list_goals_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    now = _now()
    views = await sav_svc.list_goals(session, now)
    rep = await svc.get_balances(session)
    earmarks = await sav_svc.account_earmarks(session)
    return {
        "items": [
            {
                "id": g.id,
                "name": g.name,
                "target_amount": g.target_amount,
                "target_date": g.target_date.isoformat(),
                "target_date_label": d_mon_year(g.target_date),
                "account_id": g.account_id,
                "account_name": g.account_name,
                "status": g.status,
                "allocated": g.allocated,
                "remaining": g.remaining,
                "pct": g.pct,
                "cycles_remaining": g.cycles_remaining,
                "suggested_per_cycle": g.suggested_per_cycle,
                "avg_per_cycle": g.avg_per_cycle,
                "estimated_label": g.estimated_label,
            }
            for g in views
        ],
        "accounts_breakdown": [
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
    }


@router.post("/goals")
async def create_goal_api(
    body: GoalCreateBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    acc = await session.get(Account, body.account_id)
    if acc is None:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    try:
        goal, acc_row, cycles_rem, suggested = await sav_svc.create_goal(
            session,
            name=body.name,
            target_amount=body.target_amount,
            target_date=body.target_date,
            account=acc.name,
            now=_now(),
            source="dashboard",
        )
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {
        "id": goal.id,
        "name": goal.name,
        "account_name": acc_row.name,
        "cycles_remaining": cycles_rem,
        "suggested_per_cycle": suggested,
    }


@router.post("/goals/{goal_id}/allocate")
async def allocate_goal_api(
    goal_id: int, body: GoalAllocateBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    try:
        if body.kind == "withdraw":
            goal, alloc, _, new_total = await sav_svc.withdraw_from_goal(
                session, goal=goal_id, amount=body.amount, note=body.note, now=now, source="dashboard"
            )
            achieved_now = False
        else:
            goal, alloc, _, new_total, achieved_now = await sav_svc.allocate_to_goal(
                session, goal=goal_id, amount=body.amount, note=body.note, now=now, source="dashboard"
            )
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {
        "goal_id": goal.id,
        "allocation_id": alloc.id,
        "allocated": new_total,
        "target_amount": goal.target_amount,
        "status": goal.status,
        "achieved_now": achieved_now,
    }


@router.delete("/goals/{goal_id}")
async def delete_goal_api(goal_id: int, session: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    try:
        await sav_svc.cancel_goal(session, goal_id, source="dashboard")
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {"ok": True}


@router.get("/goals/{goal_id}/allocations")
async def goal_allocations_api(
    goal_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    return {"items": await sav_svc.goal_allocations_history(session, goal_id)}


# --------------------------------------------------------------------------- M6.5: Holiday Overrides


class HolidayOverrideBody(BaseModel):
    date: date
    note: str = Field("Cuti bersama", min_length=1, max_length=160)


@router.get("/holidays")
async def list_holidays_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = await svc.list_holiday_overrides(session)
    return {
        "items": [
            {"id": r.id, "date": r.date.isoformat(), "date_label": d_mon_year(r.date), "note": r.note}
            for r in rows
        ]
    }


@router.post("/holidays")
async def add_holiday_api(
    body: HolidayOverrideBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    row = await svc.add_holiday_override(session, body.date, body.note, source="dashboard")
    await session.commit()
    return {"id": row.id, "date": row.date.isoformat(), "note": row.note}


@router.delete("/holidays/{override_id}")
async def delete_holiday_api(
    override_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    try:
        await svc.delete_holiday_override(session, override_id, source="dashboard")
        await session.commit()
    except svc.FinanceError as exc:
        await session.rollback()
        raise _http_err(exc) from None
    return {"ok": True}


# --------------------------------------------------------------------------- M6.5: Payday Advisor


@router.get("/advisor")
async def list_advisor_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    notes = await advisor.list_advisor_notes(session, limit=12)
    return {
        "items": [
            {
                "id": n.id,
                "cycle_start": n.cycle_start.isoformat(),
                "content": n.content,
                "data": n.data,
                "proposal": n.proposal,
                "model": n.model,
                "tokens": n.tokens,
                "created_at": n.created_at.isoformat() if n.created_at else None,
            }
            for n in notes
        ]
    }


@router.post("/advisor/apply/{note_id}")
async def apply_advisor_api(
    note_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    note = await session.get(AdvisorNote, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Catatan saran tidak ditemukan")
    reply = await advisor._exec_apply_advisor(session, {"note_id": note_id}, _now())
    await session.commit()
    return {"ok": True, "message": reply.text}
