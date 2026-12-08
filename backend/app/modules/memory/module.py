from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter

from app.core.contracts import JobSpec, Module
from app.modules.memory.api import router as memory_router
from app.modules.memory.commands import COMMANDS, HELP_LINES, on_callback
from app.modules.memory.render import PREFIX
from app.modules.memory.service import daily_summary_job, purge_deleted_facts
from app.modules.memory.tools import TOOLS

PROMPT_TEXT = (Path(__file__).parent / "prompt.md").read_text(encoding="utf-8")


def build_module() -> Module:
    return Module(
        name="memory",
        prompt=PROMPT_TEXT,
        tools=list(TOOLS),
        commands=dict(COMMANDS),
        jobs=[
            JobSpec("memory.daily_summary", "0 3 * * *", daily_summary_job),
            JobSpec("memory.purge_trash", "15 4 * * *", purge_deleted_facts),
        ],
        api=memory_router,
        callbacks={PREFIX: on_callback},
        help_lines=list(HELP_LINES),
    )
