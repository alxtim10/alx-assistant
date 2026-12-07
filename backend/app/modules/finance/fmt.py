from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Jakarta")
MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


def rupiah(n: int) -> str:
    """12345 -> 'Rp12.345'; negatif -> '-Rp12.345'."""
    s = f"{abs(int(n)):,}".replace(",", ".")
    return f"-Rp{s}" if n < 0 else f"Rp{s}"


def signed_rupiah(n: int) -> str:
    return f"+{rupiah(n)}" if n > 0 else rupiah(n)


def d_mon(d: date) -> str:
    """7 Des"""
    return f"{d.day} {MONTHS[d.month - 1]}"


def d_mon_year(d: date) -> str:
    """7 Des 2026"""
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def mon_year(d: date) -> str:
    """Des 2026"""
    return f"{MONTHS[d.month - 1]} {d.year}"


def when_label(dt: datetime, now: datetime) -> str:
    """'Hari ini 12:40' / 'Kemarin 09:10' / '3 Des 18:00' (zona Jakarta)."""
    dt = dt.astimezone(TZ)
    today = now.astimezone(TZ).date()
    delta = (today - dt.date()).days
    hhmm = dt.strftime("%H:%M")
    if delta == 0:
        return f"Hari ini {hhmm}"
    if delta == 1:
        return f"Kemarin {hhmm}"
    return f"{d_mon(dt.date())} {hhmm}"
