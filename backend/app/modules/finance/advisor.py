"""Saran keuangan hari gajian (M6.5): hitung data & prioritas di kode, narasi oleh LLM
dengan validator angka + batasan edukatif, simpan di `advisor_notes`."""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.models import record
from app.core.confirmations.service import register_executor
from app.core.contracts import PendingRequest, Reply
from app.core.llm.client import LLMClient, LLMError, LLMMessage, LLMUsage
from app.modules.finance import m6
from app.modules.finance import savings as sav_svc
from app.modules.finance import service as svc
from app.modules.finance.fmt import TZ, d_mon, d_mon_year, mon_year, rupiah
from app.modules.finance.models import (
    AdvisorNote,
    Budget,
    Category,
    InstallmentPlan,
    InstallmentSchedule,
    Transaction,
)

log = logging.getLogger(__name__)

DISCLAIMER = (
    "Catatan: Saran ini bersifat edukatif berdasarkan catatan keuanganmu, "
    "bukan nasihat dari penasihat keuangan berlisensi."
)

_RUPIAH_RE = re.compile(r"Rp\s*([\d\.]+)", re.IGNORECASE)
_FORBIDDEN_PATTERNS = (
    re.compile(r"\bbeli\s+(?:btc|bitcoin|eth|ethereum|sol|solana|doge|bnb|saham\s+[a-z]{4})\b", re.I),
    re.compile(r"\bjual\s+(?:btc|bitcoin|eth|ethereum|sol|solana|doge|bnb|saham\s+[a-z]{4})\b", re.I),
    re.compile(r"\b(?:ajukan|ambil|pakai|tambah)\s+(?:pinjaman|utang|paylater|pinjol|kredit)\s+(?:untuk|buat)\s+(?:invest|beli)\b", re.I),
    re.compile(r"\butang\s+baru\b", re.I),
)


@dataclass
class AdvisorGeneration:
    note: AdvisorNote
    usage: LLMUsage | None
    used_fallback: bool


