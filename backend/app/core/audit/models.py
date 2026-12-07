from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, String, Uuid, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.memory.models import JSON_TYPE, PK
from app.db import Base


class AuditLog(Base):
    """Jejak setiap ubah/hapus. `snapshot` = keadaan SEBELUM perubahan (null untuk create).
    Satu aksi pengguna (satu card) = satu `batch_id`, yang menjadi unit Undo."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(PK, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    module: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(16))  # create|update|delete|restore|undo
    entity: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[int | None] = mapped_column(PK, nullable=True)
    snapshot: Mapped[dict | None] = mapped_column(JSON_TYPE, nullable=True)
    source: Mapped[str] = mapped_column(String(16))  # telegram|dashboard|scheduler
    batch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_audit_log_batch", "batch_id"),
        Index("ix_audit_log_entity", "entity", "entity_id"),
    )


async def record(
    session: AsyncSession,
    *,
    module: str,
    action: str,
    entity: str,
    entity_id: int | None,
    snapshot: dict[str, Any] | None = None,
    source: str = "telegram",
    batch_id: uuid.UUID | None = None,
    undone_at: datetime | None = None,
) -> AuditLog:
    row = AuditLog(
        module=module, action=action, entity=entity, entity_id=entity_id,
        snapshot=snapshot, source=source, batch_id=batch_id, undone_at=undone_at,
    )  # fmt: skip
    session.add(row)
    await session.flush()
    return row
