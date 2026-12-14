"""Test M6.5: hari gajian efektif (libur + cuti bersama + -3 hari gaji lebih awal),
target tabungan virtual, dan saran keuangan hari gajian (snowball + validator + Terapkan alokasi)."""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from app.core.confirmations import service as confirmations_service
from app.core.contracts import CallbackContext, CommandContext, JobContext, ToolContext
from app.core.llm.client import LLMClient, LLMError, LLMMessage, LLMResponse, LLMUsage, ToolSpec
from app.modules.finance import advisor
from app.modules.finance import commands as fin_cmd
from app.modules.finance import jobs as fin_jobs
from app.modules.finance import m6
from app.modules.finance import savings as sav_svc
from app.modules.finance import service as fin_svc
from app.modules.finance import tools as fin_tools
from app.modules.finance.models import AdvisorNote, CyclePlan, InstallmentPlan, InstallmentSchedule
from app.modules.finance.periods import PaydayCalendar, resolve_period
from tests.test_dashboard_api import _login_client, _make_app

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 14, 15, 0, tzinfo=TZ)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, *, chat_id: int, text: str, reply_markup=None) -> None:
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})


class StubAdvisorLLM(LLMClient):
    def __init__(self, reply_text: str | None = None, *, fail: bool = False) -> None:
        self.reply_text = reply_text
        self.fail = fail
        self.calls: int = 0
        self.last_prompt: str = ""

    async def generate(
        self, system: str, messages: list[LLMMessage], tools: list[ToolSpec]
    ) -> LLMResponse:
        self.calls += 1
        self.last_prompt = messages[-1].text if messages else ""
        if self.fail:
            raise LLMError("stub error")
        text = self.reply_text or ""
        return LLMResponse(
            text=text,
            tool_calls=[],
            message=LLMMessage(role="assistant", text=text),
            usage=LLMUsage(model="gemini-2.5-pro", input_tokens=400, output_tokens=150, latency_ms=200),
        )


def _tool_ctx(session, now: datetime = NOW, *, advisor_llm=None) -> ToolContext:
    return ToolContext(
        session=session, chat_id=42, now=now, source="telegram", message_id=1, advisor_llm=advisor_llm
    )


def _cmd_ctx(session, now: datetime = NOW) -> CommandContext:
    return CommandContext(session=session, chat_id=42, args="", now=now)


def _job_ctx(session, bot: FakeBot, now: datetime = NOW, *, advisor_llm=None) -> JobContext:
    return JobContext(
        session=session,
        bot=bot,
        chat_id=42,
        now=now,
        settings=SimpleNamespace(allowed_telegram_id=42),
        llm=advisor_llm,
        advisor_llm=advisor_llm,
    )


# --------------------------------------------------------------------------- A. Hari gajian efektif


async def test_m65_effective_payday_holidays_override_and_cycle_jobs(seeded_pg):
    cal = PaydayCalendar(payday_day=25)
    # 25 Des 2026 = Hari Raya Natal (libur nasional) -> maju ke 24 Des 2026
    assert cal.effective_payday(2026, 12) == date(2026, 12, 24)
    # 25 Apr 2027 = Minggu -> maju ke Jumat 23 Apr 2027
    assert cal.effective_payday(2027, 4) == date(2027, 4, 23)

    # Cek resolve_period memakai kalender ini
    per_dec24 = resolve_period("this_cycle", datetime(2026, 12, 24, 10, 0, tzinfo=TZ), cal)
    assert per_dec24.start == datetime(2026, 12, 24, 0, 0, tzinfo=TZ)
    per_apr23 = resolve_period("this_cycle", datetime(2027, 4, 23, 10, 0, tzinfo=TZ), cal)
    assert per_apr23.start == datetime(2027, 4, 23, 0, 0, tzinfo=TZ)

    # Override cuti bersama manual (mis. 24 Des cuti bersama -> maju lagi ke 23 Des)
    async with seeded_pg() as s:
        await fin_svc.add_holiday_override(s, date(2026, 12, 24), "Cuti bersama Natal")
        await s.commit()

        db_cal = await fin_svc.get_cycle_calendar(s)
        assert db_cal.effective_payday(2026, 12) == date(2026, 12, 23)

        # /month & budget memakai siklus efektif yang sama (mulai 23 Des)
        await m6.set_budget(s, category="Jajan", amount=500_000)
        await fin_svc.create_transactions(
            s,
            [
                fin_svc.TxnInput(
                    "expense",
                    120_000,
                    "BCA",
                    None,
                    "Jajan",
                    "Boba",
                    None,
                    datetime(2026, 12, 23, 11, 0, tzinfo=TZ),
                )
            ],
            now=datetime(2026, 12, 23, 11, 0, tzinfo=TZ),
        )
        await s.commit()

        m_reply = await fin_cmd.cmd_month(_cmd_ctx(s, datetime(2026, 12, 23, 15, 0, tzinfo=TZ)))
        assert "Siklus 23 Des" in m_reply.text
        assert "Rp120.000" in m_reply.text

        # Laporan akhir siklus terkirim malam sebelum hari gajian efektif (22 Des 21:00 untuk 23 Des)
        bot_end = FakeBot()
        await fin_jobs.cycle_end_report_job(_job_ctx(s, bot_end, datetime(2026, 12, 22, 21, 0, tzinfo=TZ)))
        assert len(bot_end.sent) == 1
        assert "Laporan akhir siklus" in bot_end.sent[0]["text"]

        # Tidak terkirim di malam yang bukan malam sebelum gajian efektif
        bot_noop = FakeBot()
        await fin_jobs.cycle_end_report_job(_job_ctx(s, bot_noop, datetime(2026, 12, 24, 21, 0, tzinfo=TZ)))
        assert bot_noop.sent == []


