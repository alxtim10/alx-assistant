from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from telegram import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction

from app.config import Settings
from app.core import registry
from app.core.confirmations import service as confirmations_service
from app.core.llm.client import LLMClient, LLMError, LLMUsage
from app.core.llm.loop import _merge_usage, run_llm_loop
from app.core.llm.prompt import build_system_prompt_with_budget
from app.core.llm.router import (
    detect_bypass,
    needs_all_modules_retry,
    route_message,
    select_modules,
)
from app.core.memory.messages import (
    add_message,
    find_by_telegram_id,
    recent_context,
    summarize_tool_payload,
    to_llm_messages,
)
from app.modules.memory.service import facts_for_prompt, recent_summaries_for_prompt
from app.core.memory.models import TelegramUpdate
from app.core.registry import (
    CallbackContext,
    CommandContext,
    Reply,
    ToolContext,
    collect_dynamic_prompts,
    find_callback,
    find_command,
)
from app.core.telegram.commands import parse_command, run_command

log = logging.getLogger(__name__)

TZ = ZoneInfo("Asia/Jakarta")
QUOTE_LIMIT = 500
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


def _chat_id_for(update: Update) -> int:
    if update.effective_chat is not None:
        return update.effective_chat.id
    if update.effective_user is not None:
        return update.effective_user.id
    return 0


