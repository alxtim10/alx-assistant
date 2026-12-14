"""finance M6: budgets, cycle_plans, recurring_rules, installment_plans.source_txn_id

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "installment_plans",
        sa.Column("source_txn_id", sa.BigInteger(), sa.ForeignKey("transactions.id"), nullable=True),
    )

    op.create_table(
        "budgets",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("category_id", sa.BigInteger(), sa.ForeignKey("categories.id"), nullable=False, unique=True),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("warned_80_cycle", sa.Date(), nullable=True),
        sa.Column("warned_100_cycle", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount > 0", name="ck_budgets_amount_positive"),
    )

    op.create_table(
        "cycle_plans",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("cycle_start", sa.Date(), nullable=False, unique=True),
        sa.Column("income_total", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("installments_due", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("recurring_total", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("budget_total", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("free_amount", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "recurring_rules",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("description", sa.String(160), nullable=False),
        sa.Column("merchant", sa.String(128), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=True),
        sa.Column("account_id", sa.BigInteger(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("category_id", sa.BigInteger(), sa.ForeignKey("categories.id"), nullable=False),
        sa.Column("day_of_month", sa.SmallInteger(), nullable=False),
        sa.Column("ask_amount", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("last_triggered_on", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("day_of_month BETWEEN 1 AND 31", name="ck_recurring_day_of_month"),
        sa.CheckConstraint("amount IS NULL OR amount > 0", name="ck_recurring_amount_positive"),
    )


def downgrade() -> None:
    op.drop_table("recurring_rules")
    op.drop_table("cycle_plans")
    op.drop_table("budgets")
    op.drop_column("installment_plans", "source_txn_id")