async def test_m65_early_salary_window_and_followup_reminder(seeded_pg):
    # Desember 2026: 25 Des libur -> gajian efektif = 24 Des 2026
    async with seeded_pg() as s:
        # 1. Gaji dicatat 2 hari sebelum gajian efektif (22 Des) -> masuk ke siklus 24 Des,
        #    dan memicu rencana gajian + saran otomatis
        early_dt = datetime(2026, 12, 22, 16, 0, tzinfo=TZ)
        llm = StubAdvisorLLM(
            "Pemasukan siklus ini Rp10.000.000 dengan kondisi kas aman. "
            "Kewajiban tetap rendah sehingga ruang tabungan besar. "
            "Prioritaskan kewajiban lalu target tabungan.\n\n"
            "1. Sisihkan dana darurat Rp1.000.000 — menjaga cadangan.\n"
            "2. Amankan cicilan & kebutuhan Rp0 — aman.\n"
            "3. Sisihkan tabungan Rp500.000 — jaga progres.\n\n"
            "Risiko: pengeluaran impulsif.\n\n"
            + advisor.DISCLAIMER
        )
        res = await fin_tools.log_transactions(
            fin_tools.LogTransactionsArgs(
                items=[
                    fin_tools.LogItem(
                        type="income",
                        amount=10_000_000,
                        account="BCA",
                        category="Salary",
                        description="Gaji Des awal",
                        occurred_at=early_dt,
                    )
                ]
            ),
            _tool_ctx(s, early_dt, advisor_llm=llm),
        )
        assert res.ok and res.data["cycle_plan_triggered"] is True
        assert res.data["advisor_triggered"] is True
        assert "Siklus 24 Des" in res.card.text
        assert res.extra_cards and "Terapkan" not in ""  # card saran terlampir

        snap = await s.scalar(select(CyclePlan).where(CyclePlan.cycle_start == date(2026, 12, 24)))
        assert snap is not None and snap.income_total == 10_000_000

        # Pada 24 Des 12:00 (hari gajian efektif), payday_check DILEWATI karena gaji sudah tercatat
        bot_chk = FakeBot()
        await fin_jobs.payday_check_job(_job_ctx(s, bot_chk, datetime(2026, 12, 24, 12, 0, tzinfo=TZ)))
        assert bot_chk.sent == []

        # Pada 24 Des 09:00, payday_advisor TIDAK kirim ulang (idempoten karena sudah dibuat 22 Des)
        bot_adv = FakeBot()
        await fin_jobs.payday_advisor_job(
            _job_ctx(s, bot_adv, datetime(2026, 12, 24, 9, 0, tzinfo=TZ), advisor_llm=llm)
        )
        assert bot_adv.sent == []

    # 2. Uji pengingat susulan sehari setelah gajian efektif pukul 09:00 jika belum ada gaji
    async with seeded_pg() as s:
        # Gunakan Apr 2027 (25 Apr Minggu -> efektif 23 Apr 2027)
        bot_rem = FakeBot()
        await fin_jobs.payday_advisor_job(
            _job_ctx(s, bot_rem, datetime(2027, 4, 24, 9, 0, tzinfo=TZ))
        )
        assert len(bot_rem.sent) == 1 and "Pengingat gajian" in bot_rem.sent[0]["text"]

        # Panggil lagi -> berhenti (tidak kirim dua kali)
        bot_rem2 = FakeBot()
        await fin_jobs.payday_advisor_job(
            _job_ctx(s, bot_rem2, datetime(2027, 4, 24, 9, 30, tzinfo=TZ))
        )
        assert bot_rem2.sent == []


# --------------------------------------------------------------------------- B. Target Tabungan