async def gather_advisor_data(
    session: AsyncSession,
    now: datetime,
    *,
    cycle_start_override: date | None = None,
) -> dict[str, Any]:
    """Kumpulkan seluruh angka keuangan di kode (satu sumber kebenaran)."""
    cal = await svc.get_cycle_calendar(session)
    today = now.astimezone(TZ).date()
    c_start = cycle_start_override or cal.cycle_start_for(today)
    _, c_end = cal.cycle_bounds(c_start)

    plan_view = await m6.get_cycle_plan_status(session, now, cycle_start_override=c_start)
    rep = await svc.get_balances(session)
    earmarks = await sav_svc.account_earmarks(session)
    accs = {a.id: a for a in await svc.load_accounts(session, active_only=False)}

    # Budget per kategori siklus ini
    budgets = await m6.budget_statuses(session, now, cycle_start_override=c_start)

    # Sisa utang per plan + snowball order (sisa terkecil lebih dulu)
    plans = list(
        (
            await session.scalars(
                select(InstallmentPlan)
                .where(InstallmentPlan.status == "active")
                .order_by(InstallmentPlan.id)
            )
        ).all()
    )
    debts: list[dict[str, Any]] = []
    for p in plans:
        unpaid = list(
            (
                await session.scalars(
                    select(InstallmentSchedule)
                    .where(
                        InstallmentSchedule.plan_id == p.id,
                        InstallmentSchedule.paid_txn_id.is_(None),
                    )
                    .order_by(InstallmentSchedule.due_date)
                )
            ).all()
        )
        if not unpaid:
            continue
        rem_total = sum(s.amount for s in unpaid)
        monthly_commit = unpaid[0].amount
        last_due = max(s.due_date for s in unpaid)
        debts.append(
            {
                "plan_id": p.id,
                "description": p.description,
                "account_name": accs[p.account_id].name if p.account_id in accs else "?",
                "remaining_total": rem_total,
                "monthly_commitment": monthly_commit,
                "remaining_count": len(unpaid),
                "payoff_label": mon_year(last_due),
            }
        )
    debts.sort(key=lambda d: (d["remaining_total"], -d["monthly_commitment"], d["plan_id"]))

    # Tren pengeluaran 3 siklus terakhir (sebelum c_start atau termasuk yang selesai)
    cats = await svc.load_categories(session)
    trend_3: list[dict[str, Any]] = []
    for k in (-3, -2, -1):
        ts = cal.shift_cycle(c_start, k)
        ts_dt, te_dt, te_date = m6._cycle_datetimes(ts, cal)
        tot, _, _ = await m6._expense_by_parent_category(session, ts_dt, te_dt, cats)
        trend_3.append(
            {
                "cycle_start": ts.isoformat(),
                "label": f"{d_mon(ts)} - {d_mon(te_date - timedelta(days=1))}",
                "total": tot,
            }
        )
    non_zero_trends = [t["total"] for t in trend_3 if t["total"] > 0]
    avg_exp = (
        int(round(sum(non_zero_trends) / len(non_zero_trends)))
        if non_zero_trends
        else max(0, plan_view.budget_total + plan_view.recurring_total)
    )

    # Dana darurat: saldo likuid bebas dibanding rata-rata pengeluaran per siklus
    liquid_total = 0
    liquid_earmarked = 0
    for r in rep.rows:
        if r.type in m6.LIQUID_ACCOUNT_TYPES:
            liquid_total += r.balance
            liquid_earmarked += earmarks.get(r.account_id, 0)
    free_liquid = max(0, liquid_total - liquid_earmarked)
    emergency_months = round(free_liquid / avg_exp, 1) if avg_exp > 0 else 0.0
    emergency_shortfall = max(0, avg_exp - free_liquid)

    # Portofolio (Bibit, Tokocrypto, porsi crypto terhadap total aset)
    inv_accounts = [
        {"account_id": r.account_id, "name": r.name, "balance": r.balance}
        for r in rep.rows
        if r.type == "investment"
    ]
    crypto_total = sum(
        a["balance"] for a in inv_accounts if "tokocrypto" in a["name"].lower() or "crypto" in a["name"].lower()
    )
    crypto_pct = round((crypto_total / rep.assets) * 100, 1) if rep.assets > 0 else 0.0

    # Target tabungan aktif
    goals = await sav_svc.list_goals(session, now, include_achieved=False)

    return {
        "cycle_start": c_start.isoformat(),
        "period_label": plan_view.period_label,
        "salary_income": plan_view.income_total,
        "installments_due": plan_view.installments_due,
        "recurring_total": plan_view.recurring_total,
        "budget_total": plan_view.budget_total,
        "savings_suggested_total": plan_view.savings_total,
        "free_amount": plan_view.free_amount,
        "budgets": [
            {
                "id": b.id,
                "category_id": b.category_id,
                "category_name": b.category_name,
                "limit": b.limit,
                "spent": b.spent,
                "pct": b.pct,
            }
            for b in budgets
        ],
        "debts_snowball": debts,
        "total_debt": rep.debt,
        "emergency_fund": {
            "liquid_total": liquid_total,
            "earmarked_total": liquid_earmarked,
            "free_liquid": free_liquid,
            "avg_expense_per_cycle": avg_exp,
            "months_covered": emergency_months,
            "shortfall_1m": emergency_shortfall,
        },
        "portfolio": {
            "total_assets": rep.assets,
            "investments": inv_accounts,
            "crypto_total": crypto_total,
            "crypto_pct": crypto_pct,
        },
        "savings_goals": [
            {
                "id": g.id,
                "name": g.name,
                "account_id": g.account_id,
                "account_name": g.account_name,
                "target_amount": g.target_amount,
                "allocated": g.allocated,
                "remaining": g.remaining,
                "cycles_remaining": g.cycles_remaining,
                "suggested_per_cycle": g.suggested_per_cycle,
                "target_date": g.target_date.isoformat(),
            }
            for g in goals
        ],
        "expense_trend_3_cycles": trend_3,
    }


