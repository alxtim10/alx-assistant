"""Tools Finance untuk LLM. Argumen divalidasi Pydantic oleh loop; kesalahan bisnis
(FinanceError) dikembalikan ke LLM sebagai ToolResult(ok=False)."""
from __future__ import annotations

import functools
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.confirmations.service import register_executor
from app.core.contracts import PendingRequest, Reply, Tool, ToolContext, ToolResult
from app.modules.finance import advisor
from app.modules.finance import m6
from app.modules.finance import render
from app.modules.finance import savings as sav_svc
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ, rupiah
from app.modules.finance.periods import PERIOD_HELP, validate_period_spec


def _coerce_id(v: Any) -> Any:
    if isinstance(v, str):
        s = v.strip().lstrip("#")
        if s.lower() == "last":
            return "last"
        if s.isdigit():
            return int(s)
    return v


def _safe(fn):
    @functools.wraps(fn)
    async def wrapper(args, ctx: ToolContext) -> ToolResult:
        try:
            return await fn(args, ctx)
        except svc.FinanceError as exc:
            await ctx.session.rollback()
            return ToolResult(ok=False, message=str(exc))

    return wrapper


def _txn_data(t, n: render.Names) -> dict[str, Any]:
    return {
        "id": t.id, "type": t.type, "amount": t.amount, "account": n.acc(t.account_id),
        "to_account": n.acc(t.to_account_id) if t.to_account_id else None,
        "category": n.cat(t.category_id) or None, "description": t.description,
        "occurred_at": t.occurred_at.isoformat(),
    }  # fmt: skip


# --------------------------------------------------------------------------- args


class LogItem(BaseModel):
    type: Literal["expense", "income", "transfer"]
    amount: int = Field(gt=0, description="Rupiah, bilangan bulat (20k = 20000)")
    account: str | None = Field(None, description="Akun sumber; kosong = akun default")
    to_account: str | None = Field(None, description="Akun tujuan, hanya untuk transfer")
    category: str | None = Field(
        None, description="Wajib untuk expense/income, kosong untuk transfer. Nama kategori persis."
    )
    description: str | None = Field(None, description="Deskripsi singkat, mis. 'Nasi goreng'")
    merchant: str | None = None
    occurred_at: datetime | None = Field(
        None, description="ISO 8601 dengan zona (+07:00). Kosong = sekarang."
    )


class LogTransactionsArgs(BaseModel):
    items: list[LogItem] = Field(min_length=1, max_length=20)


class EditFields(BaseModel):
    amount: int | None = Field(None, gt=0)
    account: str | None = None
    to_account: str | None = None
    category: str | None = None
    description: str | None = None
    merchant: str | None = None
    occurred_at: datetime | None = None


class EditTransactionArgs(BaseModel):
    target: int | Literal["last"] = Field(
        description="'last' = transaksi terakhir, atau ID angka (mis. dari #412 di card)"
    )
    fields: EditFields

    _t = field_validator("target", mode="before")(_coerce_id)


class _PeriodMixin(BaseModel):
    period: str = Field(
        "this_cycle",
        description=(
            f"{PERIOD_HELP}. 'bulan ini'/'bulan lalu' tanpa nama bulan = siklus gajian "
            "(this_cycle/last_cycle). Nama bulan (mis. 'November') = month:YYYY-MM."
        ),
    )

    @field_validator("period")
    @classmethod
    def _period(cls, v: str) -> str:
        return validate_period_spec(v)


class DeleteFilter(_PeriodMixin):
    type: Literal["expense", "income", "transfer", "adjustment"] | None = None
    category: str | None = None
    account: str | None = None
    query: str | None = Field(None, description="Cari di deskripsi/merchant")


class DeleteTransactionsArgs(BaseModel):
    target: int | Literal["last"] | list[int | Literal["last"]] | None = Field(
        None,
        description="'last' atau ID transaksi (boleh daftar ID). Pakai salah satu: target atau filter.",
    )
    filter: DeleteFilter | None = Field(
        None,
        description="Filter hapus massal (butuh konfirmasi tombol). Pakai salah satu: target atau filter.",
    )

    @field_validator("target", mode="before")
    @classmethod
    def _coerce(cls, v: Any) -> Any:
        if isinstance(v, list):
            return [_coerce_id(x) for x in v]
        return _coerce_id(v)

    @model_validator(mode="after")
    def _one_of(self) -> DeleteTransactionsArgs:
        if (self.target is None) == (self.filter is None):
            raise ValueError("isi SALAH SATU: target atau filter")
        return self


