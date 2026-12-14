"""Slash command Finance (tanpa LLM) dan handler tombol inline (prefix `fin`)."""
from __future__ import annotations

import uuid
from sqlalchemy import select

from app.core.audit.models import AuditLog
from app.core.confirmations import service as confirmations_service
from app.core.contracts import (
    CallbackContext,
    CallbackResult,
    CommandContext,
    Reply,
)
from app.modules.finance import advisor
from app.modules.finance import m6
from app.modules.finance import render
from app.modules.finance import savings as sav_svc
from app.modules.finance import service as svc
from app.modules.finance.fmt import rupiah
from app.modules.finance.models import AdvisorNote, Transaction
from app.modules.finance.periods import resolve_period

# --------------------------------------------------------------------------- commands


async def cmd_today(ctx: CommandContext) -> Reply:
    period = resolve_period("today", ctx.now, await svc.get_cycle_calendar(ctx.session))
    _, rows = await svc.list_transactions(ctx.session, "today", ctx.now, limit=50)
    names = await render.load_names(ctx.session)
    spent = sum(t.amount for t in rows if t.type == "expense")
    earned = sum(t.amount for t in rows if t.type == "income")
    if not rows:
        return Reply(f"📆 {period.label}\nBelum ada transaksi hari ini.")
    lines = [f"📆 {period.label}"]
    lines += [render.txn_row(t, names) for t in rows]
    lines.append(f"\nPengeluaran: {rupiah(spent)}")
    if earned:
        lines.append(f"Pemasukan: {rupiah(earned)}")
    return Reply("\n".join(lines))


async def cmd_month(ctx: CommandContext) -> Reply:
    exp = await svc.summarize(ctx.session, "this_cycle", ctx.now, type="expense")
    inc = await svc.summarize(ctx.session, "this_cycle", ctx.now, type="income")
    text = render.summary_text(exp)
    if inc.count:
        text += f"\n\nPemasukan: {rupiah(inc.total)} ({inc.count} transaksi)"
        text += f"\nSelisih: {rupiah(inc.total - exp.total)}"
    budgets = await m6.budget_statuses(ctx.session, ctx.now)
    if budgets:
        text += "\n\n" + render.budgets_text(budgets, heading="🎯 Sisa budget siklus ini")
    return Reply(text)


async def cmd_rencana(ctx: CommandContext) -> Reply:
    view = await m6.get_cycle_plan_status(ctx.session, ctx.now)
    return Reply(render.cycle_plan_text(view))


async def cmd_laporan(ctx: CommandContext) -> Reply:
    rep = await m6.build_cycle_report(ctx.session, ctx.now, cycle_offset=0)
    return Reply(render.report_text(rep, title="📊 Laporan siklus ini", include_budgets=False))


async def cmd_balance(ctx: CommandContext) -> Reply:
    rep = await svc.get_balances(ctx.session)
    earmarks = await sav_svc.account_earmarks(ctx.session)
    return Reply(render.balance_text(rep, earmarks))


async def cmd_tabungan(ctx: CommandContext) -> Reply:
    views = await sav_svc.list_goals(ctx.session, ctx.now)
    return Reply(render.goals_text(views))


async def cmd_saran(ctx: CommandContext) -> Reply:
    note = await advisor.latest_advisor_note(ctx.session)
    if note is None:
        return Reply("Belum ada saran keuangan hari gajian yang tersimpan.")
    return advisor.advisor_reply(note)


async def cmd_cicilan(ctx: CommandContext) -> Reply:
    return Reply(render.installments_text(await svc.list_installments(ctx.session)))


async def cmd_undo(ctx: CommandContext) -> Reply:
    res = await svc.undo_batch(ctx.session, None, now=ctx.now)
    if res is None:
        return Reply("Tidak ada aksi yang bisa dibatalkan.")
    await ctx.session.commit()
    return Reply(render.undone_text(res, await render.load_names(ctx.session)))


COMMANDS = {
    "today": cmd_today,
    "month": cmd_month,
    "balance": cmd_balance,
    "cicilan": cmd_cicilan,
    "tabungan": cmd_tabungan,
    "rencana": cmd_rencana,
    "laporan": cmd_laporan,
    "saran": cmd_saran,
    "undo": cmd_undo,
}

HELP_LINES = [
    "/today – transaksi hari ini",
    "/month – ringkasan siklus gajian berjalan + budget",
    "/balance – saldo, utang, net worth (+ tabungan tersisihkan)",
    "/cicilan – cicilan aktif + proyeksi",
    "/tabungan – progres target tabungan & saran per siklus",
    "/rencana – rencana gajian siklus berjalan + realisasi",
    "/laporan – laporan siklus ini vs siklus lalu",
    "/saran – saran keuangan hari gajian terakhir",
    "/undo – batalkan aksi terakhir",
]

# --------------------------------------------------------------------------- tombol


