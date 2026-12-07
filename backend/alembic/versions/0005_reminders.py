"""reminders: tabel reminders & reminder_runs

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "reminders",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("schedule_type", sa.String(16), nullable=False),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cron_expr", sa.String(64), nullable=True),
        sa.Column("timezone", sa.String(32), nullable=False, server_default="Asia/Jakarta"),
        sa.Column("action_type", sa.String(16), nullable=False, server_default="notify"),
        sa.Column("action_payload", postgresql.JSONB(), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("source_message_id", sa.BigInteger(), nullable=True),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "schedule_type IN ('once','recurring')", name="ck_reminders_schedule_type"
        ),
        sa.CheckConstraint(
            "action_type IN ('notify','run_action')", name="ck_reminders_action_type"
        ),
        sa.CheckConstraint("status IN ('active','paused','done')", name="ck_reminders_status"),
    )
    op.create_index("ix_reminders_due", "reminders", ["status", "next_run_at"])

    op.create_table(
        "reminder_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "reminder_id",
            sa.BigInteger(),
            sa.ForeignKey("reminders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ran_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("output", sa.Text(), nullable=True),
    )
    op.create_index("ix_reminder_runs_reminder", "reminder_runs", ["reminder_id", "ran_at"])


def downgrade() -> None:
    op.drop_index("ix_reminder_runs_reminder", table_name="reminder_runs")
    op.drop_table("reminder_runs")
    op.drop_index("ix_reminders_due", table_name="reminders")
    op.drop_table("reminders")