class SetBalanceArgs(BaseModel):
    account: str
    actual_balance: int = Field(description="Saldo sebenarnya sekarang, rupiah (boleh negatif)")


class GetBalancesArgs(BaseModel):
    account: str | None = None


class SummarizeArgs(_PeriodMixin):
    type: Literal["expense", "income"] = "expense"
    category: str | None = None
    account: str | None = None
    group_by: Literal["parent_category", "category", "account", "day", "merchant"] = "parent_category"


class ListTransactionsArgs(_PeriodMixin):
    type: Literal["expense", "income", "transfer", "adjustment"] | None = None
    category: str | None = None
    account: str | None = None
    query: str | None = Field(None, description="Cari di deskripsi/merchant")
    limit: int = Field(20, ge=1, le=50)


class ListInstallmentsArgs(BaseModel):
    account: str | None = None


class SetHoldingArgs(BaseModel):
    account: str = Field(description="Akun investasi, mis. Tokocrypto")
    asset: str = Field(description="Kode aset, mis. BTC atau IDR")
    quantity: Decimal = Field(ge=0, description="Jumlah aset saat ini")


# --------------------------------------------------------------------------- handlers


@_safe
async def log_transactions(args: LogTransactionsArgs, ctx: ToolContext) -> ToolResult:
    items = [svc.TxnInput(**i.model_dump()) for i in args.items]
    batch = await svc.create_transactions(
        ctx.session, items, now=ctx.now, source=ctx.source, message_id=ctx.message_id
    )
    alerts = await m6.check_budget_alerts(ctx.session, ctx.now, batch.txns)
    plan_view = None
    salary_cycle: date | None = None
    cal = await svc.get_cycle_calendar(ctx.session)
    for t in batch.txns:
        if await m6.is_salary_txn(ctx.session, t):
            salary_cycle = cal.salary_target_cycle_start(t.occurred_at.astimezone(TZ).date())
            plan_view = await m6.build_or_update_cycle_plan(
                ctx.session, ctx.now, cycle_start_override=salary_cycle
            )
            break

    extra_cards: list[Reply] = []
    if plan_view is not None:
        adv_gen, is_new = await advisor.generate_advisor_note(
            ctx.session,
            ctx.now,
            llm=ctx.advisor_llm,
            cycle_start_override=salary_cycle,
        )
        if is_new:
            extra_cards.append(advisor.advisor_reply(adv_gen.note))

    await ctx.session.commit()
    names = await render.load_names(ctx.session)
    card = render.created_card(batch, names, ctx.now)
    extra_blocks: list[str] = []
    if alerts:
        extra_blocks.append("\n".join(alerts))
    if plan_view is not None:
        extra_blocks.append(render.cycle_plan_text(plan_view))
    if extra_blocks:
        card = Reply(card.text + "\n\n" + "\n\n".join(extra_blocks), card.buttons)
    return ToolResult(
        ok=True, terminal=True, card=card, extra_cards=extra_cards, message=card.text,
        data={
            "transactions": [_txn_data(t, names) for t in batch.txns],
            "budget_alerts": alerts,
            "cycle_plan_triggered": plan_view is not None,
            "advisor_triggered": bool(extra_cards),
        },
    )  # fmt: skip


@_safe
async def edit_transaction(args: EditTransactionArgs, ctx: ToolContext) -> ToolResult:
    fields = args.fields.model_dump(exclude_none=True)
    t, before, batch_id = await svc.edit_transaction(
        ctx.session, args.target, fields, now=ctx.now, source=ctx.source
    )
    await ctx.session.commit()
    names = await render.load_names(ctx.session)
    card = render.edited_card(t, before, batch_id, names, ctx.now)
    return ToolResult(
        ok=True, terminal=True, card=card, message=card.text,
        data={"transaction": _txn_data(t, names)},
    )  # fmt: skip


