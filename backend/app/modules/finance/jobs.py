"""Job terjadwal modul Finance: recap malam, reminder cicilan H-3/Hari-H, rekonsiliasi mingguan, valuasi harian."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import httpx
from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.core.audit.models import AuditLog
from app.core.contracts import JobContext
from app.modules.finance import advisor
from app.modules.finance import m6
from app.modules.finance import render
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ, d_mon_year, rupiah
from app.modules.finance.models import Account, Holding, InstallmentPlan, InstallmentSchedule

log = logging.getLogger(__name__)

INDODAX_URL = "https://indodax.com/api/ticker/btcidr"
COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=idr"

PriceFetcher = Callable[[], Awaitable[tuple[int, str]]]


async def fetch_btc_idr_price(client: httpx.AsyncClient | None = None) -> tuple[int, str]:
    """Ambil harga BTC/IDR: Indodax dulu, fallback ke CoinGecko."""
    own_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=10.0)
    try:
        err_indodax = ""
        try:
            r = await client.get(INDODAX_URL)
            r.raise_for_status()
            price = int(round(float(r.json()["ticker"]["last"])))
            if price > 0:
                return price, "Indodax"
            err_indodax = "harga tidak valid"
        except Exception as exc:  # noqa: BLE001
            err_indodax = str(exc)
            log.warning("Indodax gagal (%s), coba CoinGecko", exc)

        try:
            r = await client.get(COINGECKO_URL)
            r.raise_for_status()
            price = int(round(float(r.json()["bitcoin"]["idr"])))
            if price > 0:
                return price, "CoinGecko"
            raise ValueError("harga tidak valid")
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Indodax: {err_indodax}; CoinGecko: {exc}") from exc
    finally:
        if own_client:
            await client.aclose()


async def daily_recap_job(ctx: JobContext) -> None:
    """Recap malam pukul 22:00 WIB."""
    exp = await svc.summarize(
        ctx.session, "today", ctx.now, type="expense", group_by="parent_category"
    )
    inc = await svc.summarize(ctx.session, "today", ctx.now, type="income")
    today_label = d_mon_year(ctx.now.astimezone(TZ).date())
    lines = [
        f"🌙 Recap hari ini ({today_label})",
        f"Pengeluaran: {rupiah(exp.total)} ({exp.count} transaksi)",
    ]
    lines += [f"• {g.name}  {rupiah(g.total)}  ({g.count})" for g in exp.groups]
    if inc.count:
        lines.append(f"\nPemasukan: {rupiah(inc.total)} ({inc.count} transaksi)")
    budgets = await m6.budget_statuses(ctx.session, ctx.now)
    if budgets:
        lines.append("")
        lines.append(render.budgets_text(budgets, heading="🎯 Sisa budget siklus ini"))
    lines.append("\nAda pengeluaran hari ini yang belum dicatat?")
    await ctx.bot.send_message(chat_id=ctx.chat_id, text="\n".join(lines))


async def installment_reminders_job(ctx: JobContext) -> None:
    """Reminder jatuh tempo cicilan H-3 dan Hari-H pukul 09:00 WIB."""
    today = ctx.now.astimezone(TZ).date()
    h3 = today + timedelta(days=3)
    stmt = (
        select(InstallmentSchedule, InstallmentPlan, Account)
        .join(InstallmentPlan, InstallmentPlan.id == InstallmentSchedule.plan_id)
        .join(Account, Account.id == InstallmentPlan.account_id)
        .where(
            InstallmentPlan.status == "active",
            InstallmentSchedule.paid_txn_id.is_(None),
            InstallmentSchedule.due_date.in_((today, h3)),
        )
        .order_by(InstallmentSchedule.due_date, InstallmentPlan.id)
    )
    rows = (await ctx.session.execute(stmt)).all()
    if not rows:
        return

    accounts = await svc.load_accounts(ctx.session, active_only=False)
    by_id = {a.id: a for a in accounts}
    default_acc = next((a for a in accounts if a.is_default), None)

    lines = ["📅 Pengingat cicilan jatuh tempo:"]
    for sched, plan, acc in rows:
        tag = "HARI INI" if sched.due_date == today else "H-3"
        pay_acc = by_id.get(plan.pay_from_account_id) if plan.pay_from_account_id else default_acc
        if pay_acc is not None:
            bal = await svc.current_balance(ctx.session, pay_acc.id)
            status = "cukup" if bal >= sched.amount else f"kurang {rupiah(sched.amount - bal)}"
            pay_info = f"Saldo {pay_acc.name}: {rupiah(bal)} ({status})"
        else:
            pay_info = "Akun pembayar belum ditentukan"
        lines.append(
            f"• [{tag}] {plan.description} ({acc.name}) · {rupiah(sched.amount)}\n"
            f"  Jatuh tempo: {d_mon_year(sched.due_date)} · {pay_info}"
        )
    await ctx.bot.send_message(chat_id=ctx.chat_id, text="\n".join(lines))


async def weekly_reconcile_job(ctx: JobContext) -> None:
    """Rekonsiliasi mingguan Minggu pukul 20:00 WIB."""
    rep = await svc.get_balances(ctx.session)
    if not rep.rows:
        return
    lines = ["⚖️ Rekonsiliasi mingguan\nCek apakah saldo catatan sudah sesuai saldo nyata:"]
    kb_rows: list[list[InlineKeyboardButton]] = []
    for r in rep.rows:
        lines.append(f"• {r.name}  {rupiah(r.balance)}")
        kb_rows.append(
            [
                InlineKeyboardButton(f"✅ {r.name} Cocok", callback_data=render.cb("rok", r.account_id)),
                InlineKeyboardButton(f"✏️ Update {r.name}", callback_data=render.cb("rupd", r.account_id)),
            ]
        )
    insights = await m6.compute_insights(ctx.session, ctx.now)
    if insights:
        lines.append("\n💡 Insight pengeluaran (vs rata-rata 3 siklus lalu):")
        for ins in insights[:5]:
            arrow = "⬆️" if ins.direction == "up" else "⬇️"
            sign = "+" if ins.pct_change > 0 else ""
            lines.append(
                f"{arrow} {ins.category}: {sign}{ins.pct_change}% "
                f"({rupiah(ins.current)} vs rata-rata {rupiah(ins.avg_prev_3)})"
            )
    await ctx.bot.send_message(
        chat_id=ctx.chat_id,
        text="\n".join(lines),
        reply_markup=InlineKeyboardMarkup(kb_rows),
    )


async def daily_valuation_job(
    ctx: JobContext, *, price_fetcher: PriceFetcher | None = None
) -> None:
    """Valuasi harian pukul 07:00 WIB untuk akun dengan holdings (mis. Tokocrypto)."""
    rows = await svc.list_holdings(ctx.session)
    if not rows:
        return

    by_acc: dict[int, tuple[Account, list[Holding]]] = {}
    needs_btc = False
    for acc, h in rows:
        by_acc.setdefault(acc.id, (acc, []))[1].append(h)
        if h.asset == "BTC":
            needs_btc = True

    btc_price = 0
    source = ""
    if needs_btc:
        fetcher = price_fetcher or fetch_btc_idr_price
        try:
            btc_price, source = await fetcher()
        except Exception as exc:  # noqa: BLE001
            log.warning("Valuasi harian gagal ambil harga BTC/IDR: %s", exc)
            await ctx.bot.send_message(
                chat_id=ctx.chat_id,
                text=(
                    f"⚠️ Valuasi harian dilewati: gagal ambil harga BTC/IDR ({exc}). "
                    "Nilai terakhir tetap dipakai."
                ),
            )
            return

    for acc, holdings_list in by_acc.values():
        total_val = Decimal(0)
        for h in holdings_list:
            if h.asset == "IDR":
                total_val += h.quantity
            elif h.asset == "BTC":
                total_val += h.quantity * Decimal(btc_price)
        target = int(total_val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        desc = f"Valuasi harian ({source})" if source else "Valuasi harian"
        await svc.record_valuation(ctx.session, acc.id, target, now=ctx.now, description=desc)

    await ctx.session.commit()


async def recurring_daily_job(ctx: JobContext) -> None:
    """Job harian 08:00 WIB: jalankan recurring_rules yang jatuh tempo hari ini."""
    res = await m6.run_recurring_for_day(ctx.session, ctx.now)
    await ctx.session.commit()

    for rule, txn, acc_name, cat_name, alerts in res.created:
        batch_id = await ctx.session.scalar(
            select(AuditLog.batch_id)
            .where(
                AuditLog.entity == "transaction",
                AuditLog.entity_id == txn.id,
                AuditLog.action == "create",
            )
            .order_by(AuditLog.id.desc())
            .limit(1)
        )
        if batch_id is None:
            continue
        card = render.recurring_created_card(rule, txn, acc_name, cat_name, ctx.now, batch_id, alerts)
        kb = (
            InlineKeyboardMarkup(
                [[InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in row] for row in card.buttons]
            )
            if card.buttons
            else None
        )
        await ctx.bot.send_message(chat_id=ctx.chat_id, text=card.text, reply_markup=kb)

    for rule, acc_name, cat_name in res.ask_amount_rules:
        card = render.recurring_ask_card(rule, acc_name, cat_name)
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in row] for row in card.buttons]
        )
        await ctx.bot.send_message(chat_id=ctx.chat_id, text=card.text, reply_markup=kb)


async def payday_check_job(ctx: JobContext) -> None:
    """Pukul 12:00 WIB di hari gajian efektif: tanya jika gaji belum tercatat (rentang -3 hari s.d. hari H)."""
    cal = await svc.get_cycle_calendar(ctx.session)
    today = ctx.now.astimezone(TZ).date()
    if not cal.is_effective_payday(today):
        return
    if await m6.has_salary_in_cycle(ctx.session, ctx.now, cycle_start_override=today):
        return
    await ctx.bot.send_message(chat_id=ctx.chat_id, text="💼 Sudah gajian? Berapa?")


async def payday_advisor_job(ctx: JobContext) -> None:
    """Pukul 09:00 WIB:
    - Di hari gajian efektif: kirim rencana gajian + saran keuangan (idempoten per siklus).
    - Sehari setelah hari gajian efektif: jika belum ada gaji, kirim SATU pengingat lagi lalu berhenti."""
    cal = await svc.get_cycle_calendar(ctx.session)
    today = ctx.now.astimezone(TZ).date()
    yesterday = today - timedelta(days=1)

    if cal.is_effective_payday(today):
        plan_view = await m6.build_or_update_cycle_plan(
            ctx.session, ctx.now, cycle_start_override=today
        )
        adv_gen, is_new = await advisor.generate_advisor_note(
            ctx.session,
            ctx.now,
            llm=ctx.advisor_llm or ctx.llm,
            cycle_start_override=today,
        )
        await ctx.session.commit()
        if is_new:
            await ctx.bot.send_message(chat_id=ctx.chat_id, text=render.cycle_plan_text(plan_view))
            reply = advisor.advisor_reply(adv_gen.note)
            kb = (
                InlineKeyboardMarkup(
                    [[InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in row] for row in reply.buttons]
                )
                if reply.buttons
                else None
            )
            await ctx.bot.send_message(chat_id=ctx.chat_id, text=reply.text, reply_markup=kb)
    elif cal.is_effective_payday(yesterday):
        if await m6.has_salary_in_cycle(ctx.session, ctx.now, cycle_start_override=yesterday):
            return
        reminded = await svc.get_setting(ctx.session, "payday_reminded_cycle")
        if reminded == yesterday.isoformat():
            return
        await svc.set_setting(ctx.session, "payday_reminded_cycle", yesterday.isoformat())
        await ctx.session.commit()
        await ctx.bot.send_message(
            chat_id=ctx.chat_id,
            text="💼 Pengingat gajian: gaji siklus ini belum tercatat. Sudah gajian? Berapa?",
        )


async def cycle_end_report_job(ctx: JobContext) -> None:
    """Pukul 21:00 WIB malam sebelum hari gajian efektif: laporan akhir siklus + budget + insight."""
    cal = await svc.get_cycle_calendar(ctx.session)
    tomorrow = ctx.now.astimezone(TZ).date() + timedelta(days=1)
    if not cal.is_effective_payday(tomorrow):
        return
    rep = await m6.build_cycle_report(ctx.session, ctx.now, cycle_offset=0)
    text = render.report_text(rep, title="📊 Laporan akhir siklus", include_budgets=True)
    await ctx.bot.send_message(chat_id=ctx.chat_id, text=text)
