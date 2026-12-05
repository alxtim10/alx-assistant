"""Kontrak Module dan Tool (sesuai PRD) + daftar modul aktif.

M0 belum punya modul: ACTIVE_MODULES kosong. Modul baru cukup didaftarkan di sini.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from telegram.ext import CommandHandler


@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    message: str = ""


@dataclass
class JobSpec:
    name: str
    cron: str  # ekspresi cron, zona waktu Asia/Jakarta
    handler: Callable[..., Awaitable[None]]


@dataclass
class Tool:
    name: str
    description: str
    args: type[BaseModel]  # Pydantic -> JSON schema untuk LLM
    handler: Callable[..., Awaitable[ToolResult]]
    destructive: bool = False  # True -> lewat pending_actions + tombol


@dataclass
class Module:
    name: str
    prompt: str  # isi prompt.md modul
    tools: list[Tool]
    commands: dict[str, CommandHandler]  # /today, /balance, ...
    jobs: list[JobSpec]  # recap, purge trash, backup, ...
    api: APIRouter  # endpoint dashboard


ACTIVE_MODULES: list[Module] = []


def collect_tools(modules: list[Module]) -> list[Tool]:
    return [t for m in modules for t in m.tools]


def collect_prompts(modules: list[Module]) -> list[str]:
    return [m.prompt for m in modules if m.prompt.strip()]


def find_tool(modules: list[Module], name: str) -> Tool | None:
    return next((t for t in collect_tools(modules) if t.name == name), None)