async def _creation_batch(ctx: CallbackContext, txn_id: int) -> uuid.UUID | None:
    return await ctx.session.scalar(
        select(AuditLog.batch_id).where(
            AuditLog.entity == "transaction", AuditLog.entity_id == txn_id,
            AuditLog.action == "create",
        ).order_by(AuditLog.id.desc()).limit(1)
    )  # fmt: skip


async def _card_for(ctx: CallbackContext, t: Transaction, *, prefix: str | None = None) -> Reply:
    names = await render.load_names(ctx.session)
    text = render.single_card_text(t, names, ctx.now, prefix=prefix or "")
    batch = await _creation_batch(ctx, t.id)
    buttons = render.single_buttons(t, batch) if batch else []
    return Reply(text, buttons)


async def _on_undo(ctx: CallbackContext) -> CallbackResult:
    try:
        batch = uuid.UUID(hex=ctx.parts[1])
    except (IndexError, ValueError):
        return CallbackResult(answer="Tombol tidak valid")
    res = await svc.undo_batch(ctx.session, batch, now=ctx.now)
    if res is None:
        return CallbackResult(answer="Sudah dibatalkan sebelumnya")
    await ctx.session.commit()
    names = await render.load_names(ctx.session)
    return CallbackResult(answer="Dibatalkan", edit=Reply(render.undone_text(res, names)))


async def _on_edit(ctx: CallbackContext) -> CallbackResult:
    txn_id = int(ctx.parts[1])
    t = await svc.get_transaction(ctx.session, txn_id)
    return CallbackResult(
        answer="Balas pesan berikutnya",
        send=Reply(
            f"✏️ Balas pesan ini dengan koreksi untuk #{t.id} "
            "(mis. 'ganti jadi 25k', 'pindah ke BCA').",
            force_reply=True,
        ),
    )


def _cat_buttons(cats, kind: str, txn_id: int, parent_id: int | None) -> list[list[tuple[str, str]]]:
    rows: list[list[tuple[str, str]]] = []
    items = [c for c in cats if c.kind == kind and c.parent_id == parent_id]
    for c in items:
        has_kids = any(x.parent_id == c.id for x in cats)
        data = render.cb("cc", txn_id, c.id) if has_kids and parent_id is None else render.cb("cs", txn_id, c.id)
        rows.append([(f"{c.name} ›" if has_kids and parent_id is None else c.name, data)])
    pair = [rows[i][0] for i in range(len(rows))]
    return [pair[i : i + 2] for i in range(0, len(pair), 2)]


async def _on_category(ctx: CallbackContext) -> CallbackResult:
    txn_id = int(ctx.parts[1])
    t = await svc.get_transaction(ctx.session, txn_id)
    cats = await svc.load_categories(ctx.session)
    buttons = _cat_buttons(cats, t.type, txn_id, None)
    return CallbackResult(edit=Reply(f"🏷 Pilih kategori untuk #{t.id}:", buttons))


async def _on_category_children(ctx: CallbackContext) -> CallbackResult:
    txn_id, root_id = int(ctx.parts[1]), int(ctx.parts[2])
    t = await svc.get_transaction(ctx.session, txn_id)
    cats = await svc.load_categories(ctx.session)
    root = next(c for c in cats if c.id == root_id)
    buttons = _cat_buttons(cats, t.type, txn_id, root_id)
    buttons.append([(f"Pakai {root.name}", render.cb("cs", txn_id, root_id))])
    return CallbackResult(edit=Reply(f"🏷 {root.name} › ... untuk #{t.id}:", buttons))


async def _on_category_set(ctx: CallbackContext) -> CallbackResult:
    txn_id, cat_id = int(ctx.parts[1]), int(ctx.parts[2])
    t = await svc.set_category(ctx.session, txn_id, cat_id, now=ctx.now)
    await ctx.session.commit()
    return CallbackResult(answer="Kategori diubah", edit=await _card_for(ctx, t, prefix="✏️"))


async def _on_pay(ctx: CallbackContext) -> CallbackResult:
    txn_id, sched_id = int(ctx.parts[1]), int(ctx.parts[2])
    out = await svc.link_schedule(ctx.session, sched_id, txn_id)
    await ctx.session.commit()
    batch = await _creation_batch(ctx, txn_id)
    base = (ctx.message_text or "").split("\n❓")[0]
    note = f"✔ {out.plan_desc} · tagihan {render.mon_year(out.due)} lunas (sisa {out.remaining}×)"
    buttons = [[("↩️ Undo", render.cb("u", batch.hex))]] if batch else []
    return CallbackResult(answer="Ditandai lunas", edit=Reply(f"{base}\n{note}", buttons))