async def test_m65_savings_goals_balance_breakdown_and_achievement(seeded_pg):
    async with seeded_pg() as s:
        # Buat akun Seabank dengan saldo awal 10.000.000
        await fin_svc.create_transactions(
            s,
            [
                fin_svc.TxnInput(
                    "income", 10_000_000, "Mandiri", None, "Salary", "Saldo awal", None, NOW
                )
            ],
            now=NOW,
        )
        await s.commit()

        mandiri = await fin_svc.resolve_account(s, "Mandiri")
        bal_before = await fin_svc.current_balance(s, mandiri.id)

        # 1. "nabung buat laptop 15jt sampai Juni di Mandiri"
        g_res = await fin_tools.create_goal_tool(
            fin_tools.CreateGoalArgs(
                name="Laptop",
                target_amount=15_000_000,
                target_date=date(2027, 6, 30),
                account="Mandiri",
            ),
            _tool_ctx(s, NOW),
        )
        assert g_res.ok and "Laptop" in g_res.card.text
        assert g_res.data["suggested_per_cycle"] > 0

        # 2. "sisihkan 500rb buat laptop" -> saldo total tidak berubah, laporan pengeluaran tidak berubah
        exp_before = await fin_svc.summarize(s, "this_cycle", NOW, type="expense")
        a_res = await fin_tools.allocate_to_goal_tool(
            fin_tools.AllocateToGoalArgs(goal="Laptop", amount=500_000),
            _tool_ctx(s, NOW),
        )
        assert a_res.ok and a_res.data["allocated"] == 500_000
        bal_after = await fin_svc.current_balance(s, mandiri.id)
        exp_after = await fin_svc.summarize(s, "this_cycle", NOW, type="expense")
        assert bal_after == bal_before
        assert exp_after.total == exp_before.total

        # 3. /tabungan menampilkan progres, saran per siklus, perkiraan tercapai
        tab_reply = await fin_cmd.cmd_tabungan(_cmd_ctx(s, NOW))
        assert "Laptop" in tab_reply.text
        assert "Rp500.000 / Rp15.000.000" in tab_reply.text
        assert "Saran:" in tab_reply.text

        # 4. /balance memecah Mandiri menjadi tersisihkan & bebas
        bal_reply = await fin_cmd.cmd_balance(_cmd_ctx(s, NOW))
        assert "tersisihkan Rp500.000" in bal_reply.text
        assert f"bebas" in bal_reply.text

        # 5. Rencana gajian mengurangkan saran alokasi tabungan dari sisa bebas
        plan_view = await m6.build_or_update_cycle_plan(s, NOW)
        assert plan_view.savings_total > 0
        assert (
            plan_view.free_amount
            == plan_view.income_total
            - plan_view.installments_due
            - plan_view.recurring_total
            - plan_view.budget_total
            - plan_view.savings_total
        )

        # 6. Alokasi melebihi saldo bebas akun -> ditolak dengan penjelasan
        over_res = await fin_tools.allocate_to_goal_tool(
            fin_tools.AllocateToGoalArgs(goal="Laptop", amount=bal_before + 1_000_000),
            _tool_ctx(s, NOW),
        )
        assert over_res.ok is False and "tidak cukup" in over_res.message.lower()

        # 7. Pakai dana dari tabungan (withdraw)
        w_res = await fin_tools.withdraw_from_goal_tool(
            fin_tools.WithdrawFromGoalArgs(goal="Laptop", amount=200_000),
            _tool_ctx(s, NOW),
        )
        assert w_res.ok and w_res.data["allocated"] == 300_000

        # 8. Target kecil sampai 100% -> status achieved & pesan perayaan
        g2 = await fin_tools.create_goal_tool(
            fin_tools.CreateGoalArgs(
                name="Headset", target_amount=200_000, target_date=date(2027, 1, 30), account="Mandiri"
            ),
            _tool_ctx(s, NOW),
        )
        assert g2.ok
        a2 = await fin_tools.allocate_to_goal_tool(
            fin_tools.AllocateToGoalArgs(goal="Headset", amount=200_000),
            _tool_ctx(s, NOW),
        )
        assert a2.ok and a2.data["achieved"] is True
        assert "Selamat" in a2.card.text


# --------------------------------------------------------------------------- C. Saran Keuangan Hari Gajian