@_safe
async def delete_transactions(args: DeleteTransactionsArgs, ctx: ToolContext) -> ToolResult:
    if args.filter is not None:
        f = args.filter
        preview = await svc.preview_bulk_delete(
            ctx.session, f.period, ctx.now,
            category=f.category, account=f.account, type=f.type, text_query=f.query,
        )  # fmt: skip
        if not preview.txns:
            return ToolResult(ok=False, message="tidak ada transaksi yang cocok dengan filter")
        text = render.bulk_delete_preview_text(preview)
        return ToolResult(
            ok=True,
            terminal=True,
            message=text,
            data={"count": len(preview.txns), "total": preview.total},
            pending=PendingRequest(
                module="finance",
                action="finance.bulk_delete",
                payload={"txn_ids": [t.id for t in preview.txns]},
                preview=text,
                confirm_label=f"Hapus {len(preview.txns)}",
            ),
        )
    assert args.target is not None
    targets = args.target if isinstance(args.target, list) else [args.target]
    txns, batch_id = await svc.delete_transactions(
        ctx.session, targets, now=ctx.now, source=ctx.source
    )
    await ctx.session.commit()
    names = await render.load_names(ctx.session)
    card = render.deleted_card(txns, batch_id, names)
    return ToolResult(
        ok=True, terminal=True, card=card, message=card.text,
        data={"deleted": [t.id for t in txns]},
    )  # fmt: skip


async def _exec_bulk_delete(session, payload: dict[str, Any], now: datetime) -> Reply:
    ids = [int(i) for i in payload.get("txn_ids", [])]
    active_ids: list[int] = []
    for tid in ids:
        t = await session.get(svc.Transaction, tid)
        if t is not None and t.deleted_at is None:
            active_ids.append(tid)
    if not active_ids:
        return Reply("Tidak ada transaksi aktif yang tersisa untuk dihapus.")
    txns, batch_id = await svc.delete_transactions(session, active_ids, now=now, source="telegram")
    names = await render.load_names(session)
    return render.deleted_card(txns, batch_id, names)


register_executor("finance.bulk_delete", _exec_bulk_delete)


@_safe
async def set_balance(args: SetBalanceArgs, ctx: ToolContext) -> ToolResult:
    acc, old, new, txn, batch_id = await svc.set_balance(
        ctx.session, args.account, args.actual_balance, now=ctx.now, source=ctx.source,
        message_id=ctx.message_id,
    )  # fmt: skip
    await ctx.session.commit()
    card = render.balance_adjust_card(acc, old, new, txn, batch_id)
    return ToolResult(
        ok=True, terminal=True, card=card, message=card.text,
        data={"account": acc.name, "old": old, "new": new, "adjustment_id": txn.id if txn else None},
    )  # fmt: skip


@_safe
async def get_balances(args: GetBalancesArgs, ctx: ToolContext) -> ToolResult:
    rep = await svc.get_balances(ctx.session, args.account)
    earmarks = await sav_svc.account_earmarks(ctx.session)
    return ToolResult(
        ok=True,
        message=render.balance_text(rep, earmarks),
        data={
            "accounts": [
                {
                    "name": r.name,
                    "type": r.type,
                    "balance": r.balance,
                    "allocated": earmarks.get(r.account_id, 0),
                    "free_balance": r.balance - earmarks.get(r.account_id, 0),
                }
                for r in rep.rows
            ],
            "assets": rep.assets, "debt": rep.debt, "net_worth": rep.net_worth,
        },
    )  # fmt: skip


@_safe
async def summarize(args: SummarizeArgs, ctx: ToolContext) -> ToolResult:
    s = await svc.summarize(
        ctx.session, args.period, ctx.now, type=args.type, category=args.category,
        account=args.account, group_by=args.group_by,
    )  # fmt: skip
    return ToolResult(
        ok=True,
        message=render.summary_text(s),
        data={
            "period": s.period.label, "type": s.type, "total": s.total, "count": s.count,
            "groups": [{"name": g.name, "total": g.total, "count": g.count} for g in s.groups],
        },
    )  # fmt: skip


@_safe
async def list_transactions(args: ListTransactionsArgs, ctx: ToolContext) -> ToolResult:
    period, rows = await svc.list_transactions(
        ctx.session, args.period, ctx.now, type=args.type, category=args.category,
        account=args.account, text_query=args.query, limit=args.limit,
    )  # fmt: skip
    names = await render.load_names(ctx.session)
    return ToolResult(
        ok=True,
        message=f"{period.label}\n" + "\n".join(render.txn_row(t, names) for t in rows),
        data={"period": period.label, "transactions": [_txn_data(t, names) for t in rows]},
    )


