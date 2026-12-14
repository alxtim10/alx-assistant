from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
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
    router_modules: Mapped[list[str] | None] = mapped_column(JSON_TYPE, nullable=True)
    router_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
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


class UserFact(Base):
    """Fakta jangka panjang tentang pengguna (masuk ke ABOUT THE USER di system prompt)."""

    __tablename__ = "user_facts"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    fact: Mapped[str] = mapped_column(Text)
    source_message_id: Mapped[int | None] = mapped_column(PK, nullable=True)
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_user_facts_active", "deleted_at", "last_used_at"),)


class ConversationSummary(Base):
    """Ringkasan obrolan harian (dibuat job 03:00 WIB)."""

    __tablename__ = "conversation_summaries"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    date: Mapped[date] = mapped_column(Date, unique=True)
    summary: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