async def test_m65_payday_advisor_snowball_guardrail_and_apply_confirmation(seeded_pg):
    # Apr 2027: 25 Apr Minggu -> gajian efektif 23 Apr 2027
    payday_morning = datetime(2027, 4, 23, 9, 0, tzinfo=TZ)

    async with seeded_pg() as s:
        # 2 cicilan aktif berbeda sisa: Utang B (600k, paling kecil) vs Utang A (2.000k)
        p_big = InstallmentPlan(
            account_id=(await fin_svc.resolve_account(s, "SPayLater")).id,
            description="Cicilan Besar",
            principal=2_000_000,
            tenor_months=4,
            monthly_amount=500_000,
            monthly_fee=0,
            first_due_date=date(2027, 5, 11),
            status="active",
        )
        p_small = InstallmentPlan(
            account_id=(await fin_svc.resolve_account(s, "SPayLater")).id,
            description="Cicilan Kecil",
            principal=600_000,
            tenor_months=2,
            monthly_amount=300_000,
            monthly_fee=0,
            first_due_date=date(2027, 5, 11),
            status="active",
        )
        s.add_all([p_big, p_small])
        await s.flush()
        s.add_all([
            InstallmentSchedule(plan_id=p_big.id, due_date=date(2027, 5, 11), amount=500_000),
            InstallmentSchedule(plan_id=p_big.id, due_date=date(2027, 6, 11), amount=500_000),
            InstallmentSchedule(plan_id=p_small.id, due_date=date(2027, 5, 11), amount=300_000),
            InstallmentSchedule(plan_id=p_small.id, due_date=date(2027, 6, 11), amount=300_000),
        ])

        # Target tabungan
        await sav_svc.create_goal(
            s, name="Kamera", target_amount=3_000_000, target_date=date(2027, 7, 30), account="BCA", now=payday_morning
        )
        # Budget + Gaji
        await m6.set_budget(s, category="Jajan", amount=500_000)
        await fin_svc.create_transactions(
            s,
            [fin_svc.TxnInput("income", 8_000_000, "BCA", None, "Salary", "Gaji Apr", None, payday_morning)],
            now=payday_morning,
        )
        await s.commit()

        # 1. Uji validator: jika LLM mengarang angka Rp99.999.999 yang tidak ada di data, fallback template dipakai!
        bad_llm = StubAdvisorLLM(
            "Kondisi cukup baik dengan saldo Rp99.999.999. "
            "Sisihkan Rp500.000 sekarang. Risiko tetap ada.\n\n"
            + advisor.DISCLAIMER
        )
        bot = FakeBot()
        await fin_jobs.payday_advisor_job(_job_ctx(s, bot, payday_morning, advisor_llm=bad_llm))
        assert bad_llm.calls == 1
        assert len(bot.sent) == 2  # card rencana gajian + card saran
        assert "Rencana gajian" in bot.sent[0]["text"]
        saran_text = bot.sent[1]["text"]
        assert "Rp99.999.999" not in saran_text  # angka karangan ditolak!
        assert "Cicilan Kecil" in saran_text  # snowball memilih sisa terkecil (600rb) lebih dulu!
        assert "Rp300.000/bln" in saran_text  # sebutkan cicilan bulanan yang bebas setelah lunas!
        assert "bukan nasihat dari penasihat keuangan berlisensi" in saran_text

        # /saran mengembalikan saran terakhir
        saran_cmd = await fin_cmd.cmd_saran(_cmd_ctx(s, payday_morning))
        assert saran_cmd.text == saran_text
        assert any("Terapkan alokasi" in lbl for row in saran_cmd.buttons for lbl, _ in row)

        # 2. Tekan "Terapkan alokasi" -> belum mengubah alokasi sebelum konfirmasi!
        note = await advisor.latest_advisor_note(s)
        assert note is not None
        goals_before = await sav_svc.list_goals(s, payday_morning)
        assert goals_before[0].allocated == 0

        cb_res = await fin_cmd.on_callback(
            CallbackContext(s, payday_morning, ["advok", str(note.id)], chat_id=42)
        )
        assert cb_res.send is not None and "Terapkan saran alokasi" in cb_res.send.text
        goals_mid = await sav_svc.list_goals(s, payday_morning)
        assert goals_mid[0].allocated == 0  # belum berubah sebelum dikonfirmasi!

        # Konfirmasi via confirmations_service (cfm:ok:<pending_id>)
        ok_data = cb_res.send.buttons[0][0][1]  # cfm:ok:<hex>
        cfm_res = await confirmations_service.on_callback(
            CallbackContext(s, payday_morning, ok_data.split(":")[1:], chat_id=42)
        )
        assert cfm_res.edit is not None and "Alokasi diterapkan" in cfm_res.edit.text
        goals_after = await sav_svc.list_goals(s, payday_morning)
        assert goals_after[0].allocated > 0  # sekarang alokasi benar-benar bertambah!

    # 3. API dashboard /api/finance/goals & /api/finance/advisor
    app = _make_app(seeded_pg)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://assistant.alxtim.my.id"
    ) as client:
        await _login_client(client)
        g_api = await client.get("/api/finance/goals")
        assert g_api.status_code == 200 and len(g_api.json()["items"]) == 1
        a_api = await client.get("/api/finance/advisor")
        assert a_api.status_code == 200 and len(a_api.json()["items"]) == 1
