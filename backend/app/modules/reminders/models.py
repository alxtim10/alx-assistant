from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.memory.models import JSON_TYPE, PK
from app.db import Base


class Reminder(Base):
    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    schedule_type: Mapped[str] = mapped_column(String(16))  # once | recurring
    run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cron_expr: Mapped[str | None] = mapped_column(String(64), nullable=True)
    timezone: Mapped[str] = mapped_column(
        String(32), default="Asia/Jakarta", server_default="Asia/Jakarta"
    )
    action_type: Mapped[str] = mapped_column(
        String(16), default="notify", server_default="notify"
    )  # notify | run_action
    action_payload: Mapped[dict | None] = mapped_column(JSON_TYPE, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), default="active", server_default="active"
    )  # active | paused | done
    source_message_id: Mapped[int | None] = mapped_column(PK, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("schedule_type IN ('once','recurring')", name="ck_reminders_schedule_type"),
        CheckConstraint("action_type IN ('notify','run_action')", name="ck_reminders_action_type"),
        CheckConstraint("status IN ('active','paused','done')", name="ck_reminders_status"),
        Index("ix_reminders_due", "status", "next_run_at"),
    )


class ReminderRun(Base):
    __tablename__ = "reminder_runs"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    reminder_id: Mapped[int] = mapped_column(ForeignKey("reminders.id", ondelete="CASCADE"))
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    result: Mapped[str] = mapped_column(String(16))  # ok | failed
    output: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_reminder_runs_reminder", "reminder_id", "ran_at"),)
