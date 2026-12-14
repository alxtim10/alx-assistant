"""REST API modul Memory untuk dashboard: user_facts, conversation_summaries, & log messages."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth.service import get_db
from app.core.memory.models import ConversationSummary, Message
from app.modules.finance.fmt import TZ
from app.modules.memory import service as svc

router = APIRouter(prefix="/memory", tags=["memory"])


def _now() -> datetime:
    return datetime.now(TZ)


class FactBody(BaseModel):
    fact: str = Field(min_length=1)


@router.get("/facts")
async def list_facts_api(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = await svc.list_facts(session)
    return {
        "items": [
            {
                "id": f.id,
                "fact": f.fact,
                "last_used_at": f.last_used_at.isoformat(),
                "created_at": f.created_at.isoformat(),
                "updated_at": f.updated_at.isoformat(),
            }
            for f in rows
        ]
    }


@router.post("/facts")
async def create_fact_api(
    body: FactBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    try:
        row, _ = await svc.remember_fact(
            session, fact=body.fact, now=_now(), source="dashboard"
        )
        await session.commit()
    except svc.MemoryError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"item": {"id": row.id, "fact": row.fact}}


@router.patch("/facts/{fact_id}")
async def update_fact_api(
    fact_id: int, body: FactBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    try:
        row, _ = await svc.update_fact(
            session, fact_id, fact=body.fact, now=_now(), source="dashboard"
        )
        await session.commit()
    except svc.MemoryError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"item": {"id": row.id, "fact": row.fact}}


@router.delete("/facts/{fact_id}")
async def delete_fact_api(
    fact_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    try:
        await svc.forget_fact(session, fact_id=fact_id, now=_now(), source="dashboard")
        await session.commit()
    except svc.MemoryError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {"ok": True}


@router.get("/summaries")
async def list_summaries_api(
    page: int = Query(1, ge=1),
    page_size: int = Query(14, ge=1, le=50),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    total = int(
        await session.scalar(select(func.count()).select_from(ConversationSummary)) or 0
    )
    rows = (
        await session.scalars(
            select(ConversationSummary)
            .order_by(ConversationSummary.date.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "date": r.date.isoformat(),
                "summary": r.summary,
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/messages")
async def list_messages_api(
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    total = int(await session.scalar(select(func.count()).select_from(Message)) or 0)
    rows = (
        await session.scalars(
            select(Message)
            .order_by(Message.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [
            {
                "id": m.id,
                "role": m.role,
                "msg_type": m.msg_type,
                "content": m.content,
                "tool_payload": m.tool_payload,
                "is_error": m.is_error,
                "model": m.model,
                "input_tokens": m.input_tokens,
                "output_tokens": m.output_tokens,
                "thinking_tokens": m.thinking_tokens,
                "latency_ms": m.latency_ms,
                "router_modules": m.router_modules,
                "router_confidence": m.router_confidence,
                "created_at": m.created_at.isoformat(),
            }
            for m in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }
