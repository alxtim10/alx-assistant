"""Job terjadwal modul Calendar: agenda pagi 07:30 WIB & sinkronisasi cicilan harian."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import select

from app.core.contracts import JobContext
from app.modules.calendar import render
from app.modules.calendar import service as svc
from app.modules.calendar.client import CalendarAuthError, CalendarNotConnectedError
from app.modules.finance import service as fin_svc
from app.modules.finance.fmt import TZ, d_mon_year, rupiah
from app.modules.finance.models import Account, InstallmentPlan, InstallmentSchedule
from app.modules.reminders.models import Reminder

log = logging.getLogger(__name__)


async def morning_agenda_job(ctx: JobContext) -> None:
    """Agenda pagi 07:30 WIB: satu pesan gabungan berisi:
    - penanda Hari ini gajian (jika hari gajian efektif)
    - event Google Calendar hari ini
    - cicilan jatuh tempo hari ini
    - reminder hari ini
    Bagian yang kosong dilewati; kalau semuanya kosong, jangan kirim pesan."""
    today = ctx.now.astimezone(TZ).date()
    start_dt = datetime(today.year, today.month, today.day, 0, 0, tzinfo=TZ)
    end_dt = start_dt + timedelta(days=1)

    sections: list[str] = []

    # 1. Penanda hari gajian efektif
    cal = await fin_svc.get_cycle_calendar(ctx.session)
    if cal.is_effective_payday(today):
        sections.append("💼 Hari ini gajian!")

    # 2. Event Google Calendar hari ini (jangan crash job lain kalau token revoked)
    try:
        events = await svc.list_events(
            ctx.session, ctx.settings, start_dt=start_dt, end_dt=end_dt, now=ctx.now
        )
        if events:
            sections.append("📅 Jadwal hari ini:\n" + "\n".join(render.event_line(e) for e in events))
    except CalendarNotConnectedError:
        pass
    except CalendarAuthError as exc:
        await ctx.session.commit()
        sections.append(f"⚠️ Google Calendar: {exc}")
    except Exception:  # noqa: BLE001
        log.warning("morning_agenda: gagal membaca Google Calendar", exc_info=True)

    # 3. Cicilan jatuh tempo hari ini
    bills = (
        await ctx.session.execute(
            select(InstallmentSchedule, InstallmentPlan, Account.name)
            .join(InstallmentPlan, InstallmentPlan.id == InstallmentSchedule.plan_id)
            .join(Account, Account.id == InstallmentPlan.account_id)
            .where(
                InstallmentPlan.status == "active",
                InstallmentSchedule.paid_txn_id.is_(None),
                InstallmentSchedule.due_date == today,
            )
            .order_by(InstallmentPlan.id)
        )
    ).all()
    if bills:
        bill_lines = [
            f"• {plan.description} ({acc_name}) — {rupiah(sched.amount)}"
            for sched, plan, acc_name in bills
        ]
        sections.append("💳 Cicilan jatuh tempo hari ini:\n" + "\n".join(bill_lines))

    # 4. Reminder hari ini
    reminders = list(
        (
            await ctx.session.scalars(
                select(Reminder)
                .where(
                    Reminder.deleted_at.is_(None),
                    Reminder.status == "active",
                    Reminder.next_run_at.is_not(None),
                    Reminder.next_run_at >= start_dt,
                    Reminder.next_run_at < end_dt,
                )
                .order_by(Reminder.next_run_at)
            )
        ).all()
    )
    if reminders:
        rem_lines = [
            f"• {r.next_run_at.astimezone(TZ):%H:%M}  {r.title}"
            for r in reminders
            if r.next_run_at is not None
        ]
        sections.append("⏰ Reminder hari ini:\n" + "\n".join(rem_lines))

    if not sections:
        return

    header = f"☀️ Agenda Pagi — {render.DAYS_ID[today.weekday()]}, {d_mon_year(today)}"
    await ctx.bot.send_message(chat_id=ctx.chat_id, text=header + "\n\n" + "\n\n".join(sections))


async def sync_installments_job(ctx: JobContext) -> None:
    """Sinkronisasi cicilan -> Google Calendar secara idempoten (aman jika belum terhubung/revoked)."""
    try:
        await svc.sync_installment_events(ctx.session, ctx.settings, now=ctx.now)
        await ctx.session.commit()
    except Exception:  # noqa: BLE001
        await ctx.session.rollback()
        log.warning("sync_installments_job gagal", exc_info=True)
