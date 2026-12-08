"""Logika bisnis modul Notes (markdown, tags, full-text search 'simple', soft delete, audit)."""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import AuditLog, record
from app.core.contracts import JobContext
from app.core.memory.secrets import detect_secret
from app.modules.notes.models import Note

log = logging.getLogger(__name__)

MODULE = "notes"
_URL_RE = re.compile(r"https?://\S+")


class NoteError(Exception):
    """Kesalahan yang aman ditampilkan ke LLM/pengguna."""


def normalize_tags(tags: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        t = raw.strip().lstrip("#").lower()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _extract_url(content: str, url: str | None) -> str | None:
    if url and url.strip():
        return url.strip()
    m = _URL_RE.search(content or "")
    return m.group(0).rstrip(".,);]") if m else None


def _snapshot(n: Note) -> dict[str, Any]:
    return {
        "id": n.id,
        "title": n.title,
        "content": n.content,
        "tags": list(n.tags or []),
        "url": n.url,
        "deleted_at": n.deleted_at.isoformat() if n.deleted_at else None,
    }


def _check_secret(text_val: str) -> None:
    reason = detect_secret(text_val)
    if reason:
        raise NoteError(
            f"Tidak bisa menyimpan ke notes karena terdeteksi {reason}. "
            "Demi keamanan, jangan simpan data rahasia seperti password, PIN, OTP, atau nomor kartu/rekening di bot."
        )


async def save_note(
    session: AsyncSession,
    *,
    title: str,
    content: str,
    tags: list[str] | None = None,
    url: str | None = None,
    source: str = "telegram",
    source_message_id: int | None = None,
    now: datetime,
) -> tuple[Note, uuid.UUID]:
    clean_title = title.strip()[:200]
    clean_content = content.strip()
    if not clean_title:
        raise NoteError("judul note tidak boleh kosong")
    if not clean_content:
        raise NoteError("isi note tidak boleh kosong")
    _check_secret(f"{clean_title}\n{clean_content}")

    note = Note(
        title=clean_title,
        content=clean_content,
        tags=normalize_tags(tags),
        url=_extract_url(clean_content, url),
        source=source,
        source_message_id=source_message_id,
        created_at=now,
        updated_at=now,
    )
    session.add(note)
    await session.flush()
    batch = uuid.uuid4()
    await record(
        session,
        module=MODULE,
        action="create",
        entity="note",
        entity_id=note.id,
        snapshot=None,
        source=source,
        batch_id=batch,
    )
    return note, batch


async def get_note(session: AsyncSession, note_id: int, *, include_deleted: bool = False) -> Note:
    n = await session.get(Note, note_id)
    if n is None or (n.deleted_at is not None and not include_deleted):
        raise NoteError(f"note #n{note_id} tidak ditemukan")
    return n


async def append_to_note(
    session: AsyncSession,
    *,
    note_id: int | None = None,
    query: str | None = None,
    addition: str | None = None,
    title: str | None = None,
    tags: list[str] | None = None,
    now: datetime,
    source: str = "telegram",
) -> tuple[Note, uuid.UUID]:
    if note_id is not None:
        note = await get_note(session, note_id)
    elif query and query.strip():
        found = await search_notes(session, query.strip(), limit=1)
        if not found:
            raise NoteError(f"tidak ada note yang cocok dengan {query!r}")
        note = found[0]
    else:
        raise NoteError("sebutkan note_id atau query note yang mau diubah")

    if addition is None and title is None and tags is None:
        raise NoteError("tidak ada perubahan untuk note ini")

    if addition is not None:
        _check_secret(addition)
    if title is not None:
        if not title.strip():
            raise NoteError("judul note tidak boleh kosong")
        _check_secret(title)

    before = _snapshot(note)
    if addition and addition.strip():
        note.content = f"{note.content.rstrip()}\n\n{addition.strip()}"
        if note.url is None:
            note.url = _extract_url(addition, None)
    if title is not None:
        note.title = title.strip()[:200]
    if tags is not None:
        note.tags = normalize_tags(list(note.tags or []) + tags)
    note.updated_at = now
    batch = uuid.uuid4()
    await record(
        session,
        module=MODULE,
        action="update",
        entity="note",
        entity_id=note.id,
        snapshot=before,
        source=source,
        batch_id=batch,
    )
    await session.flush()
    return note, batch


async def search_notes(
    session: AsyncSession,
    query: str,
    *,
    tag: str | None = None,
    limit: int = 10,
) -> list[Note]:
    q = query.strip()
    if not q:
        return await list_notes(session, tag=tag, limit=limit)

    like_q = f"%{q}%"
    tag_filter = ""
    params: dict[str, Any] = {"q": q, "like_q": like_q, "lim": limit}
    if tag and tag.strip():
        tag_filter = "AND :tag = ANY(tags)"
        params["tag"] = tag.strip().lstrip("#").lower()

    stmt = text(
        f"""
        SELECT id
        FROM notes
        WHERE deleted_at IS NULL
          {tag_filter}
          AND (
            search_vector @@ plainto_tsquery('simple', :q)
            OR array_to_string(tags, ' ') ILIKE :like_q
            OR title ILIKE :like_q
          )
        ORDER BY
          ts_rank(search_vector, plainto_tsquery('simple', :q)) DESC,
          updated_at DESC,
          id DESC
        LIMIT :lim
        """
    )
    ids = [r[0] for r in (await session.execute(stmt, params)).all()]
    if not ids:
        return []
    rows = {
        n.id: n for n in (await session.scalars(select(Note).where(Note.id.in_(ids)))).all()
    }
    return [rows[i] for i in ids if i in rows]


async def list_notes(
    session: AsyncSession, *, tag: str | None = None, limit: int = 10
) -> list[Note]:
    stmt = select(Note).where(Note.deleted_at.is_(None))
    if tag and tag.strip():
        clean_tag = tag.strip().lstrip("#").lower()
        stmt = stmt.where(text(":tag = ANY(tags)").bindparams(tag=clean_tag))
    stmt = stmt.order_by(Note.updated_at.desc(), Note.id.desc()).limit(limit)
    return list((await session.scalars(stmt)).all())


async def delete_note(
    session: AsyncSession, note_id: int, *, now: datetime, source: str = "telegram"
) -> tuple[Note, uuid.UUID]:
    note = await get_note(session, note_id)
    before = _snapshot(note)
    note.deleted_at = now
    note.updated_at = now
    batch = uuid.uuid4()
    await record(
        session,
        module=MODULE,
        action="delete",
        entity="note",
        entity_id=note.id,
        snapshot=before,
        source=source,
        batch_id=batch,
    )
    await session.flush()
    return note, batch


async def undo_note_batch(
    session: AsyncSession, batch_id: uuid.UUID, *, now: datetime, source: str = "telegram"
) -> tuple[Note, str] | None:
    rows = (
        await session.scalars(
            select(AuditLog)
            .where(
                AuditLog.batch_id == batch_id,
                AuditLog.module == MODULE,
                AuditLog.undone_at.is_(None),
                AuditLog.action.in_(("create", "update", "delete")),
            )
            .order_by(AuditLog.id.desc())
        )
    ).all()
    if not rows:
        return None
    row = rows[0]
    note = await session.get(Note, row.entity_id)
    if note is None:
        return None
    before_undo = _snapshot(note)
    if row.action == "create":
        note.deleted_at = now
        act = "dibatalkan"
    elif row.action == "update":
        snap = row.snapshot or {}
        for k in ("title", "content", "tags", "url"):
            if k in snap:
                setattr(note, k, snap[k])
        note.updated_at = now
        act = "perubahan dikembalikan"
    else:  # delete
        note.deleted_at = None
        note.updated_at = now
        act = "dipulihkan"
    row.undone_at = now
    await record(
        session,
        module=MODULE,
        action="undo",
        entity="note",
        entity_id=note.id,
        snapshot=before_undo,
        source=source,
        batch_id=uuid.uuid4(),
        undone_at=now,
    )
    await session.flush()
    return note, act


async def purge_deleted_notes(ctx: JobContext) -> None:
    """Hapus permanen notes di Trash yang sudah di-soft-delete > 30 hari."""
    cutoff = ctx.now - timedelta(days=30)
    res = await ctx.session.execute(
        delete(Note).where(Note.deleted_at.is_not(None), Note.deleted_at < cutoff)
    )
    if res.rowcount:
        log.info("notes.purge_trash: %d note dihapus permanen", res.rowcount)
    _ = func
