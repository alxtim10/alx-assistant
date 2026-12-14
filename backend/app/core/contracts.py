"""Tipe kontrak Module/Tool. Dipisah dari registry supaya modul bisa mengimpornya
tanpa import melingkar (registry mengimpor modul aktif)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

# Tombol inline: baris -> [(label, callback_data)]
Buttons = list[list[tuple[str, str]]]


@dataclass
class Reply:
    """Balasan Telegram: teks polos + tombol inline opsional."""

    text: str
    buttons: Buttons = field(default_factory=list)
    force_reply: bool = False  # minta pengguna membalas pesan ini


@dataclass
class PendingRequest:
    """Permintaan konfirmasi sebelum eksekusi tool destructive."""

    module: str
    action: str
    payload: dict[str, Any]
    preview: str
    confirm_label: str = "Konfirmasi"
    ttl_minutes: int = 10


@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    message: str = ""
    card: Reply | None = None  # dikirim ke pengguna apa adanya
    extra_cards: list[Reply] = field(default_factory=list)
    # True: tool tulis yang sudah menghasilkan card final; kalau semua tool dalam satu
    # putaran terminal dan sukses, loop berhenti tanpa memanggil LLM lagi.
    terminal: bool = False
    pending: PendingRequest | None = None  # wajib diisi oleh tool destructive=True


@dataclass
class JobContext:
    session: AsyncSession
    bot: Any
    chat_id: int
    now: datetime
    settings: Any
    llm: Any = None
    advisor_llm: Any = None


@dataclass
class ToolContext:
    session: AsyncSession
    now: datetime
    chat_id: int | None = None
    source: str = "telegram"
    message_id: int | None = None  # messages.id dari pesan pengguna yang memicu tool
    advisor_llm: Any = None


@dataclass
class CommandContext:
    session: AsyncSession
    now: datetime
    args: str = ""
    chat_id: int | None = None


@dataclass
class CallbackContext:
    session: AsyncSession
    now: datetime
    parts: list[str]  # callback_data dipecah dengan ':' (tanpa prefix modul)
    chat_id: int | None = None
    message_id: int | None = None
    message_text: str | None = None  # teks pesan yang tombolnya ditekan
    reply_markup: Any = None  # InlineKeyboardMarkup asli pesan (jika ada)


@dataclass
class CallbackResult:
    answer: str | None = None  # toast kecil di Telegram
    edit: Reply | None = None  # ganti isi pesan yang tombolnya ditekan
    send: Reply | None = None  # kirim pesan baru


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
    handler: Callable[[Any, ToolContext], Awaitable[ToolResult]]
    destructive: bool = False  # True -> lewat pending_actions + tombol


CommandFn = Callable[[CommandContext], Awaitable[Reply]]
CallbackFn = Callable[[CallbackContext], Awaitable[CallbackResult]]


@dataclass
class Module:
    name: str
    prompt: str  # isi prompt.md modul
    tools: list[Tool]
    commands: dict[str, CommandFn]  # /today, /balance, ...
    jobs: list[JobSpec]  # recap, purge trash, backup, ...
    api: APIRouter  # endpoint dashboard
    # Opsional: prompt dinamis (placeholder diisi dari DB tiap request); menggantikan `prompt`
    prompt_builder: Callable[[AsyncSession], Awaitable[str]] | None = None
    # Opsional: handler tombol inline, kunci = prefix callback_data ("fin")
    callbacks: dict[str, CallbackFn] = field(default_factory=dict)
    # Opsional: baris bantuan command untuk /help
    help_lines: list[str] = field(default_factory=list)
    # Opsional: fungsi yang dijalankan setiap tick scheduler (30 detik)
    tick_hooks: list[Callable[[JobContext], Awaitable[Any]]] = field(default_factory=list)
