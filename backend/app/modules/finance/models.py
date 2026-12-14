from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.core.memory.models import PK
from app.db import Base

# TEXT[] di Postgres; JSON di SQLite (hanya untuk test M0 yang memakai create_all)
TEXT_ARRAY = ARRAY(Text()).with_variant(JSON(), "sqlite")

ACCOUNT_TYPES = ("cash", "bank", "ewallet", "investment", "credit_card", "paylater", "loan")
DEBT_TYPES = ("paylater", "loan")  # saldo negatif = utang berjalan
TXN_TYPES = ("expense", "income", "transfer", "adjustment", "valuation")


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    type: Mapped[str] = mapped_column(String(16))
    opening_balance: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    opening_balance_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    aliases: Mapped[list[str]] = mapped_column(TEXT_ARRAY, default=list)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    track_balance: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    credit_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    statement_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    due_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            "type IN ('cash','bank','ewallet','investment','credit_card','paylater','loan')",
            name="ck_accounts_type",
        ),
        Index(
            "uq_accounts_one_default", "is_default", unique=True,
            postgresql_where=text("is_default"), sqlite_where=text("is_default"),
        ),  # fmt: skip
    )


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(8))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(16), nullable=True)

    __table_args__ = (
        CheckConstraint("kind IN ('expense','income')", name="ck_categories_kind"),
        UniqueConstraint("kind", "parent_id", "name", name="uq_categories_path"),
    )


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(12))
    amount: Mapped[int] = mapped_column(BigInteger)  # rupiah, selalu > 0
    # +1/-1, hanya untuk adjustment (amount harus positif)
    adjust_sign: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    to_account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), nullable=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    merchant: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(12), default="telegram", server_default="telegram")
    message_id: Mapped[int | None] = mapped_column(PK, nullable=True)  # messages.id
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_transactions_amount_positive"),
        CheckConstraint(
            "type IN ('expense','income','transfer','adjustment','valuation')",
            name="ck_transactions_type",
        ),
        CheckConstraint(
            "(type = 'transfer' AND to_account_id IS NOT NULL AND to_account_id <> account_id)"
            " OR (type <> 'transfer' AND to_account_id IS NULL)",
            name="ck_transactions_transfer_shape",
        ),
        CheckConstraint(
            "(type IN ('adjustment','valuation') AND adjust_sign IN (-1, 1))"
            " OR (type NOT IN ('adjustment','valuation') AND adjust_sign IS NULL)",
            name="ck_transactions_adjust_sign",
        ),
        Index("ix_transactions_occurred_at", "occurred_at"),
        Index("ix_transactions_account", "account_id"),
        Index("ix_transactions_to_account", "to_account_id"),
    )


class InstallmentPlan(Base):
    __tablename__ = "installment_plans"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    description: Mapped[str] = mapped_column(String(128))
    principal: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tenor_months: Mapped[int] = mapped_column()
    monthly_amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    monthly_fee: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    first_due_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active")
    pay_from_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id"), nullable=True
    )
    source_txn_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id"), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("account_id", "description", name="uq_installment_plans_key"),
        CheckConstraint("status IN ('active','paid','cancelled')", name="ck_installment_status"),
    )


class InstallmentSchedule(Base):
    __tablename__ = "installment_schedule"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("installment_plans.id", ondelete="CASCADE"))
    due_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[int] = mapped_column(BigInteger)
    paid_txn_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"), nullable=True)
    google_event_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    __table_args__ = (
        UniqueConstraint("plan_id", "due_date", name="uq_installment_schedule_due"),
        CheckConstraint("amount >= 0", name="ck_installment_schedule_amount"),
    )


class FinanceSetting(Base):
    """Key/value kecil: payday_day, start_date (dari seed)."""

    __tablename__ = "finance_settings"

    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[str] = mapped_column(String(64))


class MerchantRule(Base):
    """Aturan kategori otomatis per merchant/deskripsi yang dinormalisasi."""

    __tablename__ = "merchant_rules"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    pattern: Mapped[str] = mapped_column(String(128), unique=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Holding(Base):
    """Kepemilikan aset di akun investasi (mis. BTC & IDR di Tokocrypto)."""

    __tablename__ = "holdings"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    asset: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("account_id", "asset", name="uq_holdings_account_asset"),
        CheckConstraint("quantity >= 0", name="ck_holdings_quantity_nonneg"),
    )


class Budget(Base):
    """Budget pengeluaran per siklus gajian per kategori (boleh kategori induk)."""

    __tablename__ = "budgets"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), unique=True)
    amount: Mapped[int] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    warned_80_cycle: Mapped[date | None] = mapped_column(Date, nullable=True)
    warned_100_cycle: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (CheckConstraint("amount > 0", name="ck_budgets_amount_positive"),)


class CyclePlan(Base):
    """Snapshot rencana gajian per siklus (cycle_start = tanggal mulai siklus)."""

    __tablename__ = "cycle_plans"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    cycle_start: Mapped[date] = mapped_column(Date, unique=True)
    income_total: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    installments_due: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    recurring_total: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    budget_total: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    savings_total: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    free_amount: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RecurringRule(Base):
    """Aturan transaksi berulang bulanan (langganan, tagihan rutin, dll)."""

    __tablename__ = "recurring_rules"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    description: Mapped[str] = mapped_column(String(160))
    merchant: Mapped[str | None] = mapped_column(String(128), nullable=True)
    amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))
    day_of_month: Mapped[int] = mapped_column(SmallInteger)
    ask_amount: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_triggered_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("day_of_month BETWEEN 1 AND 31", name="ck_recurring_day_of_month"),
        CheckConstraint("amount IS NULL OR amount > 0", name="ck_recurring_amount_positive"),
    )


class HolidayOverride(Base):
    """Override tanggal libur/cuti bersama manual untuk hari gajian efektif (M6.5)."""

    __tablename__ = "holiday_overrides"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    date: Mapped[date] = mapped_column(Date, unique=True)
    note: Mapped[str] = mapped_column(String(160), default="Cuti bersama", server_default="Cuti bersama")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SavingsGoal(Base):
    """Target tabungan virtual di akun yang sudah ada (M6.5). Bukan transaksi."""

    __tablename__ = "savings_goals"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    target_amount: Mapped[int] = mapped_column(BigInteger)
    target_date: Mapped[date] = mapped_column(Date)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("target_amount > 0", name="ck_savings_goals_target_positive"),
        CheckConstraint("status IN ('active','achieved','cancelled')", name="ck_savings_goals_status"),
    )


class GoalAllocation(Base):
    """Riwayat sisihkan/pakai dana target tabungan (M6.5). Bukan transaksi."""

    __tablename__ = "goal_allocations"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("savings_goals.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(12))  # allocate | withdraw
    amount: Mapped[int] = mapped_column(BigInteger)
    date: Mapped[date] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("kind IN ('allocate','withdraw')", name="ck_goal_allocations_kind"),
        CheckConstraint("amount > 0", name="ck_goal_allocations_amount_positive"),
    )


class AdvisorNote(Base):
    """Saran keuangan hari gajian per siklus (M6.5)."""

    __tablename__ = "advisor_notes"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    cycle_start: Mapped[date] = mapped_column(Date, unique=True)
    content: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    proposal: Mapped[dict] = mapped_column(JSON, default=dict)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
