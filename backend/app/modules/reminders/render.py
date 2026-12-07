"""Teks card & balasan modul Reminders (teks polos)."""
from __future__ import annotations

from datetime import datetime

from app.core.contracts import Reply
from app.modules.finance.fmt import d_mon, d_mon_year
from app.modules.reminders import service as svc
from app.modules.reminders.models import Reminder

PREFIX = "rem"


def cb(*parts: object) -> str:
    return ":".join([PREFIX, *[str(p) for p in parts]])


def card_buttons(r: Reminder) -> list[list[tuple[str, str]]]:
    pause_label = "▶️ Resume" if r.status == "paused" else "⏸ Pause"
    return [[("✏️ Ubah", cb("edit", r.id)), (pause_label, cb("pause", r.id)), ("🗑 Hapus", cb("del", r.id))]]


def _next_line(r: Reminder, now: datetime) -> str:
    occ = svc.next_occurrences(r, now, count=3)
    if not occ:
        return "Berikutnya: -"
    if r.schedule_type == "once":
        dt = occ[0]
        return f"Berikutnya: {d_mon_year(dt.date())} {dt:%H:%M} WIB"
    return "Berikutnya: " + " · ".join(d_mon(d.date()) for d in occ)


def created_card(r: Reminder, now: datetime, *, header: str = "⏰ Reminder dibuat") -> Reply:
    sched = svc.human_schedule(r.schedule_type, r.run_at, r.cron_expr)
    status_tag = " [PAUSED]" if r.status == "paused" else ""
    lines = [
        f'{header}: "{r.title}"{status_tag}',
        sched,
        f"{_next_line(r, now)}                       #r{r.id}",
    ]
    if r.message and r.message != r.title:
        lines.insert(1, r.message)
    return Reply("\n".join(lines), card_buttons(r))


def fired_reply(r: Reminder) -> Reply:
    lines = [f"⏰ Reminder #r{r.id}", r.title]
    if r.message and r.message != r.title:
        lines.append(r.message)
    buttons = [
        [
            ("✅ Done", cb("done", r.id)),
            ("⏱ 10m", cb("s10", r.id)),
            ("⏱ 1j", cb("s60", r.id)),
            ("📅 Besok", cb("stom", r.id)),
        ]
    ]
    return Reply("\n".join(lines), buttons)


def list_text(reminders: list[Reminder], now: datetime) -> str:
    if not reminders:
        return "Belum ada reminder aktif."
    lines = ["⏰ Daftar reminder:"]
    for r in reminders:
        sched = svc.human_schedule(r.schedule_type, r.run_at, r.cron_expr)
        status = " (paused)" if r.status == "paused" else ""
        nxt = svc.next_occurrences(r, now, count=1)
        nxt_str = f"{d_mon_year(nxt[0].date())} {nxt[0]:%H:%M}" if nxt else "-"
        lines.append(f"• #r{r.id} {r.title}{status}\n  {sched} · berikut: {nxt_str}")
    return "\n".join(lines)
