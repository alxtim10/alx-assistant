"""finance: accounts, categories, transactions, cicilan, audit_log, view account_balances

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BALANCE_VIEW = """
CREATE VIEW account_balances AS
SELECT
    a.id   AS account_id,
    a.name AS name,
    a.type AS type,
    (a.opening_balance + COALESCE(SUM(
        CASE
            WHEN t.type = 'income'     AND t.account_id    = a.id THEN  t.amount
            WHEN t.type = 'expense'    AND t.account_id    = a.id THEN -t.amount
            WHEN t.type = 'transfer'   AND t.account_id    = a.id THEN -t.amount
            WHEN t.type = 'transfer'   AND t.to_account_id = a.id THEN  t.amount
            WHEN t.type = 'adjustment' AND t.account_id    = a.id THEN  t.adjust_sign * t.amount
            ELSE 0
        END
    ), 0))::bigint AS balance
FROM accounts a
LEFT JOIN transactions t
    ON t.deleted_at IS NULL
   AND (t.account_id = a.id OR t.to_account_id = a.id)
   AND (a.opening_balance_at IS NULL
        OR t.occurred_at >= (a.opening_balance_at::timestamp AT TIME ZONE 'Asia/Jakarta'))
WHERE a.track_balance
GROUP BY a.id, a.name, a.type, a.opening_balance
"""


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(64), nullable=False, unique=True),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("opening_balance", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("opening_balance_at", sa.Date(), nullable=True),
        sa.Column("aliases", postgresql.ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("track_balance", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("credit_limit", sa.BigInteger(), nullable=True),
        sa.Column("statement_day", sa.SmallInteger(), nullable=True),
        sa.Column("due_day", sa.SmallInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "type IN ('cash','bank','ewallet','investment','credit_card','paylater','loan')",
            name="ck_accounts_type",
        ),
    )
    op.create_index(
        "uq_accounts_one_default", "accounts", ["is_default"], unique=True,
        postgresql_where=sa.text("is_default"),
    )  # fmt: skip

    op.create_table(
        "categories",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("parent_id", sa.BigInteger(), sa.ForeignKey("categories.id"), nullable=True),
        sa.Column("icon", sa.String(16), nullable=True),
        sa.CheckConstraint("kind IN ('expense','income')", name="ck_categories_kind"),
        sa.UniqueConstraint("kind", "parent_id", "name", name="uq_categories_path"),
    )
    # NULL dianggap berbeda di UNIQUE biasa; kategori induk (parent NULL) perlu dijaga sendiri
    op.create_index(
        "uq_categories_root_name", "categories", ["kind", "name"], unique=True,
        postgresql_where=sa.text("parent_id IS NULL"),
    )  # fmt: skip

    op.create_table(
        "transactions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("type", sa.String(12), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("adjust_sign", sa.SmallInteger(), nullable=True),
        sa.Column("account_id", sa.BigInteger(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("to_account_id", sa.BigInteger(), sa.ForeignKey("accounts.id"), nullable=True),
        sa.Column("category_id", sa.BigInteger(), sa.ForeignKey("categories.id"), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("merchant", sa.Text(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(12), nullable=False, server_default="telegram"),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount > 0", name="ck_transactions_amount_positive"),
        sa.CheckConstraint(
            "type IN ('expense','income','transfer','adjustment')", name="ck_transactions_type"
        ),
        sa.CheckConstraint(
            "(type = 'transfer' AND to_account_id IS NOT NULL AND to_account_id <> account_id)"
            " OR (type <> 'transfer' AND to_account_id IS NULL)",
            name="ck_transactions_transfer_shape",
        ),
        sa.CheckConstraint(
            "(type = 'adjustment' AND adjust_sign IN (-1, 1))"
            " OR (type <> 'adjustment' AND adjust_sign IS NULL)",
            name="ck_transactions_adjust_sign",
        ),
    )
    op.create_index("ix_transactions_occurred_at", "transactions", ["occurred_at"])
    op.create_index("ix_transactions_account", "transactions", ["account_id"])
    op.create_index("ix_transactions_to_account", "transactions", ["to_account_id"])

    op.create_table(
        "installment_plans",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("account_id", sa.BigInteger(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("description", sa.String(128), nullable=False),
        sa.Column("principal", sa.BigInteger(), nullable=True),
        sa.Column("tenor_months", sa.Integer(), nullable=False),
        sa.Column("monthly_amount", sa.BigInteger(), nullable=True),
        sa.Column("monthly_fee", sa.BigInteger(), nullable=True),
        sa.Column("first_due_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.UniqueConstraint("account_id", "description", name="uq_installment_plans_key"),
        sa.CheckConstraint("status IN ('active','paid','cancelled')", name="ck_installment_status"),
    )
    op.create_table(
        "installment_schedule",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "plan_id", sa.BigInteger(),
            sa.ForeignKey("installment_plans.id", ondelete="CASCADE"), nullable=False,
        ),  # fmt: skip
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("paid_txn_id", sa.BigInteger(), sa.ForeignKey("transactions.id"), nullable=True),
        sa.UniqueConstraint("plan_id", "due_date", name="uq_installment_schedule_due"),
        sa.CheckConstraint("amount >= 0", name="ck_installment_schedule_amount"),
    )

    op.create_table(
        "finance_settings",
        sa.Column("key", sa.String(32), primary_key=True),
        sa.Column("value", sa.String(64), nullable=False),
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("module", sa.String(32), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("entity", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.BigInteger(), nullable=True),
        sa.Column("snapshot", postgresql.JSONB(), nullable=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_audit_log_batch", "audit_log", ["batch_id"])
    op.create_index("ix_audit_log_entity", "audit_log", ["entity", "entity_id"])

    op.execute(BALANCE_VIEW)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS account_balances")
    op.drop_table("audit_log")
    op.drop_table("finance_settings")
    op.drop_table("installment_schedule")
    op.drop_table("installment_plans")
    op.drop_table("transactions")
    op.drop_table("categories")
    op.drop_table("accounts")