@_safe
async def list_installments(args: ListInstallmentsArgs, ctx: ToolContext) -> ToolResult:
    views = await svc.list_installments(ctx.session, args.account)
    return ToolResult(
        ok=True,
        message=render.installments_text(views),
        data={
            "plans": [
                {
                    "description": v.plan.description, "account": v.account_name,
                    "monthly_amount": v.uniform_amount, "remaining_count": v.remaining_count,
                    "remaining_total": v.remaining_total,
                    "last_due": v.last_due.isoformat() if v.last_due else None,
                }
                for v in views
            ],
            "projection": [
                {"month": d.strftime("%Y-%m"), "total": amt}
                for d, amt in svc.installment_projection(views)
            ],
        },
    )  # fmt: skip


@_safe
async def set_holding(args: SetHoldingArgs, ctx: ToolContext) -> ToolResult:
    acc, h = await svc.set_holding(
        ctx.session, args.account, args.asset, args.quantity, now=ctx.now, source=ctx.source
    )
    await ctx.session.commit()
    qty_str = format(h.quantity.normalize(), "f") if h.quantity != 0 else "0"
    card = Reply(f"🪙 Holding diperbarui: {acc.name} · {h.asset} = {qty_str}")
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"account": acc.name, "asset": h.asset, "quantity": qty_str},
    )


# --------------------------------------------------------------------------- M6 tools


class CreateInstallmentArgs(BaseModel):
    description: str = Field(min_length=1, max_length=128, description="Nama barang/keperluan, mis. 'Sepatu'")
    principal: int = Field(gt=0, description="Total harga pokok barang (rupiah bulat), mis. 900000")
    account: str = Field(description="Akun cicilan/paylater, mis. 'SPayLater', 'SPinjam', 'Indodana'")
    tenor_months: int = Field(ge=1, le=120, description="Jumlah cicilan dalam bulan, mis. 3")
    monthly_fee: int = Field(0, ge=0, description="Bunga/biaya tambahan per bulan (rupiah), default 0")
    category: str | None = Field(None, description="Kategori belanja (mis. 'Shopping'); otomatis ditebak jika kosong")
    first_due_date: date | None = Field(None, description="Tanggal jatuh tempo pertama (YYYY-MM-DD) jika disebut user")
    pay_from_account: str | None = Field(None, description="Akun pembayar cicilan opsional")


class SetBudgetArgs(BaseModel):
    category: str = Field(description="Nama kategori pengeluaran (boleh kategori induk, mis. 'Jajan' atau 'Food')")
    amount: int = Field(gt=0, description="Batas budget per siklus gajian (rupiah bulat)")


class ListBudgetsArgs(BaseModel):
    pass


class DeleteBudgetArgs(BaseModel):
    category: str = Field(description="Nama kategori atau ID budget yang akan dihapus")


class CreateRecurringRuleArgs(BaseModel):
    description: str = Field(min_length=1, max_length=160, description="Deskripsi, mis. 'Netflix' atau 'Listrik mobil'")
    day_of_month: int = Field(ge=1, le=31, description="Tanggal jatuh tempo tiap bulan (1-31)")
    account: str | None = Field(None, description="Akun pembayaran, mis. 'Credit Card' atau default")
    category: str | None = Field(None, description="Kategori pengeluaran, mis. 'Subscriptions' atau 'Bills'")
    amount: int | None = Field(None, gt=0, description="Nominal tetap (rupiah); kosong jika nominal berubah-ubah")
    merchant: str | None = Field(None, description="Nama merchant opsional")
    ask_amount: bool = Field(False, description="True jika nominal berubah-ubah dan bot harus tanya tiap bulan")


class ListRecurringRulesArgs(BaseModel):
    pass


class DeleteRecurringRuleArgs(BaseModel):
    rule_id: int = Field(gt=0, description="ID aturan transaksi berulang")


