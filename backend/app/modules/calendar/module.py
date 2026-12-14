from __future__ import annotations

from pathlib import Path

from app.core.contracts import JobSpec, Module
from app.modules.calendar.api import router as calendar_router
from app.modules.calendar.commands import COMMANDS, HELP_LINES, on_callback
from app.modules.calendar.jobs import morning_agenda_job, sync_installments_job
from app.modules.calendar.render import PREFIX
from app.modules.calendar.tools import TOOLS

PROMPT_TEXT = (Path(__file__).parent / "prompt.md").read_text(encoding="utf-8")


def build_module() -> Module:
    return Module(
        name="calendar",
        prompt=PROMPT_TEXT,
        tools=list(TOOLS),
        commands=dict(COMMANDS),
        jobs=[
            JobSpec("calendar.morning_agenda", "30 7 * * *", morning_agenda_job),
            JobSpec("calendar.sync_installments", "15 6 * * *", sync_installments_job),
        ],
        api=calendar_router,
        callbacks={PREFIX: on_callback},
        help_lines=list(HELP_LINES),
    )
