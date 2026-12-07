"""Tools Finance untuk LLM. Argumen divalidasi Pydantic oleh loop; kesalahan bisnis
(FinanceError) dikembalikan ke LLM sebagai ToolResult(ok=False)."""
from __future__ import annotations

import functools
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.confirmations.service import register_executor
from app.core.contracts import PendingRequest, Reply, Tool, ToolContext, ToolResult
from app.modules.finance import render
from app.modules.finance import service as svc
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
    await ctx.session.commit()
    names = await render.load_names(ctx.session)
    card = render.created_card(batch, names, ctx.now)
    return ToolResult(
        ok=True, terminal=True, card=card, message=card.text,
        data={"transactions": [_txn_data(t, names) for t in batch.txns]},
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
    return ToolResult(
        ok=True,
        message=render.balance_text(rep),
        data={
            "accounts": [{"name": r.name, "type": r.type, "balance": r.balance} for r in rep.rows],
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
]
