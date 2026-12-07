"""Seed Finance dari YAML. Idempoten: aman dijalankan ulang.

    uv run --no-dev python -m app.modules.finance.seed [--file PATH] [--reset-opening]

Default membaca seed.local.yaml (di-.gitignore, berisi saldo asli) di folder ini.
Template tanpa angka asli: seed.example.yaml.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, model_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.finance import service as svc
from app.modules.finance.models import (
    ACCOUNT_TYPES,
    Account,
    Category,
    Holding,
    InstallmentPlan,
    InstallmentSchedule,
)

HERE = Path(__file__).parent
DEFAULT_FILE = HERE / "seed.local.yaml"
EXAMPLE_FILE = HERE / "seed.example.yaml"


# --------------------------------------------------------------------------- skema file


class SeedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    type: Literal["cash", "bank", "ewallet", "investment", "credit_card", "paylater", "loan"]
    opening_balance: StrictInt = 0
    aliases: list[str] = Field(default_factory=list)
    default: bool = False
    track_balance: bool = True
    credit_limit: StrictInt | None = None
    statement_day: StrictInt | None = Field(None, ge=0, le=31)
    due_day: StrictInt | None = Field(None, ge=0, le=31)


class ScheduleRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    due: date
    amount: StrictInt = Field(ge=0)


class SeedInstallment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account: str
    description: str = Field(min_length=1)
    principal: StrictInt | None = None
    monthly_fee: StrictInt | None = None
    # (a) nominal tetap
    monthly_amount: StrictInt | None = Field(None, ge=0)
    next_due: date | None = None
    remaining: StrictInt | None = Field(None, ge=0)
    # (b) jadwal eksplisit
    schedule: list[ScheduleRow] | None = None
    # Opsional: akun pembayar untuk reminder jatuh tempo H-3
    pay_from: str | None = None

    @model_validator(mode="after")
    def _one_format(self) -> SeedInstallment:
        fixed = (self.monthly_amount, self.next_due, self.remaining)
        if self.schedule is not None:
            if any(v is not None for v in fixed):
                raise ValueError(
                    f"{self.description}: pakai SALAH SATU: schedule, atau "
                    "monthly_amount+next_due+remaining"
                )
        elif any(v is None for v in fixed):
            raise ValueError(
                f"{self.description}: format nominal tetap butuh monthly_amount, next_due, remaining"
            )
        return self


class SeedCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    icon: str | None = None
    children: list[str] = Field(default_factory=list)


class SeedCategories(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expense: list[str | SeedCategory] = Field(default_factory=list)
    income: list[str | SeedCategory] = Field(default_factory=list)


class SeedHolding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account: str
    asset: str = Field(min_length=1, max_length=16)
    quantity: Decimal = Field(ge=0)


class SeedFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: date
    payday_day: int = Field(ge=1, le=31)
    accounts: list[SeedAccount]
    categories: SeedCategories
    installments: list[SeedInstallment] = Field(default_factory=list)
    holdings: list[SeedHolding] = Field(default_factory=list)

    @model_validator(mode="after")
    def _checks(self) -> SeedFile:
        names = [a.name.lower() for a in self.accounts]
        if len(set(names)) != len(names):
            raise ValueError("nama akun duplikat")
        if sum(a.default for a in self.accounts) > 1:
            raise ValueError("hanya satu akun boleh default: true")
        known = set(names)
        for i in self.installments:
            if i.account.lower() not in known:
                raise ValueError(f"cicilan {i.description!r}: akun {i.account!r} tidak ada di accounts")
            if i.pay_from and i.pay_from.lower() not in known:
                raise ValueError(
                    f"cicilan {i.description!r}: pay_from {i.pay_from!r} tidak ada di accounts"
                )
        for h in self.holdings:
            if h.account.lower() not in known:
                raise ValueError(f"holding {h.asset!r}: akun {h.account!r} tidak ada di accounts")
        return self


def load_seed_file(path: Path) -> SeedFile:
    if not path.exists():
        hint = f" Salin {EXAMPLE_FILE.name} jadi {path.name} lalu isi angka aslinya." if path == DEFAULT_FILE else ""
        raise SystemExit(f"File seed tidak ditemukan: {path}.{hint}")
    with path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    try:
        return SeedFile.model_validate(raw)
    except ValidationError as exc:
        lines = [f"- {'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors(include_input=False)]
        raise SystemExit("Seed tidak valid:\n" + "\n".join(lines)) from None


# --------------------------------------------------------------------------- penerapan


@dataclass
class SeedReport:
    accounts_created: int = 0
    accounts_updated: int = 0
    categories_created: int = 0
    plans_created: int = 0
    plans_skipped: int = 0
    schedule_rows: int = 0
    holdings_upserted: int = 0
    warnings: list[str] = field(default_factory=list)


def build_schedule(inst: SeedInstallment) -> list[tuple[date, int]]:
    if inst.schedule is not None:
        rows = sorted((r.due, r.amount) for r in inst.schedule)
        if len({d for d, _ in rows}) != len(rows):
            raise SystemExit(f"{inst.description}: tanggal jatuh tempo duplikat di schedule")
        return rows
    assert inst.next_due and inst.monthly_amount is not None and inst.remaining is not None
    return [
        (svc.add_months(inst.next_due, i, inst.next_due.day), inst.monthly_amount)
        for i in range(inst.remaining)
    ]


async def apply_seed(session: AsyncSession, seed: SeedFile, *, reset_opening: bool = False) -> SeedReport:
    rep = SeedReport()
    assert set(a.type for a in seed.accounts) <= set(ACCOUNT_TYPES)

    # --- akun
    existing = {a.name.lower(): a for a in await svc.load_accounts(session, active_only=False)}
    default_name = next((a.name for a in seed.accounts if a.default), None)
    if default_name:
        await session.execute(update(Account).where(Account.name != default_name).values(is_default=False))
        await session.flush()
    for sa in seed.accounts:
        acc = existing.get(sa.name.lower())
        if acc is None:
            session.add(
                Account(
                    name=sa.name, type=sa.type, opening_balance=sa.opening_balance,
                    opening_balance_at=seed.start_date, aliases=sa.aliases, is_default=sa.default,
                    track_balance=sa.track_balance, credit_limit=sa.credit_limit,
                    statement_day=sa.statement_day, due_day=sa.due_day,
                )  # fmt: skip
            )
            rep.accounts_created += 1
            continue
        # Saldo awal tidak pernah diubah lagi, kecuali --reset-opening
        if acc.opening_balance != sa.opening_balance or acc.opening_balance_at != seed.start_date:
            if reset_opening:
                acc.opening_balance = sa.opening_balance
                acc.opening_balance_at = seed.start_date
            else:
                rep.warnings.append(
                    f"{sa.name}: saldo awal/tanggal mulai di file berbeda dari database; "
                    "tidak diubah (pakai --reset-opening untuk menimpa)"
                )
        acc.type = sa.type
        acc.aliases = sa.aliases
        acc.is_default = sa.default
        acc.track_balance = sa.track_balance
        acc.is_active = True
        acc.credit_limit = sa.credit_limit
        acc.statement_day = sa.statement_day
        acc.due_day = sa.due_day
        rep.accounts_updated += 1
    await session.flush()

    # --- pengaturan
    await svc.set_setting(session, "payday_day", str(seed.payday_day))
    await svc.set_setting(session, "start_date", seed.start_date.isoformat())

    # --- kategori
    for kind in ("expense", "income"):
        for item in getattr(seed.categories, kind):
            node = SeedCategory(name=item) if isinstance(item, str) else item
            root = await session.scalar(
                select(Category).where(
                    Category.kind == kind, Category.parent_id.is_(None), Category.name == node.name
                )
            )
            if root is None:
                root = Category(name=node.name, kind=kind, icon=node.icon)
                session.add(root)
                await session.flush()
                rep.categories_created += 1
            for child in node.children:
                found = await session.scalar(
                    select(Category).where(
                        Category.kind == kind, Category.parent_id == root.id, Category.name == child
                    )
                )
                if found is None:
                    session.add(Category(name=child, kind=kind, parent_id=root.id))
                    rep.categories_created += 1
            await session.flush()

    # --- cicilan
    accounts = {a.name.lower(): a for a in await svc.load_accounts(session, active_only=False)}
    for inst in seed.installments:
        acc = accounts[inst.account.lower()]
        pay_from_id = accounts[inst.pay_from.lower()].id if inst.pay_from else None
        plan = await session.scalar(
            select(InstallmentPlan).where(
                InstallmentPlan.account_id == acc.id, InstallmentPlan.description == inst.description
            )
        )
        if plan is not None:
            if pay_from_id is not None and plan.pay_from_account_id != pay_from_id:
                plan.pay_from_account_id = pay_from_id
            rep.plans_skipped += 1  # jadwal yang sudah ditandai lunas tidak boleh tertimpa
            continue
        rows = build_schedule(inst)
        plan = InstallmentPlan(
            account_id=acc.id, description=inst.description, principal=inst.principal,
            tenor_months=len(rows), monthly_amount=inst.monthly_amount,
            monthly_fee=inst.monthly_fee,
            first_due_date=rows[0][0] if rows else (inst.next_due or seed.start_date),
            status="active" if rows else "paid",
            pay_from_account_id=pay_from_id,
        )  # fmt: skip
        session.add(plan)
        await session.flush()
        for due, amount in rows:
            session.add(InstallmentSchedule(plan_id=plan.id, due_date=due, amount=amount))
        rep.plans_created += 1
        rep.schedule_rows += len(rows)

    # --- holdings
    for sh in seed.holdings:
        acc = accounts[sh.account.lower()]
        sym = sh.asset.strip().upper()
        h = await session.scalar(
            select(Holding).where(Holding.account_id == acc.id, Holding.asset == sym)
        )
        if h is None:
            session.add(Holding(account_id=acc.id, asset=sym, quantity=sh.quantity))
        else:
            h.quantity = sh.quantity
        rep.holdings_upserted += 1
    await session.flush()
    return rep


# --------------------------------------------------------------------------- CLI


async def _run(path: Path, reset_opening: bool) -> SeedReport:
    from app.config import get_settings
    from app.db import make_engine, make_session_factory

    seed = load_seed_file(path)
    engine = make_engine(get_settings().database_url)
    try:
        async with make_session_factory(engine)() as session:
            try:
                rep = await apply_seed(session, seed, reset_opening=reset_opening)
                await session.commit()
            except Exception:
                await session.rollback()
                raise
    finally:
        await engine.dispose()
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Seed Finance dari YAML (idempoten)")
    ap.add_argument("--file", type=Path, default=DEFAULT_FILE, help="default: seed.local.yaml")
    ap.add_argument("--reset-opening", action="store_true", help="timpa saldo awal yang sudah ada")
    args = ap.parse_args(argv)
    rep = asyncio.run(_run(args.file, args.reset_opening))
    print(
        f"Seed selesai: akun baru {rep.accounts_created}, akun diperbarui {rep.accounts_updated}, "
        f"kategori baru {rep.categories_created}, cicilan baru {rep.plans_created} "
        f"({rep.schedule_rows} jadwal), cicilan dilewati {rep.plans_skipped}, "
        f"holdings {rep.holdings_upserted}"
    )
    for w in rep.warnings:
        print(f"PERINGATAN: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
