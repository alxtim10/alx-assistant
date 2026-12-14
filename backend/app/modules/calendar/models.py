from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.memory.models import PK
from app.db import Base


class CalendarConnection(Base):
    """Koneksi OAuth Google Calendar (refresh token disimpan terenkripsi Fernet)."""

    __tablename__ = "calendar_connections"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(32), unique=True, default="google", server_default="google")
    calendar_id: Mapped[str] = mapped_column(String(128), default="primary", server_default="primary")
    account_email: Mapped[str | None] = mapped_column(String(160), nullable=True)
    encrypted_refresh_token: Mapped[str] = mapped_column(Text)
    sync_installments: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    status: Mapped[str] = mapped_column(String(16), default="connected", server_default="connected")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CalendarOAuthState(Base):
    """State anti-CSRF sementara untuk Google OAuth callback (sekali pakai)."""

    __tablename__ = "calendar_oauth_states"

    state: Mapped[str] = mapped_column(String(128), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