def compute_proposal(data: dict[str, Any]) -> dict[str, Any]:
    """Hitung aksi & usulan alokasi di kode sesuai urutan prioritas wajib:
    1) Kewajiban siklus ini, 2) Dana darurat >= 1 bln, 3) Snowball utang terkecil,
    4) Target tabungan, 5) Investasi."""
    salary = int(data["salary_income"])
    obligations = int(data["installments_due"]) + int(data["recurring_total"])
    budget_total = int(data["budget_total"])
    surplus_after_fixed = max(0, salary - obligations - budget_total)

    actions: list[dict[str, Any]] = []
    remaining_pool = surplus_after_fixed

    # 1. Kewajiban siklus ini
    actions.append(
        {
            "priority": 1,
            "title": "Amankan kewajiban & budget siklus ini",
            "amount": obligations + budget_total,
            "reason": (
                f"Cicilan jatuh tempo {rupiah(data['installments_due'])}, "
                f"tagihan berulang {rupiah(data['recurring_total'])}, "
                f"dan budget {rupiah(budget_total)} harus tersedia dulu."
            ),
        }
    )

    # 2. Dana darurat minimal 1 bulan pengeluaran
    ef = data["emergency_fund"]
    shortfall = int(ef["shortfall_1m"])
    ef_alloc = min(remaining_pool, shortfall) if shortfall > 0 else 0
    if ef_alloc > 0:
        remaining_pool -= ef_alloc
        actions.append(
            {
                "priority": 2,
                "title": "Tutup kekurangan dana darurat 1 bulan",
                "amount": ef_alloc,
                "reason": (
                    f"Saldo likuid bebas {rupiah(ef['free_liquid'])} "
                    f"({ef['months_covered']}× pengeluaran rata-rata {rupiah(ef['avg_expense_per_cycle'])})."
                ),
            }
        )

    # 3. Snowball utang (sisa terkecil lebih dulu)
    debts = data["debts_snowball"]
    snowball_target = debts[0] if debts else None
    snowball_alloc = 0
    if snowball_target and remaining_pool > 0:
        snowball_alloc = min(remaining_pool, int(snowball_target["remaining_total"]))
        remaining_pool -= snowball_alloc
        actions.append(
            {
                "priority": 3,
                "title": f"Percepat pelunasan {snowball_target['description']} (Snowball)",
                "amount": snowball_alloc,
                "reason": (
                    f"Sisa utang terkecil ({rupiah(snowball_target['remaining_total'])}, lunas {snowball_target['payoff_label']}); "
                    f"begitu lunas, cashflow bebas bertambah {rupiah(snowball_target['monthly_commitment'])}/bln."
                ),
            }
        )

    # 4. Target tabungan
    goal_allocs: list[dict[str, Any]] = []
    total_goal_alloc = 0
    for g in data["savings_goals"]:
        sugg = int(g["suggested_per_cycle"])
        if sugg <= 0 or remaining_pool <= 0:
            continue
        amt = min(remaining_pool, sugg, int(g["remaining"]))
        if amt <= 0:
            continue
        remaining_pool -= amt
        total_goal_alloc += amt
        goal_allocs.append(
            {
                "goal_id": g["id"],
                "goal_name": g["name"],
                "account_id": g["account_id"],
                "account_name": g["account_name"],
                "amount": amt,
            }
        )
    if total_goal_alloc > 0:
        goal_names = ", ".join(x["goal_name"] for x in goal_allocs[:2])
        actions.append(
            {
                "priority": 4,
                "title": f"Sisihkan untuk target tabungan ({goal_names})",
                "amount": total_goal_alloc,
                "reason": "Menjaga progres target tabungan tetap sesuai tenggat tanpa mengganggu kewajiban.",
            }
        )

    # 5. Investasi (tanpa rekomendasi aset/koin tertentu)
    invest_alloc = max(0, remaining_pool)
    if invest_alloc > 0 and ef["months_covered"] >= 1.0:
        actions.append(
            {
                "priority": 5,
                "title": "Alokasikan sisa surplus ke portofolio investasi",
                "amount": invest_alloc,
                "reason": (
                    f"Dana darurat sudah {ef['months_covered']} bulan; jaga diversifikasi "
                    f"(porsi aset berisiko tinggi saat ini {data['portfolio']['crypto_pct']}% dari total aset)."
                ),
            }
        )

    budget_adjs: list[dict[str, Any]] = []
    if salary > 0 and (obligations + budget_total) > salary and data["budgets"]:
        top_b = max(data["budgets"], key=lambda b: b["limit"])
        trim = min(max(0, top_b["limit"] - 100_000), (obligations + budget_total) - salary)
        if trim > 0:
            budget_adjs.append({"category": top_b["category_name"], "amount": top_b["limit"] - trim})

    return {
        "obligations_total": obligations,
        "budget_total": budget_total,
        "emergency_alloc": ef_alloc,
        "snowball_plan": snowball_target,
        "snowball_alloc": snowball_alloc,
        "goal_allocations": goal_allocs,
        "invest_alloc": invest_alloc,
        "budget_adjustments": budget_adjs,
        "actions": actions[:5],
    }


