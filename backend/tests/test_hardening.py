"""Test Bagian A (M2): hardening webhook, idempotency, recovery, batas konteks 6 jam, telemetri."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
from sqlalchemy import func, select
from telegram import Update

from app.config import Settings
from app.core.llm.client import LLMClient, LLMMessage, LLMResponse, LLMUsage, ToolCall
from app.core.memory.messages import add_message
from app.core.memory.models import Message, TelegramUpdate
from app.core.telegram.handler import UpdateProcessor
from app.main import create_app
from app.modules.finance.fmt import TZ
from app.modules.finance.models import Transaction
from app.modules.finance.module import build_module

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=TZ)
SECRET = "test-secret"
SETTINGS = Settings(
    telegram_token="1:x",
    telegram_webhook_secret=SECRET,
    allowed_telegram_id=42,
    gemini_api_key="k",
    database_url="sqlite+aiosqlite:///:memory:",
)


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []
        self.edited: list[tuple[int, str, object]] = []
        self.answered: list[tuple[str, str | None]] = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((text, reply_markup))
        return SimpleNamespace(message_id=3000 + len(self.sent))

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edited.append((message_id, text, reply_markup))

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answered.append((callback_query_id, text))

    async def send_chat_action(self, chat_id, action):
        pass


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self._queue = list(responses)
        self.calls: list[tuple[str, list[LLMMessage], list]] = []

    async def generate(self, system, messages, tools):
        self.calls.append((system, list(messages), tools))
        return self._queue.pop(0)


def _msg_payload(text: str, *, update_id: int = 1, uid: int = 42, reply_to_text: str | None = None, reply_to_id: int = 999):
    msg: dict = {
        "message_id": update_id,
        "date": 0,
        "chat": {"id": uid, "type": "private"},
        "from": {"id": uid, "is_bot": False, "first_name": "A"},
        "text": text,
    }
    if reply_to_text is not None:
        msg["reply_to_message"] = {
            "message_id": reply_to_id,
            "date": 0,
            "chat": {"id": uid, "type": "private"},
            "from": {"id": 1, "is_bot": True, "first_name": "Xander"},
            "text": reply_to_text,
        }
    return {"update_id": update_id, "message": msg}


def _cb_payload(data: str, *, update_id: int = 100, msg_id: int = 3001, msg_text: str = "", uid: int = 42):
    return {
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
    }


def _make_processor(sf, llm=None, now=NOW):
    bot = FakeBot()
    p = UpdateProcessor(
        bot, sf, llm or ScriptedLLM([]), SETTINGS, modules=[build_module()], clock=lambda: now
    )
    return bot, p


# --------------------------------------------------------------------------- 1. Idempotency webhook


async def test_webhook_idempotency_message_and_callback(seeded_pg):
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "log_transactions",
                        {"items": [{"type": "expense", "amount": 20_000, "category": "Food", "description": "Nasgor"}]},
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "log_transactions",
                            {"items": [{"type": "expense", "amount": 20_000, "category": "Food", "description": "Nasgor"}]},
                        )
                    ],
                ),
            )
        ]
    )
    bot, processor = _make_processor(seeded_pg, llm)
    app = create_app(SETTINGS)
    app.state.bot = bot
    app.state.processor = processor

    payload = _msg_payload("nasgor 20k", update_id=5001)
    headers = {"X-Telegram-Bot-Api-Secret-Token": SECRET}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r1 = await client.post("/tg/webhook", json=payload, headers=headers)
        r2 = await client.post("/tg/webhook", json=payload, headers=headers)

    assert r1.status_code == 200 and r2.status_code == 200
    await processor.drain()

    # Hanya 1 transaksi dan 1 baris telegram_updates berstatus done
    async with seeded_pg() as s:
        n_txn = await s.scalar(select(func.count()).select_from(Transaction))
        row = await s.get(TelegramUpdate, 5001)
    assert n_txn == 1
    assert row is not None and row.status == "done" and row.processed_at is not None
    assert len(bot.sent) == 1

    # Duplikat callback_query juga diabaikan pada pengiriman kedua
    markup = bot.sent[0][1]
    undo_cb = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data.startswith("fin:u:")][0]
    cb = _cb_payload(undo_cb, update_id=5002, msg_text=bot.sent[0][0])

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        c1 = await client.post("/tg/webhook", json=cb, headers=headers)
        c2 = await client.post("/tg/webhook", json=cb, headers=headers)

    assert c1.status_code == 200 and c2.status_code == 200
    await processor.drain()

    # Edit pesan & jawaban callback hanya terjadi 1x
    assert len(bot.edited) == 1
    assert len(bot.answered) == 1


# --------------------------------------------------------------------------- 2. Lock per chat


async def test_per_chat_lock_serializes_same_chat(seeded_pg):
    active = 0
    max_active = 0

    class SlowLLM(LLMClient):
        async def generate(self, system, messages, tools):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.05)
            active -= 1
            return LLMResponse(text="ok", tool_calls=[], message=LLMMessage(role="assistant", text="ok"))

    _, processor = _make_processor(seeded_pg, SlowLLM())
    u1 = Update.de_json(_msg_payload("satu", update_id=6001), None)
    u2 = Update.de_json(_msg_payload("dua", update_id=6002), None)

    assert await processor.enqueue(u1) is True
    assert await processor.enqueue(u2) is True
    await processor.drain()

    assert max_active == 1


# --------------------------------------------------------------------------- 3. Recovery saat startup


async def test_startup_recovery_processes_recent_and_expires_old(seeded_pg):
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "log_transactions",
                        {"items": [{"type": "expense", "amount": 15_000, "category": "Food", "description": "Soto"}]},
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "log_transactions",
                            {"items": [{"type": "expense", "amount": 15_000, "category": "Food", "description": "Soto"}]},
                        )
                    ],
                ),
            )
        ]
    )
    bot, processor = _make_processor(seeded_pg, llm, now=NOW)

    async with seeded_pg() as s:
        # Pending 2 menit lalu -> harus diproses ulang
        s.add(
            TelegramUpdate(
                update_id=7001,
                status="pending",
                payload=_msg_payload("soto 15k", update_id=7001),
                received_at=NOW - timedelta(minutes=2),
            )
        )
        # Pending 20 menit lalu -> kadaluarsa (>= 10 menit), tidak diproses
        s.add(
            TelegramUpdate(
                update_id=7002,
                status="pending",
                payload=_msg_payload("bakso 20k", update_id=7002),
                received_at=NOW - timedelta(minutes=20),
            )
        )
        await s.commit()

    count = await processor.recover_pending()
    assert count == 1
    await processor.drain()

    async with seeded_pg() as s:
        r_ok = await s.get(TelegramUpdate, 7001)
        r_exp = await s.get(TelegramUpdate, 7002)
        txns = (await s.scalars(select(Transaction))).all()
    assert r_ok.status == "done"
    assert r_exp.status == "failed" and "expired" in (r_exp.error or "")
    assert len(txns) == 1 and txns[0].description == "Soto"
    assert len(bot.sent) == 1 and "Soto · Rp15.000" in bot.sent[0][0]


# --------------------------------------------------------------------------- 4. Batas konteks 6 jam + reply lama


async def test_6h_context_cutoff_and_old_reply_still_works(seeded_pg):
    yesterday = NOW - timedelta(hours=24)
    old_card_text = "✅ Nasi goreng · Rp20.000\nFood · Mandiri · Kemarin 15:00                  #412"

    async with seeded_pg() as s:
        await add_message(s, role="user", content="nasgor 20k", telegram_msg_id=8001, created_at=yesterday)
        await add_message(
            s,
            role="assistant",
            content=old_card_text,
            telegram_msg_id=8002,
            tool_payload=[
                {
                    "tool": "log_transactions",
                    "args": {},
                    "result": {
                        "ok": True,
                        "data": {
                            "transactions": [
                                {
                                    "id": 412,
                                    "type": "expense",
                                    "amount": 20_000,
                                    "account": "Mandiri",
                                    "category": "Food",
                                    "description": "Nasi goreng",
                                }
                            ]
                        },
                    },
                }
            ],
            created_at=yesterday,
        )

    llm = ScriptedLLM(
        [
            LLMResponse(
                text="Maksudnya transaksi yang mana?",
                tool_calls=[],
                message=LLMMessage(role="assistant", text="Maksudnya transaksi yang mana?"),
            ),
            LLMResponse(
                text="Siap",
                tool_calls=[],
                message=LLMMessage(role="assistant", text="Siap"),
            ),
        ]
    )
    _, processor = _make_processor(seeded_pg, llm, now=NOW)

    # Pesan hari ini tanpa reply: pesan kemarin TIDAK boleh ikut di history LLM
    await processor.handle_update(Update.de_json(_msg_payload("eh salah 25k", update_id=8003), None))
    first_history = llm.calls[0][1]
    assert [m.text for m in first_history] == ["eh salah 25k"]

    # Reply ke card kemarin (telegram_msg_id=8002): isi card & ringkasan tool harus ikut terbawa
    await processor.handle_update(
        Update.de_json(
            _msg_payload("ganti jadi 25k", update_id=8004, reply_to_text=old_card_text, reply_to_id=8002),
            None,
        )
    )
    second_history = llm.calls[1][1]
    last_user_text = second_history[-1].text
    assert "#412" in last_user_text and "Nasi goreng" in last_user_text


# --------------------------------------------------------------------------- 5. tool_payload ringkas di prompt, lengkap di DB


async def test_compact_tool_payload_in_history_full_in_db(seeded_pg):
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "log_transactions",
                        {"items": [{"type": "expense", "amount": 20_000, "category": "Food", "description": "Nasi goreng"}]},
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "log_transactions",
                            {"items": [{"type": "expense", "amount": 20_000, "category": "Food", "description": "Nasi goreng"}]},
                        )
                    ],
                ),
            ),
            LLMResponse(text="Oke", tool_calls=[], message=LLMMessage(role="assistant", text="Oke")),
        ]
    )
    _, processor = _make_processor(seeded_pg, llm, now=NOW)
    await processor.handle_update(Update.de_json(_msg_payload("nasgor 20k", update_id=9001), None))
    await processor.handle_update(Update.de_json(_msg_payload("itu pake akun apa tadi?", update_id=9002), None))

    # Di DB, tool_payload tersimpan lengkap sebagai JSON list
    async with seeded_pg() as s:
        assistant_row = await s.scalar(
            select(Message).where(Message.role == "assistant", Message.tool_payload.is_not(None))
        )
    assert assistant_row is not None
    assert isinstance(assistant_row.tool_payload, list)
    assert assistant_row.tool_payload[0]["tool"] == "log_transactions"
    assert "args" in assistant_row.tool_payload[0]

    # Di history LLM berikutnya, tool_payload diringkas menjadi 1 baris pendek (bukan JSON mentah)
    history = llm.calls[1][1]
    assistant_hist = [m.text for m in history if m.role == "assistant"][0]
    assert "[tools: logged #1 Nasi goreng 20.000 Food Mandiri]" in assistant_hist
    assert '"args"' not in assistant_hist


# --------------------------------------------------------------------------- 6. Telemetri token & latency


async def test_telemetry_saved_on_assistant_messages(seeded_pg):
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "summarize",
                        {"period": "this_cycle", "type": "expense"},
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[ToolCall("summarize", {"period": "this_cycle", "type": "expense"})],
                ),
                usage=LLMUsage(
                    model="gemini-3.8-flash",
                    input_tokens=100,
                    output_tokens=20,
                    thinking_tokens=5,
                    latency_ms=210,
                ),
            ),
            LLMResponse(
                text="Total siklus ini Rp0.",
                tool_calls=[],
                message=LLMMessage(role="assistant", text="Total siklus ini Rp0."),
                usage=LLMUsage(
                    model="gemini-3.8-flash",
                    input_tokens=150,
                    output_tokens=15,
                    thinking_tokens=0,
                    latency_ms=180,
                ),
            ),
        ]
    )
    _, processor = _make_processor(seeded_pg, llm, now=NOW)
    await processor.handle_update(Update.de_json(_msg_payload("pengeluaran bulan ini?", update_id=9501), None))

    async with seeded_pg() as s:
        reply = await s.scalar(
            select(Message).where(Message.role == "assistant").order_by(Message.id.desc()).limit(1)
        )
    assert reply is not None
    assert reply.model == "gemini-3.8-flash"
    assert reply.input_tokens == 250
    assert reply.output_tokens == 35
    assert reply.thinking_tokens == 5
    assert reply.latency_ms == 390
