"""calendar M7: calendar_connections, calendar_oauth_states, installment_schedule.google_event_id

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: Union[str, None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "installment_schedule",
        sa.Column("google_event_id", sa.String(128), nullable=True),
    )

    op.create_table(
        "calendar_connections",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("provider", sa.String(32), nullable=False, unique=True, server_default="google"),
        sa.Column("calendar_id", sa.String(128), nullable=False, server_default="primary"),
        sa.Column("account_email", sa.String(160), nullable=True),
        sa.Column("encrypted_refresh_token", sa.Text(), nullable=False),
        sa.Column("sync_installments", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("status", sa.String(16), nullable=False, server_default="connected"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "calendar_oauth_states",
        sa.Column("state", sa.String(128), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("calendar_oauth_states")
    op.drop_table("calendar_connections")
    op.drop_column("installment_schedule", "google_event_id")