def collect_allowed_numbers(data: dict[str, Any], proposal: dict[str, Any]) -> set[int]:
    """Semua angka integer valid yang boleh dikutip LLM dalam teks saran."""
    allowed: set[int] = {0}

    def walk(obj: Any) -> None:
        if isinstance(obj, bool):
            return
        if isinstance(obj, int):
            allowed.add(abs(obj))
            allowed.add(obj)
        elif isinstance(obj, float):
            allowed.add(int(round(obj)))
        elif isinstance(obj, dict):
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(data)
    walk(proposal)
    allowed.add(int(data["installments_due"]) + int(data["recurring_total"]))
    allowed.add(int(data["installments_due"]) + int(data["recurring_total"]) + int(data["budget_total"]))
    return allowed


def validate_advisor_text(text: str, allowed_numbers: set[int]) -> tuple[bool, str | None]:
    """Pastikan tidak ada angka Rp karangan dan tidak melanggar batasan konten."""
    clean = (text or "").strip()
    if len(clean) < 40:
        return False, "teks terlalu pendek"
    for pat in _FORBIDDEN_PATTERNS:
        if pat.search(clean):
            return False, f"melanggar batasan konten ({pat.pattern})"
    for m in _RUPIAH_RE.finditer(clean):
        digits = m.group(1).replace(".", "").strip()
        if not digits.isdigit():
            continue
        val = int(digits)
        if val not in allowed_numbers:
            return False, f"angka tidak ada di data: Rp{m.group(1)}"
    return True, None


def render_fallback_advisor_text(data: dict[str, Any], proposal: dict[str, Any]) -> str:
    """Templat deterministik dari kode (dipakai jika LLM gagal atau angka tidak lolos verifikasi)."""
    ef = data["emergency_fund"]
    lines = [
        f"💡 Saran Keuangan — {data['period_label']}",
        "",
        (
            f"Pemasukan siklus ini tercatat {rupiah(data['salary_income'])} dengan kewajiban "
            f"cicilan & tagihan berulang {rupiah(proposal['obligations_total'])} serta budget "
            f"{rupiah(data['budget_total'])}. Saldo likuid bebas saat ini {rupiah(ef['free_liquid'])} "
            f"({ef['months_covered']}× pengeluaran rata-rata {rupiah(ef['avg_expense_per_cycle'])}). "
            f"Total sisa utang cicilan tercatat {rupiah(data['total_debt'])}."
        ),
        "",
        "Rekomendasi langkah:",
    ]
    for idx, act in enumerate(proposal["actions"], start=1):
        lines.append(f"{idx}. {act['title']} — {rupiah(act['amount'])}\n   Alasan: {act['reason']}")

    risk = (
        f"Porsi aset crypto saat ini {data['portfolio']['crypto_pct']}% dari total aset; jaga keseimbangan risiko dan likuiditas."
        if data["portfolio"]["crypto_pct"] >= 30
        else f"Dana darurat masih di bawah 1 bulan pengeluaran (kurang {rupiah(ef['shortfall_1m'])}); hindari pengeluaran impulsif."
        if ef["shortfall_1m"] > 0
        else "Disiplin terhadap batas budget menjaga sisa bebas tetap positif hingga akhir siklus."
    )
    lines += ["", f"⚠️ Risiko utama: {risk}", "", DISCLAIMER]
    return "\n".join(lines)


