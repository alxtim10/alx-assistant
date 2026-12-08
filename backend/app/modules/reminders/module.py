from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter

from app.core.contracts import JobSpec, Module
from app.modules.reminders.api import router as reminders_router
from app.modules.reminders.commands import COMMANDS, HELP_LINES, on_callback
from app.modules.reminders.render import PREFIX
from app.modules.reminders.service import purge_deleted_reminders, run_due_reminders
from app.modules.reminders.tools import TOOLS

PROMPT_TEXT = (Path(__file__).parent / "prompt.md").read_text(encoding="utf-8")


def build_module() -> Module:
    return Module(
        name="reminders",
        prompt=PROMPT_TEXT,
        tools=list(TOOLS),
        commands=dict(COMMANDS),
        jobs=[JobSpec("reminders.purge_trash", "5 4 * * *", purge_deleted_reminders)],
        api=reminders_router,
        callbacks={PREFIX: on_callback},
        help_lines=list(HELP_LINES),
        tick_hooks=[run_due_reminders],
    )
