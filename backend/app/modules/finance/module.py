from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import JobSpec, Module
from app.modules.finance import service as svc
from app.modules.finance.api import router as finance_router
from app.modules.finance.commands import COMMANDS, HELP_LINES, on_callback
from app.modules.finance.jobs import (
    cycle_end_report_job,
    daily_recap_job,
    daily_valuation_job,
    installment_reminders_job,
    payday_advisor_job,
    payday_check_job,
    recurring_daily_job,
    weekly_reconcile_job,
)
from app.modules.finance.render import PREFIX
from app.modules.finance.tools import TOOLS

PROMPT_TEMPLATE = (Path(__file__).parent / "prompt.md").read_text(encoding="utf-8")


def _account_line(a) -> str:
    bits = [a.type]
    if a.aliases:
        bits.append("alias: " + "/".join(a.aliases))
    if a.is_default:
        bits.append("DEFAULT")
    if not a.track_balance:
        bits.append("saldo tidak dilacak")
    return f"{a.name} ({', '.join(bits)})"


async def build_prompt(session: AsyncSession) -> str:
    accounts = await svc.load_accounts(session)
    cats = await svc.load_categories(session)
    default = next((a.name for a in accounts if a.is_default), "(belum ada)")
    values = {
        "{default_account}": default,
        "{payday}": str(await svc.get_payday(session)),
        "{accounts}": "; ".join(_account_line(a) for a in accounts) or "(belum ada, jalankan seed)",
        "{categories_expense}": svc.category_listing(cats, "expense") or "(belum ada)",
        "{categories_income}": svc.category_listing(cats, "income") or "(belum ada)",
    }
    out = PROMPT_TEMPLATE
    for k, v in values.items():
        out = out.replace(k, v)
    return out


def build_module() -> Module:
    return Module(
        name="finance",
        prompt=PROMPT_TEMPLATE,
        tools=list(TOOLS),
        commands=dict(COMMANDS),
        jobs=[
            JobSpec("finance.daily_recap", "0 22 * * *", daily_recap_job),
            JobSpec("finance.installment_reminders", "0 9 * * *", installment_reminders_job),
            JobSpec("finance.weekly_reconcile", "0 20 * * 0", weekly_reconcile_job),
            JobSpec("finance.daily_valuation", "0 7 * * *", daily_valuation_job),
            JobSpec("finance.recurring_daily", "0 8 * * *", recurring_daily_job),
            JobSpec("finance.payday_advisor", "0 9 * * *", payday_advisor_job),
            JobSpec("finance.payday_check", "0 12 * * *", payday_check_job),
            JobSpec("finance.cycle_end_report", "0 21 * * *", cycle_end_report_job),
        ],
        api=finance_router,
        prompt_builder=build_prompt,
        callbacks={PREFIX: on_callback},
        help_lines=list(HELP_LINES),
    )
