"""Test M6 (Finance lanjutan): cicilan baru, budget per siklus, rencana gajian,
transaksi berulang, bayar CC, laporan (/laporan & /api/finance/reports), dan insight."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from app.core.contracts import CommandContext, JobContext, ToolContext
from app.modules.finance import commands as fin_cmd
from app.modules.finance import jobs as fin_jobs
from app.modules.finance import m6
from app.modules.finance import service as fin_svc
from app.modules.finance import tools as fin_tools
from app.modules.finance.models import (
    Category,
    CyclePlan,
    InstallmentPlan,
    InstallmentSchedule,
    Transaction,
)
from tests.test_dashboard_api import _login_client, _make_app

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 8, 14, 0, tzinfo=TZ)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, *, chat_id: int, text: str, reply_markup=None) -> None:
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})


def _tool_ctx(session, now: datetime = NOW) -> ToolContext:
    return ToolContext(session=session, chat_id=42, now=now, source="telegram", message_id=1)


def _cmd_ctx(session, now: datetime = NOW) -> CommandContext:
    return CommandContext(session=session, chat_id=42, args="", now=now)


def _job_ctx(session, bot: FakeBot, now: datetime = NOW) -> JobContext:
    return JobContext(session=session, bot=bot, chat_id=42, now=now, settings=SimpleNamespace())


# --------------------------------------------------------------------------- A. Cicilan baru


async def test_m6_create_pay_and_undo_installment(seeded_pg):
    async with seeded_pg() as s:
        # "beli sepatu 900k pake spaylater 3x, bunga 15rb/bulan"
        res = await fin_tools.create_installment_tool(
            fin_tools.CreateInstallmentArgs(
                description="Sepatu lari",
                principal=900_000,
                account="SPayLater",
                tenor_months=3,
                monthly_fee=15_000,
                category="Shopping",
            ),
            _tool_ctx(s, NOW),
        )
        assert res.ok and res.card is not None
        assert "Sepatu lari" in res.card.text
        assert "Rp900.000" in res.card.text
        assert "3×" in res.card.text
        assert any("Undo" in lbl for row in res.card.buttons for lbl, _ in row)

        plan_id = res.data["plan_id"]
        plan = await s.get(InstallmentPlan, plan_id)
        assert plan is not None
        assert plan.principal == 900_000
        assert plan.monthly_amount == 300_000
        assert plan.monthly_fee == 15_000
        assert plan.first_due_date == date(2027, 1, 11)  # aturan SPayLater: tgl 11 bulan berikutnya

        scheds = list(
            (
                await s.scalars(
                    select(InstallmentSchedule)
                    .where(InstallmentSchedule.plan_id == plan.id)
                    .order_by(InstallmentSchedule.due_date)
                )
            ).all()
        )
        assert len(scheds) == 3
        assert [sc.amount for sc in scheds] == [315_000, 315_000, 315_000]
        assert [sc.due_date for sc in scheds] == [
            date(2027, 1, 11),
            date(2027, 2, 11),
            date(2027, 3, 11),
        ]

        # Muncul di /cicilan
        cicilan_reply = await fin_cmd.cmd_cicilan(_cmd_ctx(s, NOW))
        assert "Sepatu lari" in cicilan_reply.text

        # Reminder jatuh tempo H-3 ikut jalan (8 Jan 2027 untuk jatuh tempo 11 Jan 2027)
        bot = FakeBot()
        await fin_jobs.installment_reminders_job(
            _job_ctx(s, bot, datetime(2027, 1, 8, 9, 0, tzinfo=TZ))
        )
        assert bot.sent and "Sepatu lari" in bot.sent[0]["text"]

        # Bayar jadwal pertama -> pokok 300k transfer ke SPayLater, bunga 15k expense Fees & Interest
        transfer_txn, fee_txn, _ = await m6.pay_installment_schedule(
            s, scheds[0].id, from_account="BCA", now=datetime(2027, 1, 11, 10, 0, tzinfo=TZ)
        )
        await s.commit()
        assert transfer_txn.type == "transfer" and transfer_txn.amount == 300_000
        assert fee_txn is not None and fee_txn.type == "expense" and fee_txn.amount == 15_000
        fee_cat = await s.get(Category, fee_txn.category_id)
        assert fee_cat is not None and fee_cat.name == "Fees & Interest"

    # Test Undo cicilan baru (hapus expense + plan + semua jadwal)
    async with seeded_pg() as s:
        res2 = await m6.create_installment(
            s,
            description="Jaket",
            principal=600_000,
            account="SPayLater",
            tenor_months=2,
            monthly_fee=0,
            now=NOW,
        )
        await s.commit()
        pid2 = res2.plan.id
        exp_id = res2.expense_txn.id

        await m6.undo_installment(s, pid2, now=NOW)
        await s.commit()

        assert await s.get(InstallmentPlan, pid2) is None
        exp_row = await s.get(Transaction, exp_id)
        assert exp_row is not None and exp_row.deleted_at is not None

        # Akun tanpa aturan due_day (mis. BCA) -> needs_due_date=True
        need_res = await m6.create_installment(
            s,
            description="Laptop",
            principal=3_000_000,
            account="BCA",
            tenor_months=3,
            now=NOW,
        )
        assert need_res.needs_due_date is True


# --------------------------------------------------------------------------- B. Budget per siklus


async def test_m6_budget_alerts_80_100_and_display(seeded_pg):
    async with seeded_pg() as s:
        # "budget jajan 500rb"
        b_res = await fin_tools.set_budget_tool(
            fin_tools.SetBudgetArgs(category="Jajan", amount=500_000),
            _tool_ctx(s, NOW),
        )
        assert b_res.ok

        # 1. Belanja 410k lewat CC -> lewat 80% (82%), alert 80% muncul sekali
        r1 = await fin_tools.log_transactions(
            fin_tools.LogTransactionsArgs(
                items=[
                    fin_tools.LogItem(
                        type="expense",
                        amount=410_000,
                        account="Credit Card",
                        category="Jajan",
                        description="Kopi & snack",
                    )
                ]
            ),
            _tool_ctx(s, NOW),
        )
        assert r1.ok and len(r1.data["budget_alerts"]) == 1
        assert "82%" in r1.data["budget_alerts"][0]

        # 2. Belanja 30k lagi (total 440k = 88%) -> TIDAK mengulang peringatan 80%
        r2 = await fin_tools.log_transactions(
            fin_tools.LogTransactionsArgs(
                items=[
                    fin_tools.LogItem(
                        type="expense", amount=30_000, account="BCA", category="Jajan", description="Es teh"
                    )
                ]
            ),
            _tool_ctx(s, NOW),
        )
        assert r2.ok and r2.data["budget_alerts"] == []

        # 3. Belanja 80k lagi (total 520k = 104%) -> peringatan 100% muncul sekali
        r3 = await fin_tools.log_transactions(
            fin_tools.LogTransactionsArgs(
                items=[
                    fin_tools.LogItem(
                        type="expense", amount=80_000, account="BCA", category="Jajan", description="Boba"
                    )
                ]
            ),
            _tool_ctx(s, NOW),
        )
        assert r3.ok and len(r3.data["budget_alerts"]) == 1
        assert "104%" in r3.data["budget_alerts"][0]

        # 4. Belanja 10k lagi -> TIDAK mengulang peringatan 100%
        r4 = await fin_tools.log_transactions(
            fin_tools.LogTransactionsArgs(
                items=[
                    fin_tools.LogItem(
                        type="expense", amount=10_000, account="BCA", category="Jajan", description="Permen"
                    )
                ]
            ),
            _tool_ctx(s, NOW),
        )
        assert r4.ok and r4.data["budget_alerts"] == []

        # Transfer & adjustment tidak dihitung ke budget; sisa budget tampil di /month & recap malam
        m_reply = await fin_cmd.cmd_month(_cmd_ctx(s, NOW))
        assert "Sisa budget siklus ini" in m_reply.text
        assert "Jajan" in m_reply.text

        bot = FakeBot()
        await fin_jobs.daily_recap_job(_job_ctx(s, bot, NOW))
        assert bot.sent and "Sisa budget siklus ini" in bot.sent[0]["text"]


# --------------------------------------------------------------------------- C. Rencana gajian


async def test_m6_payday_cycle_plan_and_prompt_job(seeded_pg):
    # Gunakan 25 Nov 2026 (Rabu, hari kerja normal; gajian efektif Des diuji di M6.5)
    payday_dt = datetime(2026, 11, 25, 12, 0, tzinfo=TZ)
    async with seeded_pg() as s:
        # Belum ada gaji tgl 25 pukul 12:00 -> bot bertanya
        bot = FakeBot()
        await fin_jobs.payday_check_job(_job_ctx(s, bot, payday_dt))
        assert bot.sent and "Sudah gajian? Berapa?" in bot.sent[0]["text"]

        # Tambah budget 500rb + recurring 186rb
        await m6.set_budget(s, category="Jajan", amount=500_000)
        await m6.create_recurring_rule(
            s, description="Netflix", day_of_month=5, account="Credit Card", category="Subscriptions", amount=186_000
        )
        await s.commit()

        # Catat "gajian 8jt" -> otomatis memicu Rencana Gajian + simpan snapshot cycle_plans
        sal_res = await fin_tools.log_transactions(
            fin_tools.LogTransactionsArgs(
                items=[
                    fin_tools.LogItem(
                        type="income",
                        amount=8_000_000,
                        account="BCA",
                        category="Salary",
                        description="Gaji Desember",
                    )
                ]
            ),
            _tool_ctx(s, payday_dt),
        )
        assert sal_res.ok and sal_res.data["cycle_plan_triggered"] is True
        assert "Rencana gajian" in sal_res.card.text

        snap = await s.scalar(select(CyclePlan).where(CyclePlan.cycle_start == date(2026, 11, 25)))
        assert snap is not None
        assert snap.income_total == 8_000_000
        assert snap.recurring_total == 186_000
        assert snap.budget_total == 500_000
        assert snap.free_amount == 8_000_000 - snap.installments_due - 186_000 - 500_000

        # /rencana menampilkan rencana berjalan
        rencana_reply = await fin_cmd.cmd_rencana(_cmd_ctx(s, payday_dt))
        assert "Rencana gajian" in rencana_reply.text
        assert "Sisa bebas" in rencana_reply.text

        # Setelah gaji tercatat, job payday_check tidak bertanya lagi
        bot2 = FakeBot()
        await fin_jobs.payday_check_job(_job_ctx(s, bot2, payday_dt))
        assert bot2.sent == []


# --------------------------------------------------------------------------- D. Transaksi berulang & Bayar CC


async def test_m6_recurring_rules_dedup_ask_amount_and_cc_payment(seeded_pg):
    day5 = datetime(2027, 1, 5, 8, 0, tzinfo=TZ)
    async with seeded_pg() as s:
        # 1. "netflix 186rb tiap tanggal 5 pake cc"
        await m6.create_recurring_rule(
            s,
            description="Netflix",
            merchant="Netflix",
            amount=186_000,
            account="Credit Card",
            category="Subscriptions",
            day_of_month=5,
        )
        # 2. Rule ask_amount=True (listrik mobil)
        await m6.create_recurring_rule(
            s,
            description="Listrik mobil",
            amount=None,
            account="BCA",
            category="Charging",
            day_of_month=5,
            ask_amount=True,
        )
        await s.commit()

        bot = FakeBot()
        await fin_jobs.recurring_daily_job(_job_ctx(s, bot, day5))
        assert len(bot.sent) == 2
        assert any("Netflix" in m["text"] and "Rp186.000" in m["text"] for m in bot.sent)
        assert any("Listrik mobil" in m["text"] and "Berapa nominalnya" in m["text"] for m in bot.sent)

        # Pastikan source='recurring'
        nf_txn = await s.scalar(
            select(Transaction).where(Transaction.description == "Netflix", Transaction.deleted_at.is_(None))
        )
        assert nf_txn is not None and nf_txn.source == "recurring"

        # Jalankan lagi di hari yang sama -> idempoten, tidak dobel
        bot_again = FakeBot()
        await fin_jobs.recurring_daily_job(_job_ctx(s, bot_again, day5))
        assert bot_again.sent == []

        # Bulan berikutnya (Feb 5): sudah dicatat manual tgl 4 Feb -> tidak dicatat dobel oleh job 5 Feb
        await fin_svc.create_transactions(
            s,
            [
                fin_svc.TxnInput(
                    type="expense",
                    amount=186_000,
                    account="Credit Card",
                    category="Subscriptions",
                    description="Netflix",
                    merchant="Netflix",
                    occurred_at=datetime(2027, 2, 4, 10, 0, tzinfo=TZ),
                )
            ],
            now=datetime(2027, 2, 4, 10, 0, tzinfo=TZ),
        )
        await s.commit()
        bot_feb = FakeBot()
        await fin_jobs.recurring_daily_job(_job_ctx(s, bot_feb, datetime(2027, 2, 5, 8, 0, tzinfo=TZ)))
        # Hanya Listrik mobil yang dikirim; Netflix dilewati karena sudah ada transaksi serupa +-3 hari
        assert len(bot_feb.sent) == 1
        assert "Listrik mobil" in bot_feb.sent[0]["text"]

        # "bayar cc 500k dari bca" -> /month tidak bertambah, saldo BCA berkurang 500k
        bca = await fin_svc.resolve_account(s, "BCA")
        bal_before = await fin_svc.current_balance(s, bca.id)
        month_before = await fin_svc.summarize(s, "this_cycle", day5, type="expense")

        await fin_svc.create_transactions(
            s,
            [
                fin_svc.TxnInput(
                    type="transfer",
                    amount=500_000,
                    account="BCA",
                    to_account="Credit Card",
                    description="Bayar CC",
                    occurred_at=day5,
                )
            ],
            now=day5,
        )
        await s.commit()

        bal_after = await fin_svc.current_balance(s, bca.id)
        month_after = await fin_svc.summarize(s, "this_cycle", day5, type="expense")
        assert bal_after == bal_before - 500_000
        assert month_after.total == month_before.total


# --------------------------------------------------------------------------- E. Laporan, Akhir Siklus & Insight


async def test_m6_reports_identical_cycle_end_job_and_insights(seeded_pg):
    # Malam sebelum gajian efektif Des 2026 (25 Des libur -> gajian efektif 24 Des -> laporan tgl 23 Des 21:00)
    end_dt = datetime(2026, 12, 23, 21, 0, tzinfo=TZ)

    async with seeded_pg() as s:
        # Data 3 siklus sebelumnya (Sep, Okt, Nov) masing-masing Food 100k
        for dt_prev in (
            datetime(2026, 9, 10, 12, 0, tzinfo=TZ),
            datetime(2026, 10, 10, 12, 0, tzinfo=TZ),
            datetime(2026, 11, 10, 12, 0, tzinfo=TZ),
        ):
            await fin_svc.create_transactions(
                s,
                [fin_svc.TxnInput("expense", 100_000, "BCA", None, "Food", "Makan", None, dt_prev)],
                now=dt_prev,
            )

        # Siklus ini (25 Nov - 24 Des): Food 200k (+100% vs rata-rata 100k -> > 30% insight!)
        await fin_svc.create_transactions(
            s,
            [
                fin_svc.TxnInput("expense", 200_000, "BCA", None, "Food", "Makan besar", None, end_dt - timedelta(days=2)),
                fin_svc.TxnInput("income", 5_000_000, "BCA", None, "Salary", "Gaji", None, end_dt - timedelta(days=20)),
            ],
            now=end_dt,
        )
        await m6.set_budget(s, category="Food", amount=300_000)
        await s.commit()

        # 1. Insight kosong jika data < 3 siklus; muncul jika >= 3 siklus dan Food naik +100% (> 30%)
        assert await m6.compute_insights(s, datetime(2026, 10, 20, 12, 0, tzinfo=TZ)) == []
        ins = await m6.compute_insights(s, end_dt)
        assert any(i.category == "Food" and i.pct_change == 100 and i.direction == "up" for i in ins)

        # 2. Laporan akhir siklus tgl 24 pukul 21:00 terkirim lengkap dengan budget & insight
        bot = FakeBot()
        await fin_jobs.cycle_end_report_job(_job_ctx(s, bot, end_dt))
        assert len(bot.sent) == 1
        assert "Laporan akhir siklus" in bot.sent[0]["text"]
        assert "Status budget" in bot.sent[0]["text"]
        assert "Food" in bot.sent[0]["text"]

        # 3. /laporan dan build_cycle_report memakai fungsi yang sama
        rep_svc = await m6.build_cycle_report(s, end_dt, cycle_offset=0)
        lap_reply = await fin_cmd.cmd_laporan(_cmd_ctx(s, end_dt))
        assert "Rp200.000" in lap_reply.text
        assert "Rp5.000.000" in lap_reply.text
        assert rep_svc["total_expense"] == 200_000
        assert rep_svc["total_income"] == 5_000_000

    # 4. API /api/finance/reports mengembalikan struktur lengkap & konsisten
    app = _make_app(seeded_pg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://assistant.alxtim.my.id"
    ) as client:
        await _login_client(client)
        r = await client.get("/api/finance/reports?cycle_offset=0")
        assert r.status_code == 200
        body = r.json()
        assert "expense_vs_cashflow" in body
        assert len(body["trend_6_cycles"]) == 6
        assert "budgets" in body
        assert "cycle_plan" in body
