"""Teks card & balasan command Finance (teks polos, tanpa Markdown)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import Reply
from app.modules.finance import service as svc
from app.modules.finance.fmt import (
    TZ,
    d_mon_year,
    mon_year,
    rupiah,
    signed_rupiah,
    when_label,
)
from app.modules.finance.models import Account, Category, Transaction

PREFIX = "fin"


@dataclass
class Names:
    accounts: dict[int, Account]
    cats: dict[int, Category]

    def acc(self, id_: int | None) -> str:
        return self.accounts[id_].name if id_ in self.accounts else "?"

    def cat(self, id_: int | None) -> str:
        return svc.category_path(self.cats, self.cats.get(id_)) if id_ else ""


async def load_names(session: AsyncSession) -> Names:
    accounts = {a.id: a for a in await svc.load_accounts(session, active_only=False)}
    cats = {c.id: c for c in await svc.load_categories(session)}
    return Names(accounts, cats)


def cb(*parts: object) -> str:
    return ":".join([PREFIX, *[str(p) for p in parts]])


# --------------------------------------------------------------------------- satu transaksi


def _title(t: Transaction, n: Names) -> str:
    if t.description:
        return t.description
    if t.type == "transfer":
        return "Transfer"
    if t.type == "adjustment":
        return "Penyesuaian saldo"
    if t.type == "valuation":
        return "Valuasi harian"
    return n.cat(t.category_id) or t.type


def _icon(t: Transaction) -> str:
    return {"expense": "✅", "income": "💰", "transfer": "🔁", "adjustment": "⚖️", "valuation": "📈"}[
        t.type
    ]


def _detail(t: Transaction, n: Names, now: datetime) -> str:
    when = when_label(t.occurred_at, now)
    if t.type == "transfer":
        return f"{n.acc(t.account_id)} → {n.acc(t.to_account_id)} · {when}"
    if t.type in ("adjustment", "valuation"):
        return f"{n.acc(t.account_id)} · {signed_rupiah(t.amount * (t.adjust_sign or 1))} · {when}"
    return f"{n.cat(t.category_id)} · {n.acc(t.account_id)} · {when}"


def single_card_text(t: Transaction, n: Names, now: datetime, *, prefix: str = "") -> str:
    head = f"{prefix or _icon(t)} {_title(t, n)} · {rupiah(t.amount)}"
    return f"{head}\n{_detail(t, n, now)}                  #{t.id}"


def single_buttons(t: Transaction, batch_id: uuid.UUID) -> list[list[tuple[str, str]]]:
    row = [("✏️ Edit", cb("e", t.id))]
    if t.type in ("expense", "income"):
        row.append(("🏷 Kategori", cb("c", t.id)))
    row.append(("↩️ Undo", cb("u", batch_id.hex)))
    return [row]


def _installment_notes(
    outcomes: list[svc.InstallmentOutcome],
) -> tuple[list[str], list[list[tuple[str, str]]]]:
    notes: list[str] = []
    rows: list[list[tuple[str, str]]] = []
    for o in outcomes:
        if o.status == "matched" and o.due:
            notes.append(
                f"✔ {o.plan_desc} · tagihan {mon_year(o.due)} lunas (sisa {o.remaining}×)"
            )
        elif o.status == "choose":
            notes.append(f"❓ #{o.txn_id} cocok dengan beberapa cicilan, tandai yang mana?")
            for sid, desc, due in o.choices:
                rows.append([(f"{desc} · {mon_year(due)}", cb("pay", o.txn_id, sid))])
        else:
            notes.append(f"ℹ️ #{o.txn_id}: tidak ada jadwal cicilan dengan nominal yang sama")
    return notes, rows


def created_card(batch: svc.CreatedBatch, n: Names, now: datetime) -> Reply:
    txns = batch.txns
    if len(txns) == 1:
        text = single_card_text(txns[0], n, now)
        buttons = single_buttons(txns[0], batch.batch_id)
    else:
        head = f"✅ {len(txns)} item"
        if all(t.type == "expense" for t in txns):
            head += f" · total {rupiah(sum(t.amount for t in txns))}"
            accs = {t.account_id for t in txns}
            if len(accs) == 1:
                head += f" · {n.acc(next(iter(accs)))}"
        lines = [head]
        for t in txns:
            if t.type == "transfer":
                lines.append(
                    f"• {_title(t, n)}  {rupiah(t.amount)}  "
                    f"{n.acc(t.account_id)} → {n.acc(t.to_account_id)}  #{t.id}"
                )
            else:
                lines.append(f"• {_title(t, n)}  {rupiah(t.amount)}  {n.cat(t.category_id)}  #{t.id}")
        lines.append(when_label(txns[0].occurred_at, now))
        text = "\n".join(lines)
        buttons = [[("↩️ Undo semua", cb("u", batch.batch_id.hex))]]
    notes, pay_rows = _installment_notes(batch.installments)
    notes += [f"⚠️ {w}" for w in batch.warnings]
    if notes:
        text += "\n" + "\n".join(notes)
    return Reply(text, pay_rows + buttons)


_FIELD_LABEL = {
    "amount": "nominal", "account_id": "akun", "to_account_id": "akun tujuan",
    "category_id": "kategori", "description": "deskripsi", "merchant": "merchant",
    "occurred_at": "waktu",
}  # fmt: skip


def edited_card(
    t: Transaction, before: dict[str, Any], batch_id: uuid.UUID, n: Names, now: datetime
) -> Reply:
    after = svc.snapshot_txn(t)
    changed = [_FIELD_LABEL[k] for k in _FIELD_LABEL if before.get(k) != after.get(k)]
    suffix = f" (sebelumnya {rupiah(before['amount'])})" if before["amount"] != t.amount else ""
    text = single_card_text(t, n, now, prefix="✏️").replace(
        f"· {rupiah(t.amount)}\n", f"· {rupiah(t.amount)}{suffix}\n", 1
    )
    if changed:
        text += f"\nDiubah: {', '.join(changed)}"
    return Reply(text, single_buttons(t, batch_id))


def deleted_card(txns: list[Transaction], batch_id: uuid.UUID, n: Names) -> Reply:
    if len(txns) == 1:
        t = txns[0]
        text = f"🗑 Dihapus: {_title(t, n)} · {rupiah(t.amount)}                  #{t.id}"
    else:
        lines = [f"🗑 Dihapus {len(txns)} transaksi:"]
        lines += [f"• {_title(t, n)}  {rupiah(t.amount)}  #{t.id}" for t in txns]
        text = "\n".join(lines)
    return Reply(text, [[("↩️ Undo", cb("u", batch_id.hex))]])


def bulk_delete_preview_text(p: svc.BulkDeletePreview) -> str:
    lines = [
        f"🗑 Hapus {len(p.txns)} transaksi?",
        f"{p.filter_summary} · total {rupiah(p.total)}",
    ]
    if p.balance_impacts:
        impacts = " · ".join(f"{name} {signed_rupiah(delta)}" for name, delta in p.balance_impacts)
        lines.append(f"Dampak saldo: {impacts}")
    else:
        lines.append("Dampak saldo: tidak ada perubahan saldo")
    return "\n".join(lines)


def balance_adjust_card(
    acc: Account, old: int, new: int, txn: Transaction | None, batch_id: uuid.UUID | None
) -> Reply:
    if txn is None or batch_id is None:
        return Reply(f"⚖️ Saldo {acc.name} sudah cocok: {rupiah(new)}. Tidak ada penyesuaian.")
    return Reply(
        f"⚖️ Saldo {acc.name} disesuaikan\n{rupiah(old)} → {rupiah(new)} "
        f"({signed_rupiah(new - old)})                  #{txn.id}",
        [[("↩️ Undo", cb("u", batch_id.hex))]],
    )


def undone_text(res: svc.UndoResult, n: Names) -> str:
    lines = []
    for t, act in zip(res.txns, res.actions):
        lines.append(f"• {_title(t, n)} · {rupiah(t.amount)} #{t.id} ({act})")
    return "↩️ Undo:\n" + "\n".join(lines)


# --------------------------------------------------------------------------- command


def txn_row(t: Transaction, n: Names) -> str:
    hhmm = t.occurred_at.astimezone(TZ).strftime("%H:%M")
    if t.type == "transfer":
        mid = f"{n.acc(t.account_id)} → {n.acc(t.to_account_id)}"
    elif t.type in ("adjustment", "valuation"):
        mid = f"{n.acc(t.account_id)} {signed_rupiah(t.amount * (t.adjust_sign or 1))}"
    else:
        mid = f"{n.cat(t.category_id)} · {n.acc(t.account_id)}"
    return f"• {hhmm} {_title(t, n)}  {rupiah(t.amount)}  {mid}  #{t.id}"


def summary_text(s: svc.Summary) -> str:
    kind = "Pengeluaran" if s.type == "expense" else "Pemasukan"
    lines = [f"📅 {s.period.label}", f"{kind}: {rupiah(s.total)} ({s.count} transaksi)"]
    lines += [f"• {g.name}  {rupiah(g.total)}  ({g.count})" for g in s.groups]
    return "\n".join(lines)


def balance_text(
    rep: svc.BalanceReport, earmarks: dict[int, int] | None = None
) -> str:
    if not rep.rows:
        return "Belum ada akun. Jalankan seed dulu."
    em = earmarks or {}
    lines = ["💰 Saldo"]
    for r in rep.rows:
        alloc = em.get(r.account_id, 0)
        if alloc > 0:
            free = r.balance - alloc
            lines.append(
                f"• {r.name}  {rupiah(r.balance)} "
                f"(tersisihkan {rupiah(alloc)} · bebas {rupiah(free)})"
            )
        else:
            lines.append(f"• {r.name}  {rupiah(r.balance)}")
    lines += [
        "",
        f"Aset: {rupiah(rep.assets)}",
        f"Total utang: {rupiah(rep.debt)}",
        f"Net worth: {rupiah(rep.net_worth)}",
    ]
    return "\n".join(lines)


def installments_text(views: list[svc.PlanView]) -> str:
    if not views:
        return "Tidak ada cicilan aktif."
    lines = ["📋 Cicilan aktif"]
    for v in views:
        uni = v.uniform_amount
        nom = f"{rupiah(uni)}/bln" if uni is not None else (
            f"bervariasi (berikut {rupiah(v.next_due.amount)})" if v.next_due else "-"
        )
        last: date | None = v.last_due
        lines.append(
            f"• {v.plan.description} ({v.account_name})\n"
            f"  {nom} · sisa {v.remaining_count}× · total sisa {rupiah(v.remaining_total)}"
            f" · lunas {d_mon_year(last) if last else '-'}"
        )
    total = sum(v.remaining_total for v in views)
    lines.append(f"\nTotal sisa semua cicilan: {rupiah(total)}")
    proj = svc.installment_projection(views)
    if proj:
        lines.append("\nProyeksi cicilan per bulan:")
        lines += [f"{mon_year(d)}  {rupiah(amt)}" for d, amt in proj]
    return "\n".join(lines)


# --------------------------------------------------------------------------- M6 renderers


def installment_created_card(res: Any) -> Reply:
    fee_part = f" + bunga {rupiah(res.monthly_fee)}/bln" if res.monthly_fee else ""
    per_month = rupiah(res.monthly_amount + res.monthly_fee)
    last_due = d_mon_year(res.last_due_date) if res.last_due_date else "-"
    lines = [
        f"🧾 Cicilan dicatat: {res.description}",
        f"Total: {rupiah(res.principal)} ({res.account_name} · {res.category_name or 'Shopping'})",
        f"Cicilan: {res.tenor_months}× {per_month}/bln (pokok {rupiah(res.monthly_amount)}{fee_part})",
        f"Lunas: {last_due}",
    ]
    if res.budget_alerts:
        lines.extend(res.budget_alerts)
    buttons = [[("↩️ Undo", cb("ui", res.plan.id))]] if res.plan else []
    return Reply("\n".join(lines), buttons)


def budgets_text(statuses: list[Any], *, heading: str = "🎯 Status budget siklus ini") -> str:
    if not statuses:
        return "Belum ada budget aktif."
    lines = [heading]
    for st in statuses:
        icon = "🚨" if st.pct >= 100 else ("⚠️" if st.pct >= 80 else "•")
        sisa = f"sisa {rupiah(st.remaining)}" if st.remaining >= 0 else f"lewat {rupiah(-st.remaining)}"
        lines.append(
            f"{icon} {st.category_name}: {rupiah(st.spent)} / {rupiah(st.limit)} ({st.pct}%, {sisa})"
        )
    return "\n".join(lines)


def cycle_plan_text(view: Any) -> str:
    lines = [
        f"💼 Rencana gajian ({view.period_label})",
        f"Gaji / pemasukan: {rupiah(view.income_total)}",
        f"• Cicilan jatuh tempo: -{rupiah(view.installments_due)}",
        f"• Transaksi berulang: -{rupiah(view.recurring_total)}",
        f"• Total budget: -{rupiah(view.budget_total)}",
    ]
    if getattr(view, "savings_total", 0) > 0:
        lines.append(f"• Target tabungan: -{rupiah(view.savings_total)}")
    lines.append(f"Sisa bebas: {rupiah(view.free_amount)}")
    if view.spent_so_far or view.installments_paid_so_far:
        lines += [
            "",
            f"Realisasi sejauh ini: belanja {rupiah(view.spent_so_far)}"
            + (f" · cicilan terbayar {rupiah(view.installments_paid_so_far)}" if view.installments_paid_so_far else ""),
        ]
    return "\n".join(lines)


def report_text(
    rep: dict[str, Any],
    *,
    title: str = "📊 Laporan siklus",
    include_budgets: bool = False,
) -> str:
    delta = rep["expense_delta"]
    delta_str = signed_rupiah(delta) if rep["last_cycle_expense"] else "-"
    lines = [
        f"{title} ({rep['period_label']})",
        f"Pemasukan: {rupiah(rep['total_income'])}",
        f"Pengeluaran: {rupiah(rep['total_expense'])} (siklus lalu {rupiah(rep['last_cycle_expense'])}, {delta_str})",
        f"Cicilan terbayar: {rupiah(rep['installments_paid'])}",
    ]
    cats = rep.get("categories") or []
    if cats:
        lines.append("\nTop 5 kategori:")
        for c in cats[:5]:
            lines.append(f"• {c['name']}  {rupiah(c['total'])} ({c['count']})")
    if include_budgets and rep.get("budgets"):
        lines.append("")
        lines.append("Status budget:")
        for b in rep["budgets"]:
            icon = "🚨" if b["pct"] >= 100 else ("⚠️" if b["pct"] >= 80 else "•")
            rem = b["remaining"]
            sisa = f"sisa {rupiah(rem)}" if rem >= 0 else f"lewat {rupiah(-rem)}"
            lines.append(
                f"{icon} {b['category_name']}: {rupiah(b['spent'])} / {rupiah(b['limit'])} ({b['pct']}%, {sisa})"
            )
    insights = rep.get("insights") or []
    if insights:
        lines.append("\n💡 Insight (vs rata-rata 3 siklus lalu):")
        for ins in insights[:5]:
            arrow = "⬆️" if ins["direction"] == "up" else "⬇️"
            sign = "+" if ins["pct_change"] > 0 else ""
            lines.append(
                f"{arrow} {ins['category']}: {sign}{ins['pct_change']}% "
                f"({rupiah(ins['current'])} vs rata-rata {rupiah(ins['avg_prev_3'])})"
            )
    return "\n".join(lines)


def recurring_created_card(
    rule: Any,
    txn: Transaction,
    acc_name: str,
    cat_name: str,
    now: datetime,
    batch_id: uuid.UUID,
    alerts: list[str] | None = None,
) -> Reply:
    lines = [
        f"🔄 Transaksi berulang dicatat: {rule.description} · {rupiah(txn.amount)}",
        f"{cat_name} · {acc_name} · {when_label(txn.occurred_at, now)}                  #{txn.id}",
    ]
    if alerts:
        lines.extend(alerts)
    return Reply("\n".join(lines), [[("↩️ Undo", cb("u", batch_id.hex))]])


def recurring_ask_card(rule: Any, acc_name: str, cat_name: str) -> Reply:
    text = (
        f"🔄 Tagihan berulang jatuh tempo hari ini: {rule.description}\n"
        f"Akun: {acc_name} · Kategori: {cat_name}\n"
        "Berapa nominalnya bulan ini? (balas langsung nominalnya, atau tekan Lewati)"
    )
    return Reply(text, [[("⏭ Lewati", cb("rskip", rule.id))]])


# --------------------------------------------------------------------------- M6.5 renderers


def goals_text(views: list[Any]) -> str:
    if not views:
        return "Belum ada target tabungan. Buat dengan pesan seperti: 'nabung buat laptop 15jt sampai Juni di seabank'."
    lines = ["🎯 Target tabungan"]
    for g in views:
        status_tag = " ✅ Tercapai!" if g.status == "achieved" else ""
        lines.append(
            f"• {g.name} ({g.account_name}){status_tag}\n"
            f"  Progres: {rupiah(g.allocated)} / {rupiah(g.target_amount)} ({g.pct}%) · "
            f"Tenggat: {d_mon_year(g.target_date)}"
        )
        if g.status != "achieved":
            lines.append(
                f"  Saran: {rupiah(g.suggested_per_cycle)}/siklus ({g.cycles_remaining} siklus) · "
                f"Perkiraan tercapai: {g.estimated_label}"
            )
    return "\n".join(lines)


def goal_created_card(goal: Any, acc_name: str, cycles_rem: int, suggested: int) -> Reply:
    text = (
        f"🎯 Target tabungan dibuat: {goal.name}\n"
        f"Target: {rupiah(goal.target_amount)} · Akun: {acc_name}\n"
        f"Tenggat: {d_mon_year(goal.target_date)} ({cycles_rem} siklus)\n"
        f"Saran sisihkan: {rupiah(suggested)}/siklus"
    )
    return Reply(text)


def goal_allocated_card(
    goal: Any, alloc: Any, acc_name: str, new_total: int, achieved_now: bool
) -> Reply:
    pct = min(100, int(round((new_total / goal.target_amount) * 100))) if goal.target_amount else 100
    lines = [
        f"💰 Disisihkan {rupiah(alloc.amount)} untuk {goal.name} ({acc_name})",
        f"Progres: {rupiah(new_total)} / {rupiah(goal.target_amount)} ({pct}%)",
    ]
    if achieved_now:
        lines.append(f"🎉 Selamat! Target tabungan '{goal.name}' sudah tercapai!")
    return Reply("\n".join(lines), [[("↩️ Undo", cb("ua", alloc.id))]])


def goal_withdrawn_card(goal: Any, alloc: Any, acc_name: str, new_total: int) -> Reply:
    pct = min(100, int(round((new_total / goal.target_amount) * 100))) if goal.target_amount else 0
    lines = [
        f"📤 Dipakai {rupiah(alloc.amount)} dari tabungan {goal.name} ({acc_name})",
        f"Sisa tersisihkan: {rupiah(new_total)} / {rupiah(goal.target_amount)} ({pct}%)",
    ]
    return Reply("\n".join(lines), [[("↩️ Undo", cb("ua", alloc.id))]])
