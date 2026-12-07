"""finance m2: valuation, pay_from_account_id, merchant_rules, holdings

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

VIEW_M2 = """
CREATE OR REPLACE VIEW account_balances AS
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
            WHEN t.type IN ('adjustment','valuation') AND t.account_id = a.id THEN t.adjust_sign * t.amount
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

VIEW_M1 = """
CREATE OR REPLACE VIEW account_balances AS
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
    op.drop_constraint("ck_transactions_type", "transactions", type_="check")
    op.drop_constraint("ck_transactions_adjust_sign", "transactions", type_="check")
    op.create_check_constraint(
        "ck_transactions_type",
        "transactions",
        "type IN ('expense','income','transfer','adjustment','valuation')",
    )
    op.create_check_constraint(
        "ck_transactions_adjust_sign",
        "transactions",
        "(type IN ('adjustment','valuation') AND adjust_sign IN (-1, 1))"
        " OR (type NOT IN ('adjustment','valuation') AND adjust_sign IS NULL)",
    )
    op.execute(VIEW_M2)

    op.add_column(
        "installment_plans",
        sa.Column("pay_from_account_id", sa.BigInteger(), sa.ForeignKey("accounts.id"), nullable=True),
    )

    op.create_table(
        "merchant_rules",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("pattern", sa.String(128), nullable=False, unique=True),
        sa.Column("category_id", sa.BigInteger(), sa.ForeignKey("categories.id"), nullable=False),
        sa.Column("account_id", sa.BigInteger(), sa.ForeignKey("accounts.id"), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "holdings",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("account_id", sa.BigInteger(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("asset", sa.String(16), nullable=False),
        sa.Column("quantity", sa.Numeric(20, 8), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("account_id", "asset", name="uq_holdings_account_asset"),
        sa.CheckConstraint("quantity >= 0", name="ck_holdings_quantity_nonneg"),
    )


def downgrade() -> None:
    op.drop_table("holdings")
    op.drop_table("merchant_rules")
    op.drop_column("installment_plans", "pay_from_account_id")
    op.execute(VIEW_M1)
    op.drop_constraint("ck_transactions_adjust_sign", "transactions", type_="check")
    op.drop_constraint("ck_transactions_type", "transactions", type_="check")
    op.create_check_constraint(
        "ck_transactions_type",
        "transactions",
        "type IN ('expense','income','transfer','adjustment')",
    )
    op.create_check_constraint(
        "ck_transactions_adjust_sign",
        "transactions",
        "(type = 'adjustment' AND adjust_sign IN (-1, 1))"
        " OR (type <> 'adjustment' AND adjust_sign IS NULL)",
    )
