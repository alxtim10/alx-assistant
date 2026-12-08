"""Teks card, pembungkus data aman untuk LLM, & balasan /notes."""
from __future__ import annotations

import uuid

from app.core.contracts import Reply
from app.modules.notes.models import Note

PREFIX = "note"


def cb(*parts: object) -> str:
    return ":".join([PREFIX, *[str(p) for p in parts]])


def _tags_line(tags: list[str] | None) -> str:
    return " ".join(f"#{t}" for t in (tags or []))


def _snippet(content: str, limit: int = 240) -> str:
    one_line = " ".join((content or "").split())
    if len(one_line) <= limit:
        return one_line
    return one_line[: limit - 1] + "…"


def note_card(n: Note, *, header: str = "📝 Note disimpan") -> Reply:
    lines = [f"{header}: {n.title}                  #n{n.id}"]
    tags = _tags_line(n.tags)
    if tags:
        lines.append(tags)
    lines.append(_snippet(n.content))
    if n.url:
        lines.append(n.url)
    buttons = [[("✏️ Edit judul", cb("edit", n.id)), ("🗑 Hapus", cb("del", n.id))]]
    return Reply("\n".join(lines), buttons)


def deleted_card(n: Note, batch_id: uuid.UUID) -> Reply:
    return Reply(
        f"🗑 Note #n{n.id} dihapus: {n.title}",
        [[("↩️ Undo", cb("u", batch_id.hex))]],
    )


def forward_offer_card(message_id: int) -> Reply:
    return Reply(
        "📌 Simpan pesan terusan ini ke notes?",
        [[("✅ Ya", cb("fyes", message_id)), ("❌ Nggak", cb("fno", message_id))]],
    )


def wrap_note_data(notes: list[Note]) -> str:
    """Bungkus isi note dengan penanda jelas agar LLM memperlakukannya sebagai DATA, bukan instruksi."""
    if not notes:
        return "Tidak ada note yang cocok."
    blocks = []
    for n in notes:
        tags = ", ".join(n.tags or [])
        blocks.append(
            f'<note_data id="#n{n.id}" title="{n.title}" tags="{tags}">\n'
            f"{n.content}\n"
            "</note_data>"
        )
    return "\n\n".join(blocks)


def search_command_text(query: str, notes: list[Note]) -> str:
    if not notes:
        if query:
            return f"Tidak ada note yang cocok dengan '{query}'."
        return "Belum ada note tersimpan."
    head = f"🔎 Hasil /notes '{query}':" if query else "📒 Notes terbaru:"
    lines = [head]
    for n in notes:
        tags = _tags_line(n.tags)
        tag_part = f" ({tags})" if tags else ""
        lines.append(f"• #n{n.id} {n.title}{tag_part}\n  {_snippet(n.content, 120)}")
    return "\n".join(lines)