def _advisor_prompt(data: dict[str, Any], proposal: dict[str, Any]) -> tuple[str, list[LLMMessage]]:
    system = (
        "Kamu adalah asisten edukasi keuangan pribadi. Tulis saran keuangan hari gajian dalam bahasa "
        "Indonesia yang ringkas, jelas, dan rapi (teks polos tanpa Markdown).\n"
        "ATURAN KETAT:\n"
        "1. DILARANG mengarang angka. Semua nominal rupiah HARUS persis sama dengan angka yang ada di DATA atau USULAN.\n"
        "2. Ikuti urutan prioritas: (1) kewajiban siklus ini, (2) dana darurat minimal 1 bulan pengeluaran, "
        "(3) pelunasan utang metode snowball (sisa terkecil lebih dulu, sebutkan berapa cicilan bulanan yang bebas setelah lunas), "
        "(4) target tabungan, (5) investasi.\n"
        "3. Format wajib:\n"
        "   - Kondisi singkat: tepat 3 kalimat.\n"
        "   - 3 sampai 5 aksi dengan nominal rupiah dan alasan singkat per aksi.\n"
        "   - Satu risiko utama.\n"
        f"   - Kalimat penutup persis di akhir: {DISCLAIMER}\n"
        "4. DILARANG merekomendasikan beli/jual saham/koin/aset tertentu, dan DILARANG menyarankan utang baru, "
        "paylater, atau pinjaman untuk investasi."
    )
    user = (
        f"DATA:\n{data}\n\n"
        f"USULAN PRIORITAS DARI KODE:\n{proposal}\n\n"
        "Susun saran keuangan sesuai format dan aturan di atas."
    )
    return system, [LLMMessage(role="user", text=user)]


def advisor_reply(note: AdvisorNote) -> Reply:
    prop = note.proposal or {}
    has_actions = bool(prop.get("goal_allocations") or prop.get("budget_adjustments"))
    row: list[tuple[str, str]] = []
    if has_actions:
        row.append(("✅ Terapkan alokasi", f"fin:advok:{note.id}"))
    row.append(("💬 Tanya lebih lanjut", f"fin:advask:{note.id}"))
    return Reply(note.content, [row])


async def generate_advisor_note(
    session: AsyncSession,
    now: datetime,
    *,
    llm: LLMClient | None = None,
    cycle_start_override: date | None = None,
) -> tuple[AdvisorGeneration, bool]:
    """Buat (atau ambil yang sudah ada) AdvisorNote untuk siklus ini.
    Mengembalikan (AdvisorGeneration, is_new)."""
    cal = await svc.get_cycle_calendar(session)
    c_start = cycle_start_override or cal.cycle_start_for(now.astimezone(TZ).date())

    existing = await session.scalar(
        select(AdvisorNote).where(AdvisorNote.cycle_start == c_start)
    )
    if existing is not None:
        return AdvisorGeneration(note=existing, usage=None, used_fallback=False), False

    data = await gather_advisor_data(session, now, cycle_start_override=c_start)
    proposal = compute_proposal(data)
    allowed = collect_allowed_numbers(data, proposal)

    content: str | None = None
    usage: LLMUsage | None = None
    used_fallback = False

    if llm is not None:
        sys_p, msgs = _advisor_prompt(data, proposal)
        try:
            resp = await llm.generate(sys_p, msgs, [])
            usage = resp.usage
            ok, reason = validate_advisor_text(resp.text, allowed)
            if ok:
                content = resp.text.strip()
                if DISCLAIMER not in content:
                    content = f"{content}\n\n{DISCLAIMER}"
            else:
                log.warning("Advisor LLM output ditolak (%s), pakai fallback", reason)
        except LLMError as exc:
            log.warning("Advisor LLM gagal (%s), pakai fallback", exc)

    if content is None:
        content = render_fallback_advisor_text(data, proposal)
        used_fallback = True

    total_tok = None
    if usage is not None:
        total_tok = (usage.input_tokens or 0) + (usage.output_tokens or 0) + (usage.thinking_tokens or 0)

    note = AdvisorNote(
        cycle_start=c_start,
        content=content,
        data=data,
        proposal=proposal,
        model=usage.model if usage else "template",
        tokens=total_tok,
    )
    session.add(note)
    await session.flush()
    await record(
        session,
        module=svc.MODULE,
        action="create",
        entity="advisor_note",
        entity_id=note.id,
        snapshot={"cycle_start": c_start.isoformat(), "used_fallback": used_fallback},
        source="scheduler",
        batch_id=uuid.uuid4(),
    )
    return AdvisorGeneration(note=note, usage=usage, used_fallback=used_fallback), True


