"""REST API modul Notes untuk dashboard."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import record
from app.core.auth.service import get_db
from app.modules.finance.fmt import TZ
from app.modules.notes import service as svc
from app.modules.notes.models import Note

router = APIRouter(prefix="/notes", tags=["notes"])


def _now() -> datetime:
    return datetime.now(TZ)


class NoteCreateBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    url: str | None = None


class NotePatchBody(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=200)
    content: str | None = Field(None, min_length=1)
    tags: list[str] | None = None
    url: str | None = None


def _serialize(n: Note) -> dict[str, Any]:
    return {
        "id": n.id,
        "title": n.title,
        "content": n.content,
        "tags": list(n.tags or []),
        "url": n.url,
        "source": n.source,
        "created_at": n.created_at.isoformat(),
        "updated_at": n.updated_at.isoformat(),
    }


@router.get("")
async def list_notes_api(
    q: str | None = Query(None),
    tag: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if q and q.strip():
        found = await svc.search_notes(session, q.strip(), tag=tag, limit=100)
        total = len(found)
        items = found[(page - 1) * page_size : page * page_size]
    else:
        conds = [Note.deleted_at.is_(None)]
        if tag and tag.strip():
            clean = tag.strip().lstrip("#").lower()
            conds.append(text(":tag = ANY(tags)").bindparams(tag=clean))
        total = int(await session.scalar(select(func.count()).select_from(Note).where(*conds)) or 0)
        items = list(
            (
                await session.scalars(
                    select(Note)
                    .where(*conds)
                    .order_by(Note.updated_at.desc(), Note.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).all()
        )

    tag_rows = (
        await session.scalars(select(Note.tags).where(Note.deleted_at.is_(None)))
    ).all()
    all_tags = sorted({t for row in tag_rows for t in (row or [])})
    return {
        "items": [_serialize(n) for n in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "tags": all_tags,
    }


@router.post("")
async def create_note_api(
    body: NoteCreateBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    try:
        n, _ = await svc.save_note(
            session,
            title=body.title,
            content=body.content,
            tags=body.tags,
            url=body.url,
            source="dashboard",
            now=_now(),
        )
        await session.commit()
    except svc.NoteError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"item": _serialize(n)}


@router.patch("/{note_id}")
async def update_note_api(
    note_id: int, body: NotePatchBody, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    now = _now()
    try:
        n = await svc.get_note(session, note_id)
        new_title = body.title if body.title is not None else n.title
        new_content = body.content if body.content is not None else n.content
        svc._check_secret(f"{new_title}\n{new_content}")
        before = svc._snapshot(n)
        if body.title is not None:
            n.title = body.title.strip()[:200]
        if body.content is not None:
            n.content = body.content.strip()
        if body.tags is not None:
            n.tags = svc.normalize_tags(body.tags)
        if body.url is not None:
            n.url = body.url.strip() or None
        n.updated_at = now
        await record(
            session,
            module=svc.MODULE,
            action="update",
            entity="note",
            entity_id=n.id,
            snapshot=before,
            source="dashboard",
            batch_id=uuid.uuid4(),
        )
        await session.commit()
    except svc.NoteError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"item": _serialize(n)}


@router.delete("/{note_id}")
async def delete_note_api(
    note_id: int, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    try:
        await svc.delete_note(session, note_id, now=_now(), source="dashboard")
        await session.commit()
    except svc.NoteError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from None
    return {"ok": True}
