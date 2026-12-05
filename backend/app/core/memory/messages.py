from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm.client import LLMMessage
from app.core.memory.models import Message


async def add_message(
    session: AsyncSession,
    *,
    role: str,
    content: str | None,
    msg_type: str = "text",
    tool_payload: Any = None,
    telegram_msg_id: int | None = None,
    is_error: bool = False,
) -> Message:
    msg = Message(
        role=role,
        msg_type=msg_type,
        content=content,
        tool_payload=tool_payload,
        telegram_msg_id=telegram_msg_id,
        is_error=is_error,
    )
    session.add(msg)
    await session.commit()
    return msg


async def recent_context(session: AsyncSession, limit: int = 20) -> list[Message]:
    """`limit` pesan teks terakhir (urut lama -> baru). Pesan error, command, notice,
    dan pesan non-teks tidak ikut."""
    stmt = (
        select(Message)
        .where(
            Message.msg_type == "text",
            Message.is_error.is_(False),
            Message.content.is_not(None),
            Message.role.in_(("user", "assistant")),
        )
        .order_by(Message.id.desc())
        .limit(limit)
    )
    rows = (await session.scalars(stmt)).all()
    return list(reversed(rows))


def to_llm_messages(rows: list[Message]) -> list[LLMMessage]:
    return [LLMMessage(role=r.role, text=r.content) for r in rows]  # type: ignore[arg-type]
