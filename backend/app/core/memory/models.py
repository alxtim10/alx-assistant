from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# BIGINT di Postgres; Integer di SQLite (hanya dipakai di test) supaya autoincrement jalan.
PK = BigInteger().with_variant(Integer, "sqlite")
JSON_TYPE = JSON().with_variant(JSONB, "postgresql")


class Message(Base):
    """Log semua pesan masuk/keluar. Juga sumber memori jangka pendek."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    role: Mapped[str] = mapped_column(String(16))  # user | assistant | tool
    # text | command | notice | photo | voice | ... (hanya 'text' masuk konteks LLM)
    msg_type: Mapped[str] = mapped_column(String(32), default="text", server_default="text")
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_payload: Mapped[dict | list | None] = mapped_column(JSON_TYPE, nullable=True)
    telegram_msg_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_error: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thinking_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (Index("ix_messages_created_at", "created_at"),)


class TelegramUpdate(Base):
    """Idempotency & recovery webhook Telegram (`update_id` unik)."""

    __tablename__ = "telegram_updates"

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    payload: Mapped[dict] = mapped_column(JSON_TYPE)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("status IN ('pending','done','failed')", name="ck_telegram_updates_status"),
        Index("ix_telegram_updates_status_received", "status", "received_at"),
    )