@_safe
async def create_installment_tool(args: CreateInstallmentArgs, ctx: ToolContext) -> ToolResult:
    res = await m6.create_installment(
        ctx.session,
        description=args.description,
        principal=args.principal,
        account=args.account,
        tenor_months=args.tenor_months,
        monthly_fee=args.monthly_fee,
        category=args.category,
        first_due_date=args.first_due_date,
        pay_from_account=args.pay_from_account,
        now=ctx.now,
        source=ctx.source,
        message_id=ctx.message_id,
    )
    if res.needs_due_date:
        return ToolResult(
            ok=False,
            message=(
                f"Akun {res.account_name} belum punya aturan tanggal jatuh tempo. "
                "Tanyakan ke pengguna tanggal jatuh tempo cicilan pertamanya (YYYY-MM-DD)."
            ),
            data={"needs_due_date": True, "account": res.account_name},
        )
    await ctx.session.commit()
    card = render.installment_created_card(res)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={
            "plan_id": res.plan.id if res.plan else None,
            "expense_txn_id": res.expense_txn.id if res.expense_txn else None,
            "principal": res.principal,
            "tenor_months": res.tenor_months,
            "monthly_amount": res.monthly_amount,
            "monthly_fee": res.monthly_fee,
        },
    )


@_safe
async def set_budget_tool(args: SetBudgetArgs, ctx: ToolContext) -> ToolResult:
    b, cat_name = await m6.set_budget(
        ctx.session, category=args.category, amount=args.amount, source=ctx.source
    )
    await ctx.session.commit()
    text = f"🎯 Budget {cat_name} ditetapkan {rupiah(b.amount)} per siklus gajian."
    return ToolResult(
        ok=True,
        terminal=True,
        card=Reply(text),
        message=text,
        data={"id": b.id, "category": cat_name, "amount": b.amount},
    )


@_safe
async def list_budgets_tool(args: ListBudgetsArgs, ctx: ToolContext) -> ToolResult:
    statuses = await m6.budget_statuses(ctx.session, ctx.now)
    text = render.budgets_text(statuses)
    return ToolResult(
        ok=True,
        message=text,
        data={
            "budgets": [
                {
                    "id": s.id,
                    "category": s.category_name,
                    "limit": s.limit,
                    "spent": s.spent,
                    "remaining": s.remaining,
                    "pct": s.pct,
                }
                for s in statuses
            ]
        },
    )


@_safe
async def delete_budget_tool(args: DeleteBudgetArgs, ctx: ToolContext) -> ToolResult:
    cat_name = await m6.delete_budget(
        ctx.session, category_or_id=args.category, source=ctx.source
    )
    await ctx.session.commit()
    text = f"🗑 Budget {cat_name} dihapus."
    return ToolResult(ok=True, terminal=True, card=Reply(text), message=text)


@_safe
async def create_recurring_rule_tool(args: CreateRecurringRuleArgs, ctx: ToolContext) -> ToolResult:
    rule, acc_name, cat_name = await m6.create_recurring_rule(
        ctx.session,
        description=args.description,
        day_of_month=args.day_of_month,
        account=args.account,
        category=args.category,
        amount=args.amount,
        merchant=args.merchant,
        ask_amount=args.ask_amount,
        source=ctx.source,
    )
    await ctx.session.commit()
    nom = "tanya nominal tiap bulan" if rule.ask_amount or rule.amount is None else rupiah(rule.amount)
    text = (
        f"🔄 Transaksi berulang disimpan (#{rule.id})\n"
        f"{rule.description} · {nom}\n"
        f"Tiap tanggal {rule.day_of_month} · {cat_name} · {acc_name}"
    )
    return ToolResult(
        ok=True,
        terminal=True,
        card=Reply(text),
        message=text,
        data={"id": rule.id, "description": rule.description, "day_of_month": rule.day_of_month},
    )


@_safe
async def list_recurring_rules_tool(args: ListRecurringRulesArgs, ctx: ToolContext) -> ToolResult:
    rules = await m6.list_recurring_rules(ctx.session)
    if not rules:
        return ToolResult(ok=True, message="Belum ada transaksi berulang aktif.", data={"rules": []})
    lines = ["🔄 Transaksi berulang aktif:"]
    for r in rules:
        nom = "tanya nominal" if r["ask_amount"] or r["amount"] is None else rupiah(r["amount"])
        lines.append(
            f"• #{r['id']} {r['description']} · {nom} · tgl {r['day_of_month']} ({r['account_name']})"
        )
    return ToolResult(ok=True, message="\n".join(lines), data={"rules": rules})


