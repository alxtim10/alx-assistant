from __future__ import annotations

import asyncio
import logging
from collections import deque

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from telegram import Update
from telegram.constants import ChatAction

from app.config import Settings
from app.core import registry
from app.core.llm.client import LLMClient, LLMError
from app.core.llm.loop import run_llm_loop
from app.core.llm.prompt import build_system_prompt
from app.core.memory.messages import add_message, recent_context, to_llm_messages
from app.core.telegram.commands import parse_command, run_command

log = logging.getLogger(__name__)

TG_LIMIT = 4096
ERROR_TEXT = "Maaf, lagi ada gangguan di sisiku. Coba kirim lagi sebentar lagi ya."
UNSUPPORTED_TEXT = "Maaf, jenis pesan ini belum didukung. Kirim teks aja dulu ya."
_NON_TEXT_TYPES = (
    "photo", "voice", "video", "video_note", "audio", "document",
    "sticker", "animation", "location", "contact", "poll",
)  # fmt: skip


def detect_type(message) -> str:
    if message.text is not None:
        return "text"
    for name in _NON_TEXT_TYPES:
        if getattr(message, name, None):
            return name
    return "other"


def chunk_text(text: str, limit: int = TG_LIMIT) -> list[str]:
    return [text[i : i + limit] for i in range(0, len(text), limit)] or [""]


class UpdateProcessor:
    def __init__(
        self,
        bot,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LLMClient,
        settings: Settings,
        modules: list[registry.Module] | None = None,
    ) -> None:
        self.bot = bot
        self.session_factory = session_factory
        self.llm = llm
        self.settings = settings
        self.modules = registry.ACTIVE_MODULES if modules is None else modules
        self._lock = asyncio.Lock()  # satu pesan diproses satu per satu
        self._seen: deque[int] = deque(maxlen=500)  # dedupe retry Telegram
        self._tasks: set[asyncio.Task] = set()

    def submit(self, update: Update) -> None:
        """Dipanggil webhook: balas 200 ke Telegram secepatnya, proses di background."""
        if update.update_id in self._seen:
            return
        self._seen.append(update.update_id)
        task = asyncio.create_task(self._safe_handle(update))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _safe_handle(self, update: Update) -> None:
        try:
            async with self._lock:
                await self.handle_update(update)
        except Exception:  # noqa: BLE001
            log.exception("gagal memproses update %s", update.update_id)

    async def _send(self, chat_id: int, text: str) -> int | None:
        last_id = None
        for part in chunk_text(text):
            sent = await self.bot.send_message(chat_id=chat_id, text=part)
            last_id = sent.message_id
        return last_id

    async def handle_update(self, update: Update) -> None:
        message = update.message
        user = update.effective_user
        # Whitelist: selain pemilik diabaikan total (tidak disimpan, tidak dibalas)
        if message is None or user is None or user.id != self.settings.allowed_telegram_id:
            return

        chat_id = message.chat_id
        kind = detect_type(message)

        async with self.session_factory() as session:
            if kind != "text":
                # Caption foto diabaikan; hanya tipe pesan yang dicatat
                await add_message(
                    session, role="user", content=None, msg_type=kind,
                    telegram_msg_id=message.message_id,
                )  # fmt: skip
                await self._reply(session, chat_id, UNSUPPORTED_TEXT, msg_type="notice")
                return

            text = message.text or ""
            if text.startswith("/"):
                await add_message(
                    session, role="user", content=text, msg_type="command",
                    telegram_msg_id=message.message_id,
                )  # fmt: skip
                reply = run_command(parse_command(text), self.settings.bot_name)
                await self._reply(session, chat_id, reply, msg_type="command")
                return

            await add_message(
                session, role="user", content=text, telegram_msg_id=message.message_id
            )
            await self._chat(session, chat_id)

    async def _reply(
        self,
        session: AsyncSession,
        chat_id: int,
        text: str,
        *,
        msg_type: str = "text",
        is_error: bool = False,
        tool_payload=None,
    ) -> None:
        tg_id = await self._send(chat_id, text)
        await add_message(
            session, role="assistant", content=text, msg_type=msg_type,
            telegram_msg_id=tg_id, is_error=is_error, tool_payload=tool_payload,
        )  # fmt: skip

    async def _chat(self, session: AsyncSession, chat_id: int) -> None:
        try:
            await self.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except Exception:  # noqa: BLE001
            log.debug("send_chat_action gagal", exc_info=True)

        try:
            rows = await recent_context(session, self.settings.context_messages)
            system = build_system_prompt(self.settings.bot_name, self.modules)
            result = await run_llm_loop(
                self.llm, system, to_llm_messages(rows), self.modules,
                max_rounds=self.settings.llm_max_rounds,
            )  # fmt: skip
        except LLMError as exc:
            log.error("LLM gagal: %s", exc)
            # Disimpan dengan is_error=True; tidak masuk konteks berikutnya
            await self._reply(session, chat_id, ERROR_TEXT, is_error=True)
            return

        await self._reply(session, chat_id, result.text, tool_payload=result.trace or None)
