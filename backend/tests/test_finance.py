"""Test end-to-end Finance di Postgres sungguhan (dengan migrasi Alembic 0001 + 0002)."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import func, select
from telegram import Update

from app.config import Settings
from app.core.audit.models import AuditLog
from app.core.llm.client import LLMClient, LLMMessage, LLMResponse, ToolCall
from app.core.telegram.handler import UpdateProcessor
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ
from app.modules.finance.models import (
    Account,
    Category,
    InstallmentPlan,
    InstallmentSchedule,
    Transaction,
)
from app.modules.finance.module import build_module
from app.modules.finance.seed import EXAMPLE_FILE, SeedFile, apply_seed, load_seed_file
from tests.conftest import TEST_SEED_DATA

NOW = datetime(2026, 12, 7, 12, 40, tzinfo=TZ)
SETTINGS = Settings(
    telegram_token="1:x",
    telegram_webhook_secret="s",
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
        return SimpleNamespace(message_id=2000 + len(self.sent))

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edited.append((message_id, text, reply_markup))

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answered.append((callback_query_id, text))

    async def send_chat_action(self, chat_id, action):
        pass


class ScriptedLLM(LLMClient):
    """Mengembalikan respons dari antrean (bisa berupa ToolCall atau teks)."""

    def __init__(self, responses: list[LLMResponse]):
        self._queue = list(responses)
        self.calls: list[tuple[str, list[LLMMessage], list]] = []

    async def generate(self, system, messages, tools):
        self.calls.append((system, list(messages), tools))
        return self._queue.pop(0)


def tool_resp(*calls: ToolCall) -> LLMResponse:
    return LLMResponse(
        text="",
        tool_calls=list(calls),
        message=LLMMessage(role="assistant", tool_calls=list(calls)),
    )


def text_resp(text: str) -> LLMResponse:
    return LLMResponse(text=text, tool_calls=[], message=LLMMessage(role="assistant", text=text))


def msg_update(text: str, *, uid: int = 42, update_id: int = 1, reply_to_text: str | None = None):
    msg: dict = {
        "message_id": update_id,
        "date": 0,
        "chat": {"id": uid, "type": "private"},
        "from": {"id": uid, "is_bot": False, "first_name": "A"},
        "text": text,
    }
    if reply_to_text is not None:
        msg["reply_to_message"] = {
            "message_id": 999,
            "date": 0,
            "chat": {"id": uid, "type": "private"},
            "from": {"id": 1, "is_bot": True, "first_name": "Xander"},
            "text": reply_to_text,
        }
    return Update.de_json({"update_id": update_id, "message": msg}, None)


def cb_update(data: str, *, msg_text: str = "", msg_id: int = 2001, uid: int = 42, update_id: int = 100):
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


def make_processor(sf, llm=None, now=NOW):
    bot = FakeBot()
    p = UpdateProcessor(
        bot, sf, llm or ScriptedLLM([]), SETTINGS, modules=[build_module()], clock=lambda: now
    )
    return bot, p


def button_datas(markup) -> list[str]:
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [btn.callback_data for row in markup.inline_keyboard for btn in row]


# --------------------------------------------------------------------------- Seed & idempotensi


async def test_seed_example_and_idempotency(pg_session_factory):
    # seed.example.yaml valid dan bisa diterapkan
    example = load_seed_file(EXAMPLE_FILE)
    async with pg_session_factory() as s:
        rep = await apply_seed(s, example)
        await s.commit()
    assert rep.accounts_created == 13
    assert rep.categories_created > 20

    # Jalankan ulang -> idempoten (tidak ada duplikasi)
    async with pg_session_factory() as s:
        rep2 = await apply_seed(s, example)
        await s.commit()
        n_acc = await s.scalar(select(func.count()).select_from(Account))
        n_cat = await s.scalar(select(func.count()).select_from(Category))
        n_plan = await s.scalar(select(func.count()).select_from(InstallmentPlan))
    assert rep2.accounts_created == 0
    assert rep2.categories_created == 0
    assert rep2.plans_created == 0
    assert n_acc == 13 and n_cat == rep.categories_created and n_plan == rep.plans_created

    # Saldo awal tidak ditimpa tanpa --reset-opening
    modified = SeedFile.model_validate(
        {
            **TEST_SEED_DATA,
            "accounts": [
                {**a, "opening_balance": 999_000} if a["name"] == "Mandiri" else a
                for a in TEST_SEED_DATA["accounts"]
            ],
        }
    )
    async with pg_session_factory() as s:
        rep3 = await apply_seed(s, modified, reset_opening=False)
        await s.commit()
        mandiri = await s.scalar(select(Account).where(Account.name == "Mandiri"))
    assert rep3.warnings and mandiri.opening_balance == 0

    # Dengan reset_opening=True -> diperbarui
    async with pg_session_factory() as s:
        await apply_seed(s, modified, reset_opening=True)
        await s.commit()
        mandiri = await s.scalar(select(Account).where(Account.name == "Mandiri"))
    assert mandiri.opening_balance == 999_000


# --------------------------------------------------------------------------- DoD 1: nasgor 20k


async def test_dod_nasgor_20k_and_short_circuit(seeded_pg):
    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {"items": [{"type": "expense", "amount": 20_000, "category": "Food", "description": "Nasi goreng"}]},
                )
            )
        ]
    )
    bot, p = make_processor(seeded_pg, llm)
    await p.handle_update(msg_update("nasgor 20k"))

    # Short-circuit: LLM hanya dipanggil 1× (tidak panggil putaran kedua)
    assert len(llm.calls) == 1
    assert "ACCOUNTS:" in llm.calls[0][0] and "Mandiri" in llm.calls[0][0]

    text, markup = bot.sent[-1]
    assert "Nasi goreng · Rp20.000" in text
    assert "Food · Mandiri" in text
    datas = button_datas(markup)
    assert any(d.startswith("fin:e:") for d in datas)
    assert any(d.startswith("fin:c:") for d in datas)
    assert any(d.startswith("fin:u:") for d in datas)


# --------------------------------------------------------------------------- DoD 2: multi-item


async def test_dod_multi_item_one_card(seeded_pg):
    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {
                        "items": [
                            {"type": "expense", "amount": 25_000, "category": "Food", "description": "Lunch"},
                            {"type": "expense", "amount": 5_000, "category": "Parking & Toll", "description": "Parkir"},
                            {"type": "expense", "amount": 18_000, "category": "Jajan", "description": "Kopi"},
                        ]
                    },
                )
            )
        ]
    )
    bot, p = make_processor(seeded_pg, llm)
    await p.handle_update(msg_update("lunch 25k, parkir 5k, kopi 18k"))

    assert len(bot.sent) == 1
    text, markup = bot.sent[0]
    assert "3 item · total Rp48.000 · Mandiri" in text
    assert "Lunch" in text and "Parkir" in text and "Kopi" in text
    assert "Car (EV) › Parking & Toll" in text
    datas = button_datas(markup)
    assert len(datas) == 1 and datas[0].startswith("fin:u:")


# --------------------------------------------------------------------------- DoD 3: topup + admin


async def test_dod_topup_gopay_admin(seeded_pg):
    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {
                        "items": [
                            {
                                "type": "transfer",
                                "amount": 100_000,
                                "account": "Mandiri",
                                "to_account": "GoPay",
                                "description": "Topup GoPay",
                            },
                            {
                                "type": "expense",
                                "amount": 1_000,
                                "account": "Mandiri",
                                "category": "Fees & Interest",
                                "description": "Biaya admin topup",
                            },
                        ]
                    },
                )
            )
        ]
    )
    bot, p = make_processor(seeded_pg, llm)
    await p.handle_update(msg_update("topup gopay 100k admin 1k"))

    async with seeded_pg() as s:
        rep = await svc.get_balances(s)
    bal = {r.name: r.balance for r in rep.rows}
    # Mandiri: 5.000.000 - 100.000 - 1.000 = 4.899.000; GoPay: 100.000 + 100.000 = 200.000
    assert bal["Mandiri"] == 4_899_000
    assert bal["GoPay"] == 200_000


# --------------------------------------------------------------------------- DoD 4 & 5: edit, reply, undo


async def test_dod_edit_reply_and_undo(seeded_pg):
    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {"items": [{"type": "expense", "amount": 20_000, "category": "Food", "description": "Nasgor"}]},
                )
            ),
            tool_resp(
                ToolCall("edit_transaction", {"target": "last", "fields": {"amount": 25_000}})
            ),
        ]
    )
    bot, p = make_processor(seeded_pg, llm)
    await p.handle_update(msg_update("nasgor 20k", update_id=1))
    await p.handle_update(msg_update("eh salah 25k", update_id=2))

    edit_text, edit_markup = bot.sent[-1]
    assert "Rp25.000" in edit_text and "sebelumnya Rp20.000" in edit_text

    # Audit log menyimpan snapshot sebelum perubahan
    async with seeded_pg() as s:
        upd = await s.scalar(select(AuditLog).where(AuditLog.action == "update"))
        t = await s.scalar(select(Transaction))
    assert upd is not None and upd.snapshot["amount"] == 20_000
    assert t.amount == 25_000

    # /undo membatalkan edit -> kembali ke 20.000
    await p.handle_update(msg_update("/undo", update_id=3))
    async with seeded_pg() as s:
        t = await s.scalar(select(Transaction))
    assert t.amount == 20_000 and t.deleted_at is None

    # Tombol Undo pada card pertama membatalkan transaksi (soft delete)
    first_undo_cb = [d for d in button_datas(bot.sent[0][1]) if d.startswith("fin:u:")][0]
    await p.handle_update(cb_update(first_undo_cb, msg_text=bot.sent[0][0], update_id=4))
    async with seeded_pg() as s:
        t = await s.scalar(select(Transaction))
    assert t.deleted_at is not None
    assert "Undo" in bot.edited[-1][1]


async def test_reply_to_card_includes_quoted_text(seeded_pg):
    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {"items": [{"type": "expense", "amount": 20_000, "category": "Food", "description": "Nasgor"}]},
                )
            ),
            tool_resp(ToolCall("edit_transaction", {"target": "#1", "fields": {"amount": 30_000}})),
        ]
    )
    bot, p = make_processor(seeded_pg, llm)
    await p.handle_update(msg_update("nasgor 20k", update_id=1))
    card_text = bot.sent[-1][0]
    await p.handle_update(msg_update("ganti jadi 30k", update_id=2, reply_to_text=card_text))
    # Pesan yang dikirim ke LLM memuat isi card yang di-reply (termasuk #1)
    assert "#1" in llm.calls[-1][1][-1].text
    assert "Rp30.000" in bot.sent[-1][0]


# --------------------------------------------------------------------------- DoD 6: set_balance


async def test_dod_set_balance_gopay(seeded_pg):
    llm = ScriptedLLM(
        [tool_resp(ToolCall("set_balance", {"account": "GoPay", "actual_balance": 150_000}))]
    )
    bot, p = make_processor(seeded_pg, llm)
    await p.handle_update(msg_update("saldo gopay sekarang 150k"))

    text, markup = bot.sent[-1]
    assert "GoPay" in text and "Rp100.000 → Rp150.000" in text and "+Rp50.000" in text
    assert any(d.startswith("fin:u:") for d in button_datas(markup))

    async with seeded_pg() as s:
        rep = await svc.get_balances(s, "GoPay")
        adj = await s.scalar(select(Transaction).where(Transaction.type == "adjustment"))
    assert rep.rows[0].balance == 150_000
    assert adj.amount == 50_000 and adj.adjust_sign == 1


# --------------------------------------------------------------------------- DoD 7: Credit Card


async def test_dod_credit_card_expense_and_payment(seeded_pg):
    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {
                        "items": [
                            {
                                "type": "expense",
                                "amount": 300_000,
                                "account": "cc",
                                "category": "Shopping",
                                "description": "Sepatu",
                            }
                        ]
                    },
                )
            ),
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {
                        "items": [
                            {
                                "type": "transfer",
                                "amount": 3_000_000,
                                "account": "bca",
                                "to_account": "cc",
                                "description": "Bayar CC",
                            }
                        ]
                    },
                )
            ),
        ]
    )
    bot, p = make_processor(seeded_pg, llm)

    async with seeded_pg() as s:
        before = await svc.get_balances(s)

    await p.handle_update(msg_update("beli sepatu 300k pake cc", update_id=1))
    async with seeded_pg() as s:
        after_spend = await svc.get_balances(s)
    # Belanja CC tidak mengubah /balance dan net worth
    assert after_spend.net_worth == before.net_worth
    assert all(r.name != "Credit Card" for r in after_spend.rows)

    # Tapi masuk ringkasan /month
    await p.handle_update(msg_update("/month", update_id=2))
    assert "Rp300.000" in bot.sent[-1][0] and "Shopping" in bot.sent[-1][0]

    # Bayar CC 3jt dari BCA = transfer -> saldo BCA berkurang 3jt
    await p.handle_update(msg_update("bayar cc 3jt dari bca", update_id=3))
    async with seeded_pg() as s:
        bca = await svc.get_balances(s, "BCA")
    assert bca.rows[0].balance == 7_000_000


# --------------------------------------------------------------------------- DoD 8: /balance


async def test_dod_balance_matches_seed_exactly(seeded_pg):
    bot, p = make_processor(seeded_pg)
    await p.handle_update(msg_update("/balance"))
    text = bot.sent[-1][0]

    assert "Credit Card" not in text
    assert "Mandiri" in text and "Rp5.000.000" in text
    assert "BCA" in text and "Rp10.000.000" in text
    # Total aset = 5+10+4+0.5+0.1+0.05+0+2+1 = 22.650.000
    # Total utang = 1.5 + 16.1 + 15 = 32.600.000
    # Net worth = 22.650.000 - 32.600.000 = -9.950.000
    assert "Aset: Rp22.650.000" in text
    assert "Total utang: Rp32.600.000" in text
    assert "Net worth: -Rp9.950.000" in text


# --------------------------------------------------------------------------- DoD 9 & 10: /cicilan + bayar


async def test_dod_cicilan_and_payment_matching(seeded_pg):
    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {
                        "items": [
                            {
                                "type": "transfer",
                                "amount": 1_882_000,
                                "account": "seabank",
                                "to_account": "indodana",
                                "description": "Bayar Indodana",
                            }
                        ]
                    },
                )
            )
        ]
    )
    bot, p = make_processor(seeded_pg, llm)

    # /cicilan menampilkan 4 cicilan dengan tanggal lunas sesuai DoD + proyeksi
    await p.handle_update(msg_update("/cicilan", update_id=1))
    text = bot.sent[-1][0]
    assert "SPinjam 6,1jt" in text and "5 Okt 2027" in text
    assert "Indodana 15jt" in text and "4 Okt 2027" in text
    assert "SPinjam 10jt" in text and "5 Jul 2027" in text
    assert "SPayLater (gabungan)" in text and "11 Jul 2027" in text
    assert "Proyeksi cicilan per bulan:" in text
    assert "Jan 2027" in text and "Okt 2027" in text

    # Bayar Indodana 1.882.000 dari Seabank -> transfer + jadwal Jan 2027 lunas
    await p.handle_update(msg_update("bayar indodana 1.882.000 dari seabank", update_id=2))
    pay_text = bot.sent[-1][0]
    assert "Indodana 15jt · tagihan Jan 2027 lunas (sisa 9×)" in pay_text

    async with seeded_pg() as s:
        plan = await s.scalar(select(InstallmentPlan).where(InstallmentPlan.description == "Indodana 15jt"))
        jan = await s.scalar(
            select(InstallmentSchedule)
            .where(InstallmentSchedule.plan_id == plan.id)
            .order_by(InstallmentSchedule.due_date)
            .limit(1)
        )
        rep = await svc.get_balances(s)
    assert jan.paid_txn_id is not None
    bal = {r.name: r.balance for r in rep.rows}
    assert bal["Seabank"] == 4_000_000 - 1_882_000
    assert bal["Indodana"] == -15_000_000 + 1_882_000

    # Undo pembayaran melepaskan tanda lunas
    await p.handle_update(msg_update("/undo", update_id=3))
    async with seeded_pg() as s:
        jan2 = await s.get(InstallmentSchedule, jan.id)
    assert jan2.paid_txn_id is None


async def test_ambiguous_installment_shows_buttons(seeded_pg):
    # Buat dua pinjaman di SPinjam dengan nominal sama persis (500.000)
    async with seeded_pg() as s:
        spinjam = await s.scalar(select(Account).where(Account.name == "SPinjam"))
        for desc in ("SPinjam A", "SPinjam B"):
            plan = InstallmentPlan(
                account_id=spinjam.id, description=desc, tenor_months=2,
                monthly_amount=500_000, first_due_date=datetime(2027, 1, 5).date(),
            )  # fmt: skip
            s.add(plan)
            await s.flush()
            s.add(InstallmentSchedule(plan_id=plan.id, due_date=datetime(2027, 1, 5).date(), amount=500_000))
        await s.commit()

    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {
                        "items": [
                            {
                                "type": "transfer",
                                "amount": 500_000,
                                "account": "seabank",
                                "to_account": "spinjam",
                                "description": "Bayar SPinjam",
                            }
                        ]
                    },
                )
            )
        ]
    )
    bot, p = make_processor(seeded_pg, llm)
    await p.handle_update(msg_update("bayar spinjam 500k dari seabank", update_id=1))
    text, markup = bot.sent[-1]
    pay_btns = [d for d in button_datas(markup) if d.startswith("fin:pay:")]
    assert len(pay_btns) == 2

    # Klik tombol pertama -> menandai lunas
    await p.handle_update(cb_update(pay_btns[0], msg_text=text, update_id=2))
    assert "lunas" in bot.edited[-1][1]


# --------------------------------------------------------------------------- DoD 11: /month & backfill


async def test_dod_month_cycle_and_opening_balance_cutoff(seeded_pg):
    async with seeded_pg() as s:
        # 20 Nov 2026: di luar siklus 25 Nov - 24 Des DAN sebelum opening_balance_at (1 Des)
        await svc.create_transactions(
            s,
            [svc.TxnInput("expense", 99_000, "Mandiri", None, "Food", "Lama", None, datetime(2026, 11, 20, 12, 0, tzinfo=TZ))],
            now=NOW,
        )
        # 26 Nov 2026: di DALAM siklus 25 Nov - 24 Des, tapi sebelum opening_balance_at (1 Des)
        await svc.create_transactions(
            s,
            [svc.TxnInput("expense", 40_000, "Mandiri", None, "Food", "Akhir Nov", None, datetime(2026, 11, 26, 12, 0, tzinfo=TZ))],
            now=NOW,
        )
        # 7 Des 2026: di dalam siklus DAN sesudah opening_balance_at
        await svc.create_transactions(
            s,
            [svc.TxnInput("expense", 30_000, "Mandiri", None, "Jajan", "Kopi Des", None, NOW)],
            now=NOW,
        )
        await s.commit()

    bot, p = make_processor(seeded_pg, now=NOW)
    await p.handle_update(msg_update("/month", update_id=1))
    text = bot.sent[-1][0]
    assert "Siklus 25 Nov - 24 Des" in text
    assert "Rp70.000" in text  # 40k + 30k; 99k di 20 Nov tidak ikut

    # Saldo Mandiri hanya terpotong 30k (transaksi 20 Nov & 26 Nov sebelum opening_balance_at 1 Des)
    async with seeded_pg() as s:
        mandiri = await svc.get_balances(s, "Mandiri")
        nov = await svc.summarize(s, "month:2026-11", NOW)
    assert mandiri.rows[0].balance == 5_000_000 - 30_000
    assert nov.period.label == "Nov 2026" and nov.total == 139_000  # 99k + 40k


# --------------------------------------------------------------------------- Tombol Kategori, /today, validasi Pydantic


async def test_category_button_and_today_and_validation(seeded_pg):
    # Validasi Pydantic gagal -> error dikembalikan ke LLM -> LLM memperbaiki di putaran 2
    llm = ScriptedLLM(
        [
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {"items": [{"type": "expense", "amount": -50, "category": "Food", "description": "Salah"}]},
                )
            ),
            tool_resp(
                ToolCall(
                    "log_transactions",
                    {"items": [{"type": "expense", "amount": 15_000, "category": "Food", "description": "Bakso"}]},
                )
            ),
        ]
    )
    bot, p = make_processor(seeded_pg, llm)
    await p.handle_update(msg_update("bakso 15k", update_id=1))
    assert len(llm.calls) == 2
    assert "Bakso · Rp15.000" in bot.sent[-1][0]

    # /today tanpa LLM
    await p.handle_update(msg_update("/today", update_id=2))
    assert "Bakso" in bot.sent[-1][0] and "Pengeluaran: Rp15.000" in bot.sent[-1][0]

    # Tombol Kategori -> pilih Jajan
    cat_cb = [d for d in button_datas(bot.sent[0][1]) if d.startswith("fin:c:")][0]
    await p.handle_update(cb_update(cat_cb, msg_text=bot.sent[0][0], update_id=3))
    jajan_cb = [
        btn.callback_data
        for row in bot.edited[-1][2].inline_keyboard
        for btn in row
        if btn.text == "Jajan"
    ][0]
    await p.handle_update(cb_update(jajan_cb, update_id=4))
    assert "Jajan · Mandiri" in bot.edited[-1][1]

    # Callback dari user lain diabaikan total
    before_edits = len(bot.edited)
    await p.handle_update(cb_update(cat_cb, uid=999, update_id=5))
    assert len(bot.edited) == before_edits
