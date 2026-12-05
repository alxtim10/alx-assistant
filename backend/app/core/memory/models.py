from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, Integer, String, Text, func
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
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (Index("ix_messages_created_at", "created_at"),)
