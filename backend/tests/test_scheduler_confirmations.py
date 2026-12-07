"""Test Bagian B (M2): scheduler, watchdog, pending_actions, hapus massal pakai filter, purge trash."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select
from telegram import Update

from app.config import Settings
from app.core.audit.models import AuditLog
from app.core.confirmations.models import PendingAction
from app.core.contracts import (
    JobSpec,
    Module,
    PendingRequest,
    Tool,
    ToolResult,
)
from app.core.llm.client import LLMClient, LLMMessage, LLMResponse, ToolCall
from app.core.llm.loop import run_llm_loop
from app.core.scheduler.engine import Scheduler, purge_trash_job
from app.core.scheduler.models import ScheduledJob
from app.core.telegram.handler import UpdateProcessor
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ
from app.modules.finance.models import Transaction
from app.modules.finance.module import build_module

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
        return SimpleNamespace(message_id=4000 + len(self.sent))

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


def _cb_update(data: str, *, msg_id: int = 4001, msg_text: str = "", uid: int = 42, update_id: int = 100):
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


def _button_datas(markup) -> list[tuple[str, str]]:
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [(btn.text, btn.callback_data) for row in markup.inline_keyboard for btn in row]


# --------------------------------------------------------------------------- 1. Scheduler tick + cron WIB


async def test_scheduler_tick_executes_due_job_and_advances_wib(pg_session_factory):
    bot = FakeBot()
    ran: list[datetime] = []

    async def dummy_handler(ctx):
        ran.append(ctx.now)

    mod = Module(
        name="dummy",
        prompt="",
        tools=[],
        commands={},
        jobs=[JobSpec("dummy.morning", "0 9 * * *", dummy_handler)],
        api=APIRouter(),
    )
    sched = Scheduler(pg_session_factory, bot, SETTINGS, [mod], clock=lambda: NOW)
    await sched.sync_jobs(NOW)

    # Set job jatuh tempo pada 7 Des 16:00 WIB (sebelum core.purge_trash 04:00 esok hari)
    due_at = datetime(2026, 12, 7, 16, 0, tzinfo=TZ)
    async with pg_session_factory() as s:
        job = await s.get(ScheduledJob, "dummy.morning")
        job.next_run_at = due_at
        await s.commit()

    count = await sched.tick(due_at)
    assert count == 1
    assert len(ran) == 1

    async with pg_session_factory() as s:
        job = await s.get(ScheduledJob, "dummy.morning")
    assert job.last_status == "ok"
    assert job.last_error is None
    assert job.next_run_at.astimezone(TZ) == datetime(2026, 12, 8, 9, 0, tzinfo=TZ)


# --------------------------------------------------------------------------- 2. Watchdog > 5 menit


async def test_scheduler_watchdog_alerts_after_5_minutes(pg_session_factory):
    bot = FakeBot()
    sched = Scheduler(pg_session_factory, bot, SETTINGS, [], clock=lambda: NOW)
    await sched.sync_jobs(NOW)
    await sched.tick(NOW)

    # 4 menit: belum stale
    assert await sched.check_watchdog(NOW + timedelta(minutes=4)) is False
    assert bot.sent == []

    # 6 menit (> 5 menit): alert terkirim ke pemilik
    assert await sched.check_watchdog(NOW + timedelta(minutes=6)) is True
    assert len(bot.sent) == 1
    assert bot.sent[0][0] == 42 and "Scheduler" in bot.sent[0][1]

    # 7 menit: tidak spam berulang
    assert await sched.check_watchdog(NOW + timedelta(minutes=7)) is False
    assert len(bot.sent) == 1


# --------------------------------------------------------------------------- 3. Bulk delete filter


async def test_bulk_delete_preview_confirm_cancel_and_expiry(seeded_pg):
    async with seeded_pg() as s:
        await svc.create_transactions(
            s,
            [
                svc.TxnInput("expense", 20_000, "Mandiri", None, "Jajan", "Kopi", None, NOW),
                svc.TxnInput("expense", 15_000, "GoPay", None, "Jajan", "Boba", None, NOW),
                svc.TxnInput("expense", 30_000, "Mandiri", None, "Food", "Nasi Padang", None, NOW),
            ],
            now=NOW,
        )
        await s.commit()

    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "delete_transactions",
                        {"filter": {"period": "this_week", "category": "Jajan"}},
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "delete_transactions",
                            {"filter": {"period": "this_week", "category": "Jajan"}},
                        )
                    ],
                ),
            )
        ]
    )
    bot = FakeBot()
    clock_now = NOW
    p = UpdateProcessor(
        bot, seeded_pg, llm, SETTINGS, modules=[build_module()], clock=lambda: clock_now
    )

    await p.handle_update(_msg_update("hapus semua jajan minggu ini", update_id=1))
    _, preview_text, markup = bot.sent[-1]
    assert "Hapus 2 transaksi?" in preview_text
    assert "Rp35.000" in preview_text
    assert "Mandiri +Rp20.000" in preview_text
    assert "GoPay +Rp15.000" in preview_text

    btns = _button_datas(markup)
    assert btns[0][0] == "Hapus 2" and btns[0][1].startswith("cfm:ok:")
    assert btns[1][0] == "Batal" and btns[1][1].startswith("cfm:no:")

    # Sebelum tombol ditekan: belum ada yang terhapus
    async with seeded_pg() as s:
        active = (await s.scalars(select(Transaction).where(Transaction.deleted_at.is_(None)))).all()
    assert len(active) == 3

    # Tekan tombol konfirmasi -> hanya 2 Jajan yang terhapus, Food utuh
    await p.handle_update(_cb_update(btns[0][1], msg_text=preview_text, update_id=2))
    async with seeded_pg() as s:
        active = (await s.scalars(select(Transaction).where(Transaction.deleted_at.is_(None)))).all()
        dels = (await s.scalars(select(AuditLog).where(AuditLog.action == "delete"))).all()
    assert len(active) == 1 and active[0].description == "Nasi Padang"
    assert len(dels) == 2
    assert "Dihapus 2 transaksi" in bot.edited[-1][1]
    assert any(cb.startswith("fin:u:") for _, cb in _button_datas(bot.edited[-1][2]))

    # Uji Batal & Kadaluarsa pada transaksi Food yang tersisa
    llm2 = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[ToolCall("delete_transactions", {"filter": {"period": "this_week"}})],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[ToolCall("delete_transactions", {"filter": {"period": "this_week"}})],
                ),
            ),
            LLMResponse(
                text="",
                tool_calls=[ToolCall("delete_transactions", {"filter": {"period": "this_week"}})],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[ToolCall("delete_transactions", {"filter": {"period": "this_week"}})],
                ),
            ),
        ]
    )
    p.llm = llm2

    # Batal
    await p.handle_update(_msg_update("hapus semua minggu ini", update_id=3))
    cancel_cb = _button_datas(bot.sent[-1][2])[1][1]
    await p.handle_update(_cb_update(cancel_cb, update_id=4))
    assert "Dibatalkan" in bot.edited[-1][1]

    # Kadaluarsa (> 10 menit)
    await p.handle_update(_msg_update("hapus semua minggu ini lagi", update_id=5))
    ok_cb = _button_datas(bot.sent[-1][2])[0][1]
    pid = uuid.UUID(hex=ok_cb.split(":")[2])
    clock_now = NOW + timedelta(minutes=11)
    await p.handle_update(_cb_update(ok_cb, update_id=6))
    async with seeded_pg() as s:
        pa = await s.get(PendingAction, pid)
        food = await s.scalar(select(Transaction).where(Transaction.deleted_at.is_(None)))
    assert pa.status == "expired"
    assert food is not None and food.description == "Nasi Padang"


# --------------------------------------------------------------------------- 4. Destructive tool enforcement


async def test_destructive_tool_requires_pending_confirmation(pg_session_factory):
    class EmptyArgs(BaseModel):
        pass

    async def bad_handler(args, ctx):
        return ToolResult(ok=True, message="langsung eksekusi")

    async def good_handler(args, ctx):
        return ToolResult(
            ok=True,
            pending=PendingRequest(
                module="ops",
                action="ops.test",
                payload={"x": 1},
                preview="Jalankan aksi?",
                confirm_label="Ya",
            ),
        )

    mod = Module(
        name="ops",
        prompt="",
        tools=[
            Tool("bad_tool", "bad", EmptyArgs, bad_handler, destructive=True),
            Tool("good_tool", "good", EmptyArgs, good_handler, destructive=True),
        ],
        commands={},
        jobs=[],
        api=APIRouter(),
    )
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[ToolCall("bad_tool", {})],
                message=LLMMessage(role="assistant", tool_calls=[ToolCall("bad_tool", {})]),
            ),
            LLMResponse(
                text="",
                tool_calls=[ToolCall("good_tool", {})],
                message=LLMMessage(role="assistant", tool_calls=[ToolCall("good_tool", {})]),
            ),
        ]
    )
    from app.core.contracts import ToolContext

    async with pg_session_factory() as s:
        res = await run_llm_loop(
            llm, "sys", [LLMMessage(role="user", text="go")], [mod],
            ctx=ToolContext(s, NOW, 42),
        )  # fmt: skip
    assert res.trace[0]["result"]["ok"] is False
    assert "confirmation" in res.trace[0]["result"]["error"]
    assert len(res.cards) == 1
    assert res.cards[0].buttons[0][0][1].startswith("cfm:ok:")


# --------------------------------------------------------------------------- 5. Purge trash > 30 hari


async def test_purge_trash_removes_only_older_than_30_days(seeded_pg):
    async with seeded_pg() as s:
        batch = await svc.create_transactions(
            s,
            [
                svc.TxnInput("expense", 10_000, "Mandiri", None, "Food", "Lama 35h", None, NOW),
                svc.TxnInput("expense", 20_000, "Mandiri", None, "Food", "Baru 10h", None, NOW),
                svc.TxnInput("expense", 30_000, "Mandiri", None, "Food", "Aktif", None, NOW),
            ],
            now=NOW,
        )
        t_old, t_recent, _ = batch.txns
        t_old.deleted_at = NOW - timedelta(days=35)
        t_recent.deleted_at = NOW - timedelta(days=10)
        await s.commit()

    from app.core.contracts import JobContext

    async with seeded_pg() as s:
        await purge_trash_job(JobContext(s, FakeBot(), 42, NOW, SETTINGS))
        await s.commit()
        rows = (await s.scalars(select(Transaction).order_by(Transaction.id))).all()
    assert [r.description for r in rows] == ["Baru 10h", "Aktif"]
