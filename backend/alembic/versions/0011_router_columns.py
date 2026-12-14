"""router M8: messages.router_modules, messages.router_confidence

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: Union[str, None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "messages",
        sa.Column(
            "router_modules",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
    )
    op.add_column(
        "messages",
        sa.Column("router_confidence", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("messages", "router_confidence")
    op.drop_column("messages", "router_modules")
