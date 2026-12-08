from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter

from app.core.contracts import JobSpec, Module
from app.modules.notes.api import router as notes_router
from app.modules.notes.commands import COMMANDS, HELP_LINES, on_callback
from app.modules.notes.render import PREFIX
from app.modules.notes.service import purge_deleted_notes
from app.modules.notes.tools import TOOLS

PROMPT_TEXT = (Path(__file__).parent / "prompt.md").read_text(encoding="utf-8")


def build_module() -> Module:
    return Module(
        name="notes",
        prompt=PROMPT_TEXT,
        tools=list(TOOLS),
        commands=dict(COMMANDS),
        jobs=[JobSpec("notes.purge_trash", "10 4 * * *", purge_deleted_notes)],
        api=notes_router,
        callbacks={PREFIX: on_callback},
        help_lines=list(HELP_LINES),
    )