@_safe
async def delete_recurring_rule_tool(args: DeleteRecurringRuleArgs, ctx: ToolContext) -> ToolResult:
    desc = await m6.delete_recurring_rule(ctx.session, rule_id=args.rule_id, source=ctx.source)
    await ctx.session.commit()
    text = f"🗑 Transaksi berulang '{desc}' dinonaktifkan."
    return ToolResult(ok=True, terminal=True, card=Reply(text), message=text)


# --------------------------------------------------------------------------- M6.5 savings goals


class CreateGoalArgs(BaseModel):
    name: str = Field(min_length=1, max_length=120, description="Nama target tabungan, mis. 'Laptop'")
    target_amount: int = Field(gt=0, description="Nominal target dalam rupiah bulat")
    target_date: date = Field(description="Tanggal tenggat target (YYYY-MM-DD)")
    account: str | None = Field(None, description="Akun tempat dana disisihkan, mis. 'Seabank'")


class AllocateToGoalArgs(BaseModel):
    goal: str | int = Field(description="Nama atau ID target tabungan")
    amount: int = Field(gt=0, description="Nominal yang disisihkan (rupiah bulat)")
    note: str | None = None


class WithdrawFromGoalArgs(BaseModel):
    goal: str | int = Field(description="Nama atau ID target tabungan")
    amount: int = Field(gt=0, description="Nominal yang dipakai/diambil (rupiah bulat)")
    note: str | None = None


class ListGoalsArgs(BaseModel):
    pass


@_safe
async def create_goal_tool(args: CreateGoalArgs, ctx: ToolContext) -> ToolResult:
    goal, acc, cycles_rem, suggested = await sav_svc.create_goal(
        ctx.session,
        name=args.name,
        target_amount=args.target_amount,
        target_date=args.target_date,
        account=args.account,
        now=ctx.now,
        source=ctx.source,
    )
    await ctx.session.commit()
    card = render.goal_created_card(goal, acc.name, cycles_rem, suggested)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={
            "id": goal.id,
            "name": goal.name,
            "account": acc.name,
            "target_amount": goal.target_amount,
            "suggested_per_cycle": suggested,
        },
    )


@_safe
async def allocate_to_goal_tool(args: AllocateToGoalArgs, ctx: ToolContext) -> ToolResult:
    goal, alloc, acc, new_total, achieved_now = await sav_svc.allocate_to_goal(
        ctx.session,
        goal=args.goal,
        amount=args.amount,
        note=args.note,
        now=ctx.now,
        source=ctx.source,
    )
    await ctx.session.commit()
    card = render.goal_allocated_card(goal, alloc, acc.name, new_total, achieved_now)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={
            "goal_id": goal.id,
            "allocation_id": alloc.id,
            "allocated": new_total,
            "target_amount": goal.target_amount,
            "achieved": achieved_now,
        },
    )


@_safe
async def withdraw_from_goal_tool(args: WithdrawFromGoalArgs, ctx: ToolContext) -> ToolResult:
    goal, alloc, acc, new_total = await sav_svc.withdraw_from_goal(
        ctx.session,
        goal=args.goal,
        amount=args.amount,
        note=args.note,
        now=ctx.now,
        source=ctx.source,
    )
    await ctx.session.commit()
    card = render.goal_withdrawn_card(goal, alloc, acc.name, new_total)
    return ToolResult(
        ok=True,
        terminal=True,
        card=card,
        message=card.text,
        data={"goal_id": goal.id, "allocation_id": alloc.id, "allocated": new_total},
    )


@_safe
async def list_goals_tool(args: ListGoalsArgs, ctx: ToolContext) -> ToolResult:
    views = await sav_svc.list_goals(ctx.session, ctx.now)
    text = render.goals_text(views)
    return ToolResult(
        ok=True,
        message=text,
        data={
            "goals": [
                {
                    "id": v.id,
                    "name": v.name,
                    "account": v.account_name,
                    "target_amount": v.target_amount,
                    "allocated": v.allocated,
                    "remaining": v.remaining,
                    "pct": v.pct,
                    "suggested_per_cycle": v.suggested_per_cycle,
                    "estimated": v.estimated_label,
                }
                for v in views
            ]
        },
    )


