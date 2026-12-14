"""Daftar modul aktif + helper. Tipe kontrak ada di app.core.contracts (di-re-export di sini).

Modul baru cukup didaftarkan di ACTIVE_MODULES.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import (  # noqa: F401  (re-export)
    Buttons,
    CallbackContext,
    CallbackResult,
    CommandContext,
    JobContext,
    JobSpec,
    Module,
    PendingRequest,
    Reply,
    Tool,
    ToolContext,
    ToolResult,
)
from app.modules.calendar.module import build_module as _build_calendar
from app.modules.finance.module import build_module as _build_finance
from app.modules.memory.module import build_module as _build_memory
from app.modules.notes.module import build_module as _build_notes
from app.modules.reminders.module import build_module as _build_reminders

ACTIVE_MODULES: list[Module] = [
    _build_finance(),
    _build_reminders(),
    _build_notes(),
    _build_memory(),
    _build_calendar(),
]


def collect_tools(modules: list[Module]) -> list[Tool]:
    return [t for m in modules for t in m.tools]


def collect_prompts(modules: list[Module]) -> list[str]:
    return [m.prompt for m in modules if m.prompt.strip()]


async def collect_dynamic_prompts(session: AsyncSession, modules: list[Module]) -> list[str]:
    """Prompt tiap modul; yang punya prompt_builder diisi dari DB."""
    out: list[str] = []
    for m in modules:
        text = await m.prompt_builder(session) if m.prompt_builder else m.prompt
        if text.strip():
            out.append(text)
    return out


def find_tool(modules: list[Module], name: str) -> Tool | None:
    return next((t for t in collect_tools(modules) if t.name == name), None)


def find_command(modules: list[Module], name: str):
    for m in modules:
        if name in m.commands:
            return m.commands[name]
    return None


def find_callback(modules: list[Module], prefix: str):
    for m in modules:
        if prefix in m.callbacks:
            return m.callbacks[prefix]
    return None
