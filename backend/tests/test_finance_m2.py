"""Test Bagian D (M2): recap malam, cicilan H-3/Hari-H, rekonsiliasi mingguan, merchant_rules, holdings + valuasi."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import httpx
from sqlalchemy import func, select
from telegram import Update

from app.config import Settings
from app.core.audit.models import AuditLog
from app.core.contracts import JobContext
from app.core.llm.client import LLMClient, LLMMessage, LLMResponse, ToolCall
from app.core.telegram.handler import UpdateProcessor
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ
from app.modules.finance.jobs import (
    daily_recap_job,
    daily_valuation_job,
    fetch_btc_idr_price,
    installment_reminders_job,
    weekly_reconcile_job,
)
from app.modules.finance.models import (
    Account,
    Category,
    Holding,
    InstallmentPlan,
    InstallmentSchedule,
    MerchantRule,
    Transaction,
)
from app.modules.finance.module import build_module
from app.modules.finance.seed import SeedFile, apply_seed
from tests.conftest import TEST_SEED_DATA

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
        return SimpleNamespace(message_id=6000 + len(self.sent))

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


def _cb_update(
    data: str, *, msg_id: int = 6001, msg_text: str = "", reply_markup=None, uid: int = 42, update_id: int = 100
):
    msg: dict = {
        "message_id": msg_id,
        "date": 0,
        "chat": {"id": uid, "type": "private"},
        "text": msg_text,
    }
    if reply_markup is not None:
        msg["reply_markup"] = reply_markup.to_dict()
    return Update.de_json(
        {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb-{update_id}",
                "from": {"id": uid, "is_bot": False, "first_name": "A"},
                "chat_instance": "ci",
                "data": data,
                "message": msg,
            },
        },
        None,
    )


def _buttons(markup) -> list[tuple[str, str]]:
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


# --------------------------------------------------------------------------- 1. Recap malam 22:00


async def test_daily_recap_job_2200(seeded_pg):
    async with seeded_pg() as s:
        await svc.create_transactions(
            s,
            [
                svc.TxnInput("expense", 25_000, "Mandiri", None, "Food", "Nasgor", None, NOW),
                svc.TxnInput("expense", 18_000, "GoPay", None, "Jajan", "Kopi", None, NOW),
            ],
            now=NOW,
        )
        await s.commit()

    bot = FakeBot()
    recap_time = datetime(2026, 12, 7, 22, 0, tzinfo=TZ)
    async with seeded_pg() as s:
        await daily_recap_job(JobContext(s, bot, 42, recap_time, SETTINGS))

    assert len(bot.sent) == 1
    _, text, _ = bot.sent[0]
    assert "Recap hari ini (7 Des 2026)" in text
    assert "Rp43.000 (2 transaksi)" in text
    assert "Food  Rp25.000" in text and "Jajan  Rp18.000" in text
    assert "belum dicatat" in text


# --------------------------------------------------------------------------- 2. Cicilan H-3 & Hari-H


async def test_installment_reminders_h3_and_due_day(pg_session_factory):
    seed_data = {
        **TEST_SEED_DATA,
        "installments": [
            {
                **TEST_SEED_DATA["installments"][1],  # Indodana 15jt due 2027-01-04
                "pay_from": "Seabank",
            },
            TEST_SEED_DATA["installments"][0],  # SPinjam 6,1jt due 2027-01-05 (no pay_from -> Mandiri)
        ],
    }
    async with pg_session_factory() as s:
        await apply_seed(s, SeedFile.model_validate(seed_data))
        await s.commit()

    bot = FakeBot()

    # 1 Jan 2027 09:00 -> H-3 untuk Indodana 15jt (jatuh tempo 4 Jan 2027)
    async with pg_session_factory() as s:
        await installment_reminders_job(
            JobContext(s, bot, 42, datetime(2027, 1, 1, 9, 0, tzinfo=TZ), SETTINGS)
        )
    assert len(bot.sent) == 1
    _, h3_text, _ = bot.sent[-1]
    assert "[H-3]" in h3_text and "Indodana 15jt" in h3_text
    assert "Rp1.882.000" in h3_text and "Saldo Seabank: Rp4.000.000 (cukup)" in h3_text
    assert "SPinjam 6,1jt" not in h3_text

    # 2 Jan 2027 09:00 -> H-3 untuk SPinjam 6,1jt (jatuh tempo 5 Jan 2027, fallback default Mandiri)
    async with pg_session_factory() as s:
        await installment_reminders_job(
            JobContext(s, bot, 42, datetime(2027, 1, 2, 9, 0, tzinfo=TZ), SETTINGS)
        )
    assert len(bot.sent) == 2
    assert "Saldo Mandiri: Rp5.000.000 (cukup)" in bot.sent[-1][1]

    # 4 Jan 2027 09:00 -> Hari-H Indodana 15jt jika belum lunas
    async with pg_session_factory() as s:
        await installment_reminders_job(
            JobContext(s, bot, 42, datetime(2027, 1, 4, 9, 0, tzinfo=TZ), SETTINGS)
        )
    assert len(bot.sent) == 3
    assert "[HARI INI]" in bot.sent[-1][1] and "Indodana 15jt" in bot.sent[-1][1]

    # Setelah dibayar -> tidak ada pengingat lagi pada 4 Jan
    async with pg_session_factory() as s:
        await svc.create_transactions(
            s,
            [svc.TxnInput("transfer", 1_882_000, "Seabank", "Indodana", None, "Bayar", None, datetime(2027, 1, 4, 10, 0, tzinfo=TZ))],
            now=datetime(2027, 1, 4, 10, 0, tzinfo=TZ),
        )
        await s.commit()
    async with pg_session_factory() as s:
        await installment_reminders_job(
            JobContext(s, bot, 42, datetime(2027, 1, 4, 11, 0, tzinfo=TZ), SETTINGS)
        )
    assert len(bot.sent) == 3


# --------------------------------------------------------------------------- 3. Rekonsiliasi mingguan


async def test_weekly_reconcile_and_buttons(seeded_pg):
    bot = FakeBot()
    async with seeded_pg() as s:
        await weekly_reconcile_job(
            JobContext(s, bot, 42, datetime(2026, 12, 13, 20, 0, tzinfo=TZ), SETTINGS)
        )
    assert len(bot.sent) == 1
    _, text, markup = bot.sent[0]
    assert "Rekonsiliasi mingguan" in text
    assert "Credit Card" not in text
    btns = _buttons(markup)
    mandiri_ok = [cb for lbl, cb in btns if lbl == "✅ Mandiri Cocok"][0]
    gopay_upd = [cb for lbl, cb in btns if lbl == "✏️ Update GoPay"][0]

    p = UpdateProcessor(bot, seeded_pg, ScriptedLLM([]), SETTINGS, modules=[build_module()], clock=lambda: NOW)

    # Klik Cocok -> menandai Mandiri & menyisakan tombol akun lain
    await p.handle_update(_cb_update(mandiri_ok, msg_text=text, reply_markup=markup, update_id=1))
    assert "✔ Mandiri cocok" in bot.edited[-1][1]
    remaining_btns = _buttons(bot.edited[-1][2])
    assert all(cb != mandiri_ok for _, cb in remaining_btns)
    assert any(cb == gopay_upd for _, cb in remaining_btns)

    # Klik Update GoPay -> ForceReply
    await p.handle_update(_cb_update(gopay_upd, msg_text=text, reply_markup=markup, update_id=2))
    assert "Saldo GoPay sekarang berapa?" in bot.sent[-1][1]


# --------------------------------------------------------------------------- 4. merchant_rules


async def test_merchant_rules_learns_from_correction_and_overrides(seeded_pg):
    llm = ScriptedLLM(
        [
            # 1. LLM salah menebak "Kopi Kenangan" sebagai Food
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "log_transactions",
                        {
                            "items": [
                                {
                                    "type": "expense",
                                    "amount": 25_000,
                                    "category": "Food",
                                    "description": "Kopi Kenangan",
                                    "merchant": "Kopi Kenangan",
                                }
                            ]
                        },
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "log_transactions",
                            {
                                "items": [
                                    {
                                        "type": "expense",
                                        "amount": 25_000,
                                        "category": "Food",
                                        "description": "Kopi Kenangan",
                                        "merchant": "Kopi Kenangan",
                                    }
                                ]
                            },
                        )
                    ],
                ),
            ),
            # 2. Transaksi berikutnya dengan merchant sama -> LLM tetap menebak Food, tapi rule override ke Jajan
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "log_transactions",
                        {
                            "items": [
                                {
                                    "type": "expense",
                                    "amount": 28_000,
                                    "category": "Food",
                                    "description": "Kopi Kenangan",
                                    "merchant": "Kopi Kenangan",
                                }
                            ]
                        },
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "log_transactions",
                            {
                                "items": [
                                    {
                                        "type": "expense",
                                        "amount": 28_000,
                                        "category": "Food",
                                        "description": "Kopi Kenangan",
                                        "merchant": "Kopi Kenangan",
                                    }
                                ]
                            },
                        )
                    ],
                ),
            ),
        ]
    )
    bot = FakeBot()
    p = UpdateProcessor(bot, seeded_pg, llm, SETTINGS, modules=[build_module()], clock=lambda: NOW)

    # Transaksi pertama tercatat Food
    await p.handle_update(_msg_update("kopi kenangan 25k", update_id=1))
    assert "Food · Mandiri" in bot.sent[-1][1]

    # Koreksi kategori lewat tombol Kategori -> Jajan
    cat_cb = [cb for _, cb in _buttons(bot.sent[-1][2]) if cb.startswith("fin:c:")][0]
    await p.handle_update(_cb_update(cat_cb, msg_text=bot.sent[-1][1], update_id=2))
    jajan_cb = [cb for lbl, cb in _buttons(bot.edited[-1][2]) if lbl == "Jajan"][0]
    await p.handle_update(_cb_update(jajan_cb, update_id=3))
    assert "Jajan · Mandiri" in bot.edited[-1][1]

    # Rule tersimpan di DB
    async with seeded_pg() as s:
        rule = await s.scalar(select(MerchantRule))
        jajan_cat = await s.scalar(select(Category).where(Category.name == "Jajan"))
    assert rule is not None and rule.pattern == "kopi kenangan" and rule.category_id == jajan_cat.id

    # Transaksi kedua otomatis jadi Jajan walau LLM mengirim category="Food"
    await p.handle_update(_msg_update("kopi kenangan 28k", update_id=4))
    assert "Jajan · Mandiri" in bot.sent[-1][1]


# --------------------------------------------------------------------------- 5. Holdings, valuasi 07:00, set_holding


async def test_holdings_seed_valuation_and_set_holding(pg_session_factory):
    seed_data = {
        **TEST_SEED_DATA,
        "holdings": [
            {"account": "Tokocrypto", "asset": "BTC", "quantity": "0.00400912"},
            {"account": "Tokocrypto", "asset": "IDR", "quantity": "100000"},
        ],
    }
    seed = SeedFile.model_validate(seed_data)
    async with pg_session_factory() as s:
        rep1 = await apply_seed(s, seed)
        await s.commit()
    async with pg_session_factory() as s:
        rep2 = await apply_seed(s, seed)
        await s.commit()
        n_hold = await s.scalar(select(func.count()).select_from(Holding))
    assert rep1.holdings_upserted == 2 and rep2.holdings_upserted == 2 and n_hold == 2

    bot = FakeBot()

    # Job 07:00 dengan harga BTC = Rp1.000.000.000 -> nilai Tokocrypto = 4.009.120 + 100.000 = 4.109.120
    async def mock_price():
        return 1_000_000_000, "Indodax"

    val_time = datetime(2026, 12, 8, 7, 0, tzinfo=TZ)
    async with pg_session_factory() as s:
        await daily_valuation_job(JobContext(s, bot, 42, val_time, SETTINGS), price_fetcher=mock_price)

    p = UpdateProcessor(bot, pg_session_factory, ScriptedLLM([]), SETTINGS, modules=[build_module()], clock=lambda: val_time)
    await p.handle_update(_msg_update("/balance", update_id=1))
    assert "Tokocrypto  Rp4.109.120" in bot.sent[-1][1]

    # Valuation TIDAK masuk /month maupun /today
    await p.handle_update(_msg_update("/month", update_id=2))
    assert "Pengeluaran: Rp0 (0 transaksi)" in bot.sent[-1][1]
    assert "4.109.120" not in bot.sent[-1][1] and "3.109.120" not in bot.sent[-1][1]
    await p.handle_update(_msg_update("/today", update_id=3))
    assert "Belum ada transaksi hari ini" in bot.sent[-1][1]

    # Kalau API harga gagal -> lewati, nilai tetap, kabari pemilik
    async def fail_price():
        raise RuntimeError("timeout")

    async with pg_session_factory() as s:
        await daily_valuation_job(
            JobContext(s, bot, 42, datetime(2026, 12, 9, 7, 0, tzinfo=TZ), SETTINGS),
            price_fetcher=fail_price,
        )
    assert "Valuasi harian dilewati" in bot.sent[-1][1]

    # Tool set_holding ("btc di toko sekarang 0.0045")
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "set_holding",
                        {"account": "Tokocrypto", "asset": "BTC", "quantity": "0.0045"},
                    )
                ],
                message=LLMMessage(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            "set_holding",
                            {"account": "Tokocrypto", "asset": "BTC", "quantity": "0.0045"},
                        )
                    ],
                ),
            )
        ]
    )
    p.llm = llm
    await p.handle_update(_msg_update("btc di toko sekarang 0.0045", update_id=4))
    assert "Tokocrypto · BTC = 0.0045" in bot.sent[-1][1]
    async with pg_session_factory() as s:
        toko = await s.scalar(select(Account).where(Account.name == "Tokocrypto"))
        btc = await s.scalar(
            select(Holding).where(Holding.account_id == toko.id, Holding.asset == "BTC")
        )
        aud = await s.scalar(
            select(AuditLog).where(AuditLog.entity == "holding").order_by(AuditLog.id.desc()).limit(1)
        )
    assert btc.quantity == Decimal("0.00450000")
    assert aud is not None and aud.action == "update"


async def test_fetch_btc_idr_price_fallback_to_coingecko():
    def handler(request: httpx.Request) -> httpx.Response:
        if "indodax" in str(request.url):
            return httpx.Response(503, text="down")
        return httpx.Response(200, json={"bitcoin": {"idr": 950_000_000.4}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        price, src = await fetch_btc_idr_price(client)
    assert price == 950_000_000 and src == "CoinGecko"