class UpdateProcessor:
    def __init__(
        self,
        bot,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LLMClient,
        settings: Settings,
        modules: list[registry.Module] | None = None,
        clock: Callable[[], datetime] | None = None,
        advisor_llm: LLMClient | None = None,
        router_llm: LLMClient | None = None,
    ) -> None:
        self.bot = bot
        self.session_factory = session_factory
        self.llm = llm
        self.advisor_llm = advisor_llm
        self.router_llm = router_llm
        self.settings = settings
        self.modules = registry.ACTIVE_MODULES if modules is None else modules
        self.clock = clock or (lambda: datetime.now(TZ))
        self._chat_locks: dict[int, asyncio.Lock] = {}
        self._seen: deque[int] = deque(maxlen=500)  # fallback dedupe untuk submit() tanpa DB
        self._tasks: set[asyncio.Task] = set()

    def _lock_for(self, chat_id: int) -> asyncio.Lock:
        lock = self._chat_locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._chat_locks[chat_id] = lock
        return lock

    def _spawn(self, update: Update, *, tracked: bool) -> None:
        task = asyncio.create_task(self._safe_handle(update, tracked=tracked))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def enqueue(self, update: Update, raw_payload: dict | None = None) -> bool:
        """Simpan update_id ke telegram_updates (idempotent); kembalikan False jika duplikat
        atau bukan dari pemilik. Jika baru, jadwalkan pemrosesan di background."""
        user = update.effective_user
        if user is None or user.id != self.settings.allowed_telegram_id:
            return False

        payload = raw_payload if raw_payload is not None else update.to_dict()
        async with self.session_factory() as session:
            row = TelegramUpdate(
                update_id=update.update_id,
                status="pending",
                payload=payload,
                received_at=self.clock(),
            )
            session.add(row)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                log.info("update duplikat diabaikan: %s", update.update_id)
                return False

        self._spawn(update, tracked=True)
        return True

    def submit(self, update: Update) -> None:
        """Dipanggil jika tidak memakai enqueue() persisten; proses di background."""
        if update.update_id in self._seen:
            return
        self._seen.append(update.update_id)
        self._spawn(update, tracked=False)

    async def recover_pending(self) -> int:
        """Saat startup, proses ulang update `pending` yang umurnya < recovery_window_minutes."""
        now = self.clock()
        cutoff = now - timedelta(minutes=self.settings.recovery_window_minutes)
        scheduled = 0
        async with self.session_factory() as session:
            rows = (
                await session.scalars(
                    select(TelegramUpdate)
                    .where(TelegramUpdate.status == "pending")
                    .order_by(TelegramUpdate.update_id.asc())
                )
            ).all()
            for row in rows:
                rec = row.received_at
                if rec.tzinfo is None:
                    rec = rec.replace(tzinfo=timezone.utc)
                if rec < cutoff:
                    row.status = "failed"
                    row.processed_at = now
                    row.error = "expired before recovery"
                    continue
                upd = Update.de_json(row.payload, self.bot)
                if upd is None:
                    row.status = "failed"
                    row.processed_at = now
                    row.error = "invalid payload"
                    continue
                self._spawn(upd, tracked=True)
                scheduled += 1
            await session.commit()
        return scheduled

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _mark_update(self, update_id: int, status: str, error: str | None = None) -> None:
        async with self.session_factory() as session:
            row = await session.get(TelegramUpdate, update_id)
            if row is not None:
                row.status = status
                row.processed_at = self.clock()
                row.error = error
                await session.commit()

    async def _safe_handle(self, update: Update, *, tracked: bool = False) -> None:
        chat_id = _chat_id_for(update)
        async with self._lock_for(chat_id):
            try:
                await self.handle_update(update)
            except Exception as exc:  # noqa: BLE001
                log.exception("gagal memproses update %s", update.update_id)
                if tracked:
                    await self._mark_update(update.update_id, "failed", str(exc)[:500])
                return
            if tracked:
                await self._mark_update(update.update_id, "done")

    @staticmethod
    def _markup(reply: Reply):
        if reply.force_reply:
            return ForceReply(selective=False)
        if reply.buttons:
            return InlineKeyboardMarkup(
                [[InlineKeyboardButton(label, callback_data=data) for label, data in row]
                 for row in reply.buttons]
            )  # fmt: skip
        return None

    async def _send(self, chat_id: int, text: str, markup=None) -> int | None:
        last_id = None
        parts = chunk_text(text)
        for i, part in enumerate(parts):
            kwargs = {"reply_markup": markup} if markup is not None and i == len(parts) - 1 else {}
            sent = await self.bot.send_message(chat_id=chat_id, text=part, **kwargs)
            last_id = sent.message_id
        return last_id

    async def handle_update(self, update: Update) -> None:
        if update.callback_query is not None:
            await self._handle_callback(update)
            return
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
                    telegram_msg_id=message.message_id, created_at=self.clock(),
                )  # fmt: skip
                await self._reply(session, chat_id, UNSUPPORTED_TEXT, msg_type="notice")
                return

            text = message.text or ""
            if text.startswith("/"):
                await add_message(
                    session, role="user", content=text, msg_type="command",
                    telegram_msg_id=message.message_id, created_at=self.clock(),
                )  # fmt: skip
                await self._command(session, chat_id, text)
                return

            if getattr(message, "forward_origin", None) is not None:
                fwd_msg = await add_message(
                    session, role="user", content=text, msg_type="forward",
                    telegram_msg_id=message.message_id, created_at=self.clock(),
                )  # fmt: skip
                await self._reply_card(
                    session,
                    chat_id,
                    Reply(
                        "📌 Simpan pesan terusan ini ke notes?",
                        [[("✅ Ya", f"note:fyes:{fwd_msg.id}"), ("❌ Nggak", f"note:fno:{fwd_msg.id}")]],
                    ),
                    msg_type="notice",
                )
                return

            # Reply ke card/pesan: sertakan teks yang di-reply (berapa pun umurnya) supaya LLM tahu targetnya
            raw_text = text
            replied = message.reply_to_message
            quoted = getattr(replied, "text", None)
            orig = None
            if replied is not None:
                reply_tg_id = getattr(replied, "message_id", None)
                orig = await find_by_telegram_id(session, reply_tg_id) if reply_tg_id else None
                if not quoted and orig and orig.content:
                    quoted = orig.content
                if orig and orig.tool_payload:
                    summary = summarize_tool_payload(orig.tool_payload)
                    if summary:
                        quoted = f"{quoted or ''}\n[tools: {summary}]".strip()
            if quoted:
                text = f"[membalas pesan: {quoted[:QUOTE_LIMIT]}]\n{text}"

            user_msg = await add_message(
                session, role="user", content=text, telegram_msg_id=message.message_id,
                created_at=self.clock(),
            )  # fmt: skip
            await self._chat(
                session,
                chat_id,
                user_msg.id,
                replied_msg=orig,
                raw_user_text=raw_text,
            )

    async def _command(self, session: AsyncSession, chat_id: int, text: str) -> None:
        name = parse_command(text)
        args = text.strip().split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
        fn = find_command(self.modules, name)
        if fn is None:
            help_lines = [h for m in self.modules for h in m.help_lines]
            reply = run_command(name, self.settings.bot_name, help_lines)
            await self._reply(session, chat_id, reply, msg_type="command")
            return
        try:
            out = await fn(CommandContext(session, self.clock(), args, chat_id))
        except Exception:  # noqa: BLE001
            log.exception("command /%s gagal", name)
            await session.rollback()
            await self._reply(session, chat_id, ERROR_TEXT, msg_type="command", is_error=True)
            return
        await self._reply_card(session, chat_id, out, msg_type="command")

    async def _handle_callback(self, update: Update) -> None:
        cq = update.callback_query
        assert cq is not None
        # Whitelist yang sama dengan pesan: selain pemilik diabaikan total
        if cq.from_user is None or cq.from_user.id != self.settings.allowed_telegram_id:
            return
        parts = (cq.data or "").split(":")
        fn = (
            confirmations_service.on_callback
            if parts[0] == confirmations_service.PREFIX
            else find_callback(self.modules, parts[0])
        )
        msg = cq.message
        chat_id = getattr(msg, "chat_id", None) or cq.from_user.id
        if fn is None or msg is None:
            await self._answer(cq.id, "Tombol tidak dikenal")
            return
        async with self.session_factory() as session:
            try:
                result = await fn(
                    CallbackContext(
                        session, self.clock(), parts[1:], chat_id, msg.message_id,
                        getattr(msg, "text", None), getattr(msg, "reply_markup", None),
                    )  # fmt: skip
                )
            except Exception:  # noqa: BLE001
                log.exception("callback %s gagal", parts[0])
                await session.rollback()
                await self._answer(cq.id, "Maaf, ada gangguan")
                return
            await self._answer(cq.id, result.answer)
            if result.edit is not None:
                try:
                    await self.bot.edit_message_text(
                        chat_id=chat_id, message_id=msg.message_id, text=result.edit.text,
                        reply_markup=self._markup(result.edit),
                    )  # fmt: skip
                except Exception:  # noqa: BLE001
                    log.warning("edit_message_text gagal", exc_info=True)
            if result.send is not None:
                await self._reply_card(session, chat_id, result.send)

    async def _answer(self, callback_id: str, text: str | None) -> None:
        try:
            await self.bot.answer_callback_query(callback_query_id=callback_id, text=text)
        except Exception:  # noqa: BLE001
            log.debug("answer_callback_query gagal", exc_info=True)

    async def _reply(
        self,
        session: AsyncSession,
        chat_id: int,
        text: str,
        *,
        msg_type: str = "text",
        is_error: bool = False,
        tool_payload=None,
        usage: LLMUsage | None = None,
        router_modules: list[str] | None = None,
        router_confidence: float | None = None,
    ) -> None:
        tg_id = await self._send(chat_id, text)
        await add_message(
            session, role="assistant", content=text, msg_type=msg_type,
            telegram_msg_id=tg_id, is_error=is_error, tool_payload=tool_payload,
            model=usage.model if usage else None,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
            thinking_tokens=usage.thinking_tokens if usage else None,
            latency_ms=usage.latency_ms if usage else None,
            router_modules=router_modules,
            router_confidence=router_confidence,
            created_at=self.clock(),
        )  # fmt: skip

    async def _reply_card(
        self, session: AsyncSession, chat_id: int, reply: Reply, *, msg_type: str = "text",
        tool_payload=None, usage: LLMUsage | None = None,
        router_modules: list[str] | None = None, router_confidence: float | None = None,
    ) -> None:  # fmt: skip
        tg_id = await self._send(chat_id, reply.text, self._markup(reply))
        await add_message(
            session, role="assistant", content=reply.text, msg_type=msg_type,
            telegram_msg_id=tg_id, tool_payload=tool_payload,
            model=usage.model if usage else None,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
            thinking_tokens=usage.thinking_tokens if usage else None,
            latency_ms=usage.latency_ms if usage else None,
            router_modules=router_modules,
            router_confidence=router_confidence,
            created_at=self.clock(),
        )  # fmt: skip

    async def _chat(
        self,
        session: AsyncSession,
        chat_id: int,
        user_msg_id: int | None = None,
        *,
        replied_msg=None,
        raw_user_text: str | None = None,
    ) -> None:
        try:
            await self.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except Exception:  # noqa: BLE001
            log.debug("send_chat_action gagal", exc_info=True)

        try:
            now = self.clock()
            rows = await recent_context(
                session,
                self.settings.context_messages,
                max_age_hours=self.settings.context_hours,
                now=now,
            )
            llm_history = to_llm_messages(rows)
            prev_rows = rows[:-1] if (user_msg_id is not None and rows and rows[-1].id == user_msg_id) else rows
            query_text = (
                raw_user_text
                if raw_user_text is not None
                else (rows[-1].content or "" if rows else "")
            )
            decision = detect_bypass(
                replied_msg,
                prev_rows,
                self.modules,
                now=now,
            )
            if decision is None:
                decision = await route_message(
                    self.router_llm,
                    query_text,
                    confidence_threshold=self.settings.router_confidence_threshold,
                )

            active_modules = select_modules(self.modules, decision)
            prompts = await collect_dynamic_prompts(session, active_modules)
            user_facts = await facts_for_prompt(session)
            summaries = await recent_summaries_for_prompt(session, now=now)
            system, budget = build_system_prompt_with_budget(
                self.settings.bot_name,
                active_modules,
                now=now,
                user_facts=user_facts,
                summaries=summaries,
                prompts=prompts,
                history_messages=llm_history,
            )
            log.debug(
                "prompt_budget: total=%d (core=%d modules=%d facts=%d summaries=%d history=%d) router=%s conf=%.2f",
                budget.total,
                budget.core,
                budget.modules,
                budget.facts,
                budget.summaries,
                budget.history,
                decision.modules or ["all"],
                decision.confidence,
            )
            ctx = ToolContext(
                session, now, chat_id, message_id=user_msg_id, advisor_llm=self.advisor_llm
            )
            unloaded_names = (
                {t.name for m in self.modules for t in m.tools}
                - {t.name for m in active_modules for t in m.tools}
            )
            result = await run_llm_loop(
                self.llm, system, llm_history, active_modules,
                max_rounds=self.settings.llm_max_rounds,
                ctx=ctx,
                unloaded_tool_names=unloaded_names or None,
            )  # fmt: skip
            if needs_all_modules_retry(result, active_modules, self.modules):
                log.info(
                    "router fallback retry dengan semua modul (sebelumnya: %s)",
                    decision.modules or ["all"],
                )
                all_prompts = await collect_dynamic_prompts(session, self.modules)
                all_system, _ = build_system_prompt_with_budget(
                    self.settings.bot_name,
                    self.modules,
                    now=now,
                    user_facts=user_facts,
                    summaries=summaries,
                    prompts=all_prompts,
                    history_messages=llm_history,
                )
                retry_result = await run_llm_loop(
                    self.llm, all_system, llm_history, self.modules,
                    max_rounds=self.settings.llm_max_rounds,
                    ctx=ctx,
                )  # fmt: skip
                retry_result.usage = _merge_usage(result.usage, retry_result.usage)
                result = retry_result
                decision.modules = ["all"]
                decision.fallback = True
        except LLMError as exc:
            log.error("LLM gagal: %s", exc)
            # Disimpan dengan is_error=True; tidak masuk konteks berikutnya
            await self._reply(session, chat_id, ERROR_TEXT, is_error=True)
            return

        trace = result.trace or None
        usage = result.usage
        r_mods: list[str] | None = decision.modules if decision.modules else ["all"]
        r_conf: float | None = decision.confidence if not decision.fallback else 0.0
        for card in result.cards:
            await self._reply_card(
                session, chat_id, card, tool_payload=trace, usage=usage,
                router_modules=r_mods, router_confidence=r_conf,
            )
            trace = None  # jejak tool & telemetri disimpan sekali, di balasan pertama
            usage = None
            r_mods = None
            r_conf = None
        if result.text:
            await self._reply(
                session, chat_id, result.text, tool_payload=trace, usage=usage,
                router_modules=r_mods, router_confidence=r_conf,
            )