async def latest_advisor_note(session: AsyncSession) -> AdvisorNote | None:
    return await session.scalar(
        select(AdvisorNote).order_by(AdvisorNote.cycle_start.desc(), AdvisorNote.id.desc()).limit(1)
    )


async def list_advisor_notes(session: AsyncSession, *, limit: int = 12) -> list[AdvisorNote]:
    return list(
        (
            await session.scalars(
                select(AdvisorNote)
                .order_by(AdvisorNote.cycle_start.desc(), AdvisorNote.id.desc())
                .limit(limit)
            )
        ).all()
    )


def build_apply_preview(note: AdvisorNote) -> PendingRequest | None:
    prop = note.proposal or {}
    goal_allocs = prop.get("goal_allocations") or []
    budget_adjs = prop.get("budget_adjustments") or []
    if not goal_allocs and not budget_adjs:
        return None
    lines = ["✨ Terapkan saran alokasi siklus ini?"]
    for g in goal_allocs:
        lines.append(f"• Sisihkan {rupiah(g['amount'])} ke {g['goal_name']} ({g['account_name']})")
    for b in budget_adjs:
        lines.append(f"• Set budget {b['category']}: {rupiah(b['amount'])}")
    return PendingRequest(
        module=svc.MODULE,
        action="finance.apply_advisor",
        payload={"note_id": note.id},
        preview="\n".join(lines),
        confirm_label="Konfirmasi Terapkan",
    )


async def _exec_apply_advisor(
    session: AsyncSession, payload: dict[str, Any], now: datetime
) -> Reply:
    note_id = int(payload["note_id"])
    note = await session.get(AdvisorNote, note_id)
    if note is None:
        return Reply("Catatan saran tidak ditemukan.")
    prop = note.proposal or {}
    applied: list[str] = []
    skipped: list[str] = []

    for g in prop.get("goal_allocations") or []:
        try:
            goal, _, acc, new_tot, achieved = await sav_svc.allocate_to_goal(
                session,
                goal=int(g["goal_id"]),
                amount=int(g["amount"]),
                note="Alokasi otomatis dari saran hari gajian",
                now=now,
                source="telegram",
            )
            msg = f"• {goal.name}: +{rupiah(int(g['amount']))} (progres {rupiah(new_tot)}/{rupiah(goal.target_amount)})"
            if achieved:
                msg += " 🎉 Tercapai!"
            applied.append(msg)
        except svc.FinanceError as exc:
            skipped.append(f"• {g.get('goal_name', '?')}: dilewati ({exc})")

    for b in prop.get("budget_adjustments") or []:
        try:
            row, cat_name = await m6.set_budget(
                session, category=b["category"], amount=int(b["amount"]), source="telegram"
            )
            applied.append(f"• Budget {cat_name}: {rupiah(row.amount)}")
        except svc.FinanceError as exc:
            skipped.append(f"• Budget {b.get('category', '?')}: dilewati ({exc})")

    if not applied and not skipped:
        return Reply("Tidak ada alokasi yang perlu diterapkan.")
    lines = ["✅ Alokasi diterapkan:"] + applied
    if skipped:
        lines += ["", "Dilewati:"] + skipped
    return Reply("\n".join(lines))


register_executor("finance.apply_advisor", _exec_apply_advisor)
