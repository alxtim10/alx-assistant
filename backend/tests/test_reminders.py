"""Test Bagian C (M2): modul Reminders, snooze, recurring 3 jadwal berikutnya, /reminders."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import select
from telegram import Update

from app.config import Settings
from app.core.audit.models import AuditLog
from app.core.contracts import JobContext
from app.core.llm.client import LLMClient, LLMMessage, LLMResponse, ToolCall
from app.core.scheduler.engine import Scheduler
from app.core.telegram.handler import UpdateProcessor
from app.modules.reminders.models import Reminder, ReminderRun
from app.modules.reminders.module import build_module
from app.modules.reminders.service import purge_deleted_reminders

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 7, 15, 0, tzinfo=TZ)

SETTINGS = Settings(
    telegram_token="1:x",
    telegram_webhook_secret="s",
    allowed_telegram_id=42,
    gemini_api_key="k",
    database_url="sqlite+aiosqlite:///:memory:",
)


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str, object]] = []
        self.edited: list[tuple[int, str, object]] = []
        self.answered: list[tuple[str, str | None]] = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=5000 + len(self.sent))

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edited.append((message_id, text, reply_markup))

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answered.append((callback_query_id, text))

    async def send_chat_action(self, chat_id, action):
        pass


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self._queue = list(responses)

    async def generate(self, system, messages, tools):
        return self._queue.pop(0)


def _msg_update(text: str, *, update_id: int = 1, uid: int = 42):
    return Update.de_json(
        {
            "update_id": update_id,
            "message": {
                "message_id": update_id,
                "date": 0,
                "chat": {"id": uid, "type": "private"},
                "from": {"id": uid, "is_bot": False, "first_name": "A"},
                "text": text,
            },
        },
        None,
    )


def _cb_update(data: str, *, msg_id: int = 5001, msg_text: str = "", uid: int = 42, update_id: int = 100):
    return Update.de_json(
        {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb-{update_id}",
                "from": {"id": uid, "is_bot": False, "first_name": "A"},
                "chat_instance": "ci",
                "data": data,
                "message": {
                    "message_id": msg_id,
                    "date": 0,
                    "chat": {"id": uid, "type": "private"},
                    "text": msg_text,
                },
            },
        },
        None,
    )


def _buttons(markup) -> list[tuple[str, str]]:
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


# --------------------------------------------------------------------------- 1. One-time + fire + snooze + done


async def test_once_reminder_fires_tomorrow_9am_and_snoozes(pg_session_factory):
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "create_reminder",
                        {
                            "title": "Follow up runner",
                            "schedule_type": "once",
                            "run_at": "2026-12-08T09:00:00+07:00",
                        },
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "create_reminder",
                            {
                                "title": "Follow up runner",
                                "schedule_type": "once",
                                "run_at": "2026-12-08T09:00:00+07:00",
                            },
                        )
                    ],
                ),
            )
        ]
    )
    bot = FakeBot()
    mod = build_module()
    clock_now = NOW
    p = UpdateProcessor(bot, pg_session_factory, llm, SETTINGS, modules=[mod], clock=lambda: clock_now)

    await p.handle_update(_msg_update("ingetin besok jam 9 follow up runner", update_id=1))
    _, card_text, card_markup = bot.sent[-1]
    assert 'Reminder dibuat: "Follow up runner"' in card_text
    assert "8 Des 2026" in card_text and "09:00 WIB" in card_text
    assert "#r1" in card_text
    assert [lbl for lbl, _ in _buttons(card_markup)] == ["✏️ Ubah", "⏸ Pause", "🗑 Hapus"]

    # Scheduler tick sebelum jatuh tempo -> belum berbunyi
    sched = Scheduler(pg_session_factory, bot, SETTINGS, [mod], clock=lambda: clock_now)
    await sched.sync_jobs(NOW)
    await sched.tick(datetime(2026, 12, 8, 8, 59, tzinfo=TZ))
    assert len(bot.sent) == 1

    # Besok 09:00 WIB -> berbunyi dengan tombol Done & snooze
    fired_at = datetime(2026, 12, 8, 9, 0, tzinfo=TZ)
    clock_now = fired_at
    await sched.tick(fired_at)
    assert len(bot.sent) == 2
    _, fire_text, fire_markup = bot.sent[-1]
    assert "Reminder #r1" in fire_text and "Follow up runner" in fire_text
    fire_btns = dict(_buttons(fire_markup))
    assert set(fire_btns) == {"✅ Done", "⏱ 10m", "⏱ 1j", "📅 Besok"}

    async with pg_session_factory() as s:
        runs = (await s.scalars(select(ReminderRun))).all()
    assert len(runs) == 1 and runs[0].result == "ok"

    # Snooze 10 menit -> next_run_at = 09:10 WIB, status active
    await p.handle_update(_cb_update(fire_btns["⏱ 10m"], update_id=2))
    async with pg_session_factory() as s:
        r = await s.get(Reminder, 1)
    assert r.status == "active"
    assert r.next_run_at.astimezone(TZ) == datetime(2026, 12, 8, 9, 10, tzinfo=TZ)

    # Snooze 1 jam -> next_run_at = 10:00 WIB
    await p.handle_update(_cb_update(fire_btns["⏱ 1j"], update_id=3))
    async with pg_session_factory() as s:
        r = await s.get(Reminder, 1)
    assert r.next_run_at.astimezone(TZ) == datetime(2026, 12, 8, 10, 0, tzinfo=TZ)

    # Snooze besok -> besok 09:00 WIB
    await p.handle_update(_cb_update(fire_btns["📅 Besok"], update_id=4))
    async with pg_session_factory() as s:
        r = await s.get(Reminder, 1)
    assert r.next_run_at.astimezone(TZ) == datetime(2026, 12, 9, 9, 0, tzinfo=TZ)

    # Done -> status done
    await p.handle_update(_cb_update(fire_btns["✅ Done"], update_id=5))
    async with pg_session_factory() as s:
        r = await s.get(Reminder, 1)
    assert r.status == "done" and r.next_run_at is None


# --------------------------------------------------------------------------- 2. Recurring + 3 jadwal berikutnya


async def test_recurring_reminder_shows_3_occurrences_and_advances(pg_session_factory):
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "create_reminder",
                        {
                            "title": "Bayar listrik mobil",
                            "schedule_type": "recurring",
                            "cron_expr": "0 9 18 * *",
                        },
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "create_reminder",
                            {
                                "title": "Bayar listrik mobil",
                                "schedule_type": "recurring",
                                "cron_expr": "0 9 18 * *",
                            },
                        )
                    ],
                ),
            )
        ]
    )
    bot = FakeBot()
    mod = build_module()
    p = UpdateProcessor(bot, pg_session_factory, llm, SETTINGS, modules=[mod], clock=lambda: NOW)

    await p.handle_update(_msg_update("tiap tanggal 18 ingetin bayar listrik mobil", update_id=1))
    _, text, _ = bot.sent[-1]
    assert 'Reminder dibuat: "Bayar listrik mobil"' in text
    assert "Tiap tanggal 18, jam 09:00 WIB" in text
    assert "18 Des · 18 Jan · 18 Feb" in text

    # Tick pada 18 Des 09:00 WIB -> berbunyi dan maju ke 18 Jan 2027 09:00 WIB
    sched = Scheduler(pg_session_factory, bot, SETTINGS, [mod], clock=lambda: NOW)
    await sched.sync_jobs(NOW)
    await sched.tick(datetime(2026, 12, 18, 9, 0, tzinfo=TZ))
    assert len(bot.sent) == 2

    async with pg_session_factory() as s:
        r = await s.get(Reminder, 1)
    assert r.status == "active"
    assert r.next_run_at.astimezone(TZ) == datetime(2027, 1, 18, 9, 0, tzinfo=TZ)


# --------------------------------------------------------------------------- 3. Update, Pause/Resume, Delete, /reminders, run_action blocked


async def test_reminder_crud_buttons_commands_and_run_action_rejected(pg_session_factory):
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "create_reminder",
                        {
                            "title": "Restart app",
                            "schedule_type": "once",
                            "run_at": "2026-12-08T09:00:00+07:00",
                            "action_type": "run_action",
                        },
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "create_reminder",
                            {
                                "title": "Restart app",
                                "schedule_type": "once",
                                "run_at": "2026-12-08T09:00:00+07:00",
                                "action_type": "run_action",
                            },
                        )
                    ],
                ),
            ),
            LLMResponse(
                text="run_action belum tersedia sampai M5.",
                tool_calls=[],
                message=LLMMessage(role="assistant", text="run_action belum tersedia sampai M5."),
            ),
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "create_reminder",
                        {
                            "title": "Minum vitamin",
                            "schedule_type": "recurring",
                            "cron_expr": "0 8 * * *",
                        },
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "create_reminder",
                            {
                                "title": "Minum vitamin",
                                "schedule_type": "recurring",
                                "cron_expr": "0 8 * * *",
                            },
                        )
                    ],
                ),
            ),
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "update_reminder",
                        {"reminder_id": "#r1", "title": "Minum vitamin D", "cron_expr": "30 8 * * *"},
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "update_reminder",
                            {"reminder_id": "#r1", "title": "Minum vitamin D", "cron_expr": "30 8 * * *"},
                        )
                    ],
                ),
            ),
        ]
    )
    bot = FakeBot()
    mod = build_module()
    p = UpdateProcessor(bot, pg_session_factory, llm, SETTINGS, modules=[mod], clock=lambda: NOW)

    # run_action ditolak di M2
    await p.handle_update(_msg_update("tiap pagi restart service", update_id=1))
    assert "M5" in bot.sent[-1][1]

    # Buat reminder valid
    await p.handle_update(_msg_update("tiap pagi jam 8 minum vitamin", update_id=2))
    _, text, markup = bot.sent[-1]
    assert "Tiap hari, jam 08:00 WIB" in text
    btns = dict(_buttons(markup))

    # /reminders tanpa LLM
    await p.handle_update(_msg_update("/reminders", update_id=3))
    assert "#r1 Minum vitamin" in bot.sent[-1][1]

    # Update via tool
    await p.handle_update(_msg_update("ganti jadi minum vitamin D jam 8:30", update_id=4))
    assert "Minum vitamin D" in bot.sent[-1][1] and "08:30 WIB" in bot.sent[-1][1]

    # Tombol Pause -> status paused, lalu klik lagi -> active
    await p.handle_update(_cb_update(btns["⏸ Pause"], update_id=5))
    async with pg_session_factory() as s:
        r = await s.get(Reminder, 1)
    assert r.status == "paused"
    assert "PAUSED" in bot.edited[-1][1]

    resume_cb = dict(_buttons(bot.edited[-1][2]))["▶️ Resume"]
    await p.handle_update(_cb_update(resume_cb, update_id=6))
    async with pg_session_factory() as s:
        r = await s.get(Reminder, 1)
    assert r.status == "active"

    # Tombol Hapus -> soft delete + audit_log
    await p.handle_update(_cb_update(btns["🗑 Hapus"], update_id=7))
    async with pg_session_factory() as s:
        r = await s.get(Reminder, 1)
        auds = (await s.scalars(select(AuditLog).where(AuditLog.entity == "reminder"))).all()
    assert r.deleted_at is not None
    assert [a.action for a in auds] == ["create", "update", "update", "update", "delete"]

    # Purge trash > 30 hari menghapus permanen
    async with pg_session_factory() as s:
        await purge_deleted_reminders(JobContext(s, bot, 42, NOW + timedelta(days=31), SETTINGS))
        await s.commit()
        rem = await s.get(Reminder, 1)
    assert rem is None
