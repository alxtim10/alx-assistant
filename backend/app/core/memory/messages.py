from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm.client import LLMMessage
from app.core.memory.models import Message


def _fmt_int(n: Any) -> str:
    try:
        return f"{int(n):,}".replace(",", ".")
    except (TypeError, ValueError):
        return str(n)


def summarize_tool_payload(payload: Any) -> str:
    """Ringkas `tool_payload` menjadi satu baris pendek untuk konteks LLM (DB tetap lengkap)."""
    if not isinstance(payload, list) or not payload:
        return ""
    parts: list[str] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        name = entry.get("tool", "?")
        res = entry.get("result") or {}
        ok = bool(res.get("ok"))
        data = res.get("data") or {}
        if ok and name == "log_transactions" and isinstance(data.get("transactions"), list):
            for t in data["transactions"]:
                bits = [
                    f"logged #{t.get('id')}",
                    t.get("description") or t.get("type"),
                    _fmt_int(t.get("amount")),
                    t.get("category"),
                    t.get("account"),
                ]
                parts.append(" ".join(str(b) for b in bits if b))
        elif ok and name == "edit_transaction" and isinstance(data.get("transaction"), dict):
            t = data["transaction"]
            bits = [
                f"edited #{t.get('id')}",
                t.get("description") or t.get("type"),
                _fmt_int(t.get("amount")),
                t.get("category"),
                t.get("account"),
            ]
            parts.append(" ".join(str(b) for b in bits if b))
        elif ok and name == "delete_transactions" and isinstance(data.get("deleted"), list):
            ids = ", ".join(f"#{i}" for i in data["deleted"])
            parts.append(f"deleted {ids}")
        elif ok and name == "set_balance" and "account" in data:
            parts.append(f"set_balance {data.get('account')} -> {_fmt_int(data.get('new'))}")
        else:
            parts.append(f"{name}({'ok' if ok else 'err'})")
    return "; ".join(parts)


async def add_message(
    session: AsyncSession,
    *,
    role: str,
    content: str | None,
    msg_type: str = "text",
    tool_payload: Any = None,
    telegram_msg_id: int | None = None,
    is_error: bool = False,
    model: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    thinking_tokens: int | None = None,
    latency_ms: int | None = None,
    router_modules: list[str] | None = None,
    router_confidence: float | None = None,
    created_at: datetime | None = None,
) -> Message:
    ts = created_at or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    ts = ts.astimezone(timezone.utc)
    if session.bind is not None and session.bind.dialect.name == "sqlite":
        ts = ts.replace(tzinfo=None)
    msg = Message(
        role=role,
        msg_type=msg_type,
        content=content,
        tool_payload=tool_payload,
        telegram_msg_id=telegram_msg_id,
        is_error=is_error,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        thinking_tokens=thinking_tokens,
        latency_ms=latency_ms,
        router_modules=router_modules,
        router_confidence=router_confidence,
        created_at=ts,
    )
    session.add(msg)
    await session.commit()
    return msg


async def find_by_telegram_id(session: AsyncSession, telegram_msg_id: int) -> Message | None:
    stmt = (
        select(Message)
        .where(Message.telegram_msg_id == telegram_msg_id)
        .order_by(Message.id.desc())
        .limit(1)
    )
    return await session.scalar(stmt)


async def recent_context(
    session: AsyncSession,
    limit: int = 20,
    *,
    max_age_hours: int | None = 6,
    now: datetime | None = None,
) -> list[Message]:
    """`limit` pesan teks terakhir dalam `max_age_hours` jam terakhir (urut lama -> baru).
    Pesan error, command, notice, dan pesan non-teks tidak ikut."""
    stmt = select(Message).where(
        Message.msg_type == "text",
        Message.is_error.is_(False),
        Message.content.is_not(None),
        Message.role.in_(("user", "assistant")),
    )
    if max_age_hours is not None:
        ref = now or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        cutoff = ref.astimezone(timezone.utc) - timedelta(hours=max_age_hours)
        if session.bind is not None and session.bind.dialect.name == "sqlite":
            cutoff = cutoff.replace(tzinfo=None)
        stmt = stmt.where(Message.created_at >= cutoff)
    stmt = stmt.order_by(Message.id.desc()).limit(limit)
    rows = (await session.scalars(stmt)).all()
    return list(reversed(rows))


def to_llm_messages(rows: list[Message]) -> list[LLMMessage]:
    out: list[LLMMessage] = []
    for r in rows:
        text = r.content or ""
        if r.role == "assistant" and r.tool_payload:
            summary = summarize_tool_payload(r.tool_payload)
            if summary:
                text = f"{text}\n[tools: {summary}]" if text else f"[tools: {summary}]"
        out.append(LLMMessage(role=r.role, text=text))  # type: ignore[arg-type]
    return out
