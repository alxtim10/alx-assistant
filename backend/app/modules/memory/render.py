"""Teks card & balasan modul Memory."""
from __future__ import annotations

import uuid

from app.core.contracts import Reply
from app.core.memory.models import UserFact

PREFIX = "mem"


def cb(*parts: object) -> str:
    return ":".join([PREFIX, *[str(p) for p in parts]])


def remembered_card(f: UserFact, batch_id: uuid.UUID) -> Reply:
    return Reply(f"📝 Diingat: {f.fact}", [[("↩️ Undo", cb("u", batch_id.hex))]])


def updated_card(f: UserFact, batch_id: uuid.UUID) -> Reply:
    return Reply(f"✏️ Diperbarui (#f{f.id}): {f.fact}", [[("↩️ Undo", cb("u", batch_id.hex))]])


def forgotten_card(facts: list[UserFact], batch_id: uuid.UUID) -> Reply:
    if len(facts) == 1:
        text = f"🗑 Dilupakan: {facts[0].fact}"
    else:
        text = "🗑 Dilupakan:\n" + "\n".join(f"• {f.fact}" for f in facts)
    return Reply(text, [[("↩️ Undo", cb("u", batch_id.hex))]])


def list_facts_text(facts: list[UserFact]) -> str:
    if not facts:
        return "Belum ada fakta yang diingat."
    return "🧠 Fakta yang diingat:\n" + "\n".join(f"• [#f{f.id}] {f.fact}" for f in facts)


def memory_command_reply(facts: list[UserFact]) -> Reply:
    if not facts:
        return Reply("Belum ada fakta yang diingat.")
    lines = ["🧠 Memori tentang kamu:"]
    buttons: list[list[tuple[str, str]]] = []
    for f in facts:
        lines.append(f"• [#f{f.id}] {f.fact}")
        short = f.fact if len(f.fact) <= 24 else f.fact[:21] + "..."
        buttons.append([(f"🗑 Hapus #f{f.id}: {short}", cb("del", f.id))])
    return Reply("\n".join(lines), buttons)
