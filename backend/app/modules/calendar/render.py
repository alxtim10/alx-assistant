"""Renderer card dan teks agenda Google Calendar (teks polos tanpa Markdown)."""
from __future__ import annotations

from datetime import datetime

from app.core.contracts import Reply
from app.modules.calendar.client import CalendarEvent
from app.modules.finance.fmt import MONTHS, TZ, d_mon_year

DAYS_ID = ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")

PREFIX = "cal"


def cb(*parts: object) -> str:
    return ":".join([PREFIX, *[str(p) for p in parts]])


def _format_event_time(ev: CalendarEvent) -> str:
    if ev.all_day:
        try:
            d = datetime.fromisoformat(ev.start[:10]).date()
            return f"Sepanjang hari · {DAYS_ID[d.weekday()]}, {d_mon_year(d)}"
        except ValueError:
            return f"Sepanjang hari · {ev.start}"
    try:
        s = datetime.fromisoformat(ev.start).astimezone(TZ)
        e = datetime.fromisoformat(ev.end).astimezone(TZ)
        day_lbl = f"{DAYS_ID[s.weekday()]}, {s.day} {MONTHS[s.month - 1]} {s.year}"
        if s.date() == e.date():
            return f"{day_lbl} · {s:%H:%M}–{e:%H:%M}"
        return f"{s:%d/%m %H:%M} – {e:%d/%m %H:%M}"
    except ValueError:
        return f"{ev.start} – {ev.end}"


def event_line(ev: CalendarEvent) -> str:
    if ev.all_day:
        when = "Sepanjang hari"
    else:
        try:
            s = datetime.fromisoformat(ev.start).astimezone(TZ)
            e = datetime.fromisoformat(ev.end).astimezone(TZ)
            when = f"{s:%H:%M}–{e:%H:%M}"
        except ValueError:
            when = ev.start
    loc = f" · {ev.location}" if ev.location else (f" · {ev.meet_link}" if ev.meet_link else "")
    return f"• {when}  {ev.summary}{loc}  [{ev.id}]"


def event_card(ev: CalendarEvent, *, prefix: str = "📅") -> Reply:
    lines = [f"{prefix} {ev.summary}", _format_event_time(ev)]
    place = ev.location or ev.meet_link
    if place:
        lines.append(f"📍 {place}")
    buttons = [[("✏️ Ubah", cb("e", ev.id)), ("🗑 Hapus", cb("d", ev.id))]]
    return Reply("\n".join(lines), buttons)


def agenda_text(events: list[CalendarEvent], *, heading: str) -> str:
    if not events:
        return f"{heading}\nTidak ada agenda terjadwal."
    lines = [heading]
    lines.extend(event_line(ev) for ev in events)
    return "\n".join(lines)


def free_slots_text(slots: list[tuple[datetime, datetime]], duration_minutes: int) -> str:
    if not slots:
        return f"Tidak ada slot kosong minimal {duration_minutes} menit di rentang waktu tersebut."
    lines = [f"🟢 Slot kosong (>= {duration_minutes} menit):"]
    for s, e in slots:
        sw = s.astimezone(TZ)
        ew = e.astimezone(TZ)
        day_lbl = f"{DAYS_ID[sw.weekday()]}, {sw.day} {MONTHS[sw.month - 1]}"
        lines.append(f"• {day_lbl}  {sw:%H:%M}–{ew:%H:%M}")
    return "\n".join(lines)