TOOLS: list[Tool] = [
    Tool(
        "log_transactions",
        "Catat satu atau banyak transaksi sekaligus (expense/income/transfer). Pesan dengan "
        "beberapa item = SATU panggilan. Hasilnya langsung dikirim ke pengguna sebagai card.",
        LogTransactionsArgs, log_transactions,
    ),
    Tool(
        "edit_transaction",
        "Ubah transaksi: target 'last' (koreksi 'eh salah, 25k') atau ID dari card (#412).",
        EditTransactionArgs, edit_transaction,
    ),
    Tool(
        "delete_transactions",
        "Hapus (soft delete, bisa di-undo) transaksi: target 'last'/ID (langsung), atau filter "
        "(periode/kategori/akun/query) untuk hapus massal dengan preview & konfirmasi tombol.",
        DeleteTransactionsArgs, delete_transactions,
    ),
    Tool(
        "set_balance",
        "Rekonsiliasi: saldo sebenarnya sebuah akun; membuat adjustment sebesar selisihnya.",
        SetBalanceArgs, set_balance,
    ),
    Tool(
        "get_balances",
        "Saldo per akun, total utang, dan net worth (kartu kredit tidak termasuk).",
        GetBalancesArgs, get_balances,
    ),
    Tool(
        "summarize",
        "Total pengeluaran/pemasukan per periode, opsional per kategori/akun, dikelompokkan.",
        SummarizeArgs, summarize,
    ),
    Tool(
        "list_transactions",
        "Daftar transaksi pada suatu periode, dengan filter opsional.",
        ListTransactionsArgs, list_transactions,
    ),
    Tool(
        "list_installments",
        "Daftar cicilan aktif: nominal, sisa kali, total sisa, tanggal lunas, proyeksi per bulan.",
        ListInstallmentsArgs, list_installments,
    ),
    Tool(
        "set_holding",
        "Perbarui jumlah aset di akun investasi (mis. BTC atau IDR di Tokocrypto).",
        SetHoldingArgs, set_holding,
    ),
    Tool(
        "create_installment",
        "Catat pembelian cicilan baru (mis. 'beli sepatu 900k pake spaylater 3x bunga 15rb'): "
        "membuat expense pokok + installment_plan + jadwal otomatis.",
        CreateInstallmentArgs, create_installment_tool,
    ),
    Tool(
        "set_budget",
        "Tetapkan atau ubah budget pengeluaran per siklus gajian untuk sebuah kategori (boleh induk).",
        SetBudgetArgs, set_budget_tool,
    ),
    Tool(
        "list_budgets",
        "Daftar budget aktif beserta realisasi dan sisa di siklus gajian berjalan.",
        ListBudgetsArgs, list_budgets_tool,
    ),
    Tool(
        "delete_budget",
        "Hapus / nonaktifkan budget untuk kategori tertentu.",
        DeleteBudgetArgs, delete_budget_tool,
    ),
    Tool(
        "create_recurring_rule",
        "Buat aturan transaksi berulang bulanan (mis. 'netflix 186rb tiap tanggal 5 pake cc').",
        CreateRecurringRuleArgs, create_recurring_rule_tool,
    ),
    Tool(
        "list_recurring_rules",
        "Daftar aturan transaksi berulang yang aktif.",
        ListRecurringRulesArgs, list_recurring_rules_tool,
    ),
    Tool(
        "delete_recurring_rule",
        "Nonaktifkan aturan transaksi berulang berdasarkan ID.",
        DeleteRecurringRuleArgs, delete_recurring_rule_tool,
    ),
    Tool(
        "create_goal",
        "Buat target tabungan virtual di akun tertentu (mis. 'nabung buat laptop 15jt sampai Juni di seabank').",
        CreateGoalArgs, create_goal_tool,
    ),
    Tool(
        "allocate_to_goal",
        "Sisihkan dana ke target tabungan (bukan transaksi, saldo akun tidak berubah).",
        AllocateToGoalArgs, allocate_to_goal_tool,
    ),
    Tool(
        "withdraw_from_goal",
        "Pakai / kurangi dana dari target tabungan (bukan transaksi).",
        WithdrawFromGoalArgs, withdraw_from_goal_tool,
    ),
    Tool(
        "list_goals",
        "Daftar target tabungan aktif: progres, saran per siklus, dan perkiraan tercapai.",
        ListGoalsArgs, list_goals_tool,
    ),
]