async def _on_reconcile_ok(ctx: CallbackContext) -> CallbackResult:
    acc_id = int(ctx.parts[1])
    acc = await ctx.session.get(svc.Account, acc_id)
    if acc is None:
        raise svc.FinanceError("akun tidak ditemukan")
    base = ctx.message_text or ""
    marker = f"✔ {acc.name} cocok"
    if marker not in base:
        base = f"{base}\n{marker}" if base else marker
    rok_data = render.cb("rok", acc_id)
    remaining_buttons: list[list[tuple[str, str]]] = []
    kb = getattr(ctx.reply_markup, "inline_keyboard", None)
    if kb:
        for row in kb:
            if any(getattr(btn, "callback_data", None) == rok_data for btn in row):
                continue
            remaining_buttons.append(
                [(btn.text, btn.callback_data or "") for btn in row if getattr(btn, "callback_data", None)]
            )
    return CallbackResult(answer=f"{acc.name} cocok!", edit=Reply(base, remaining_buttons))


async def _on_reconcile_update(ctx: CallbackContext) -> CallbackResult:
    acc_id = int(ctx.parts[1])
    acc = await ctx.session.get(svc.Account, acc_id)
    if acc is None:
        raise svc.FinanceError("akun tidak ditemukan")
    return CallbackResult(
        answer="Balas pesan berikutnya",
        send=Reply(
            f"⚖️ Saldo {acc.name} sekarang berapa? (balas dengan angkanya, mis. 150k)",
            force_reply=True,
        ),
    )


async def _on_undo_installment(ctx: CallbackContext) -> CallbackResult:
    plan_id = int(ctx.parts[1])
    desc = await m6.undo_installment(ctx.session, plan_id, now=ctx.now, source="telegram")
    await ctx.session.commit()
    return CallbackResult(
        answer="Cicilan dibatalkan",
        edit=Reply(f"↩️ Cicilan dibatalkan & dihapus: {desc}"),
    )


async def _on_recurring_skip(ctx: CallbackContext) -> CallbackResult:
    rule_id = int(ctx.parts[1])
    base = ctx.message_text or f"Tagihan berulang #{rule_id}"
    return CallbackResult(
        answer="Dilewati bulan ini",
        edit=Reply(f"⏭ Dilewati bulan ini.\n{base.splitlines()[0]}"),
    )


async def _on_undo_allocation(ctx: CallbackContext) -> CallbackResult:
    alloc_id = int(ctx.parts[1])
    label = await sav_svc.undo_allocation(ctx.session, alloc_id, source="telegram")
    await ctx.session.commit()
    return CallbackResult(
        answer="Alokasi dibatalkan",
        edit=Reply(f"↩️ Alokasi tabungan dibatalkan: {label}"),
    )


async def _on_advisor_apply(ctx: CallbackContext) -> CallbackResult:
    note_id = int(ctx.parts[1])
    note = await ctx.session.get(AdvisorNote, note_id)
    if note is None:
        return CallbackResult(answer="Saran tidak ditemukan")
    req = advisor.build_apply_preview(note)
    if req is None:
        return CallbackResult(answer="Tidak ada alokasi otomatis pada saran ini")
    _, card = await confirmations_service.create_pending(ctx.session, req, ctx.now)
    await ctx.session.commit()
    return CallbackResult(answer="Konfirmasi alokasi", send=card)


async def _on_advisor_ask(ctx: CallbackContext) -> CallbackResult:
    note_id = int(ctx.parts[1])
    note = await ctx.session.get(AdvisorNote, note_id)
    period = (note.data or {}).get("period_label", "") if note else ""
    snippet = (note.content[:360] + "...") if note and len(note.content) > 360 else (note.content if note else "")
    return CallbackResult(
        answer="Balas pesan berikutnya",
        send=Reply(
            f"💬 Tanya lebih lanjut soal saran {period} [#saran:{note_id}]:\n{snippet}\n\nTulis pertanyaanmu:",
            force_reply=True,
        ),
    )


CALLBACK_ROUTES = {
    "u": _on_undo,
    "ui": _on_undo_installment,
    "ua": _on_undo_allocation,
    "rskip": _on_recurring_skip,
    "advok": _on_advisor_apply,
    "advask": _on_advisor_ask,
    "e": _on_edit,
    "c": _on_category,
    "cc": _on_category_children,
    "cs": _on_category_set,
    "pay": _on_pay,
    "rok": _on_reconcile_ok,
    "rupd": _on_reconcile_update,
}


async def on_callback(ctx: CallbackContext) -> CallbackResult:
    fn = CALLBACK_ROUTES.get(ctx.parts[0]) if ctx.parts else None
    if fn is None:
        return CallbackResult(answer="Tombol tidak dikenal")
    try:
        return await fn(ctx)
    except svc.FinanceError as exc:
        await ctx.session.rollback()
        return CallbackResult(answer=str(exc)[:190])
    except (ValueError, IndexError):
        return CallbackResult(answer="Tombol tidak valid")

