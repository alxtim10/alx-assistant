"""Periode laporan. 'Bulan' di finance = siklus gajian (payday_day), kecuali pengguna
menyebut nama bulan, yang berarti bulan kalender (`month:YYYY-MM`)."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.modules.finance.fmt import MONTHS, TZ, d_mon

PERIOD_HELP = (
    "today | yesterday | this_week | this_cycle | last_cycle | month:YYYY-MM "
    "| range:YYYY-MM-DD..YYYY-MM-DD"
)
_NAMED = {"today", "yesterday", "this_week", "this_cycle", "last_cycle"}
_MONTH_RE = re.compile(r"^month:(\d{4})-(\d{2})$")
_RANGE_RE = re.compile(r"^range:(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")


@dataclass(frozen=True)
class Period:
    start: datetime  # inklusif
    end: datetime  # eksklusif
    label: str


def _day_in_month(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


def cycle_start_for(d: date, payday_day: int) -> date:
    """Tanggal gajian terakhir yang <= d."""
    this = _day_in_month(d.year, d.month, payday_day)
    if d >= this:
        return this
    y, m = _shift_month(d.year, d.month, -1)
    return _day_in_month(y, m, payday_day)


def cycle_bounds(start: date, payday_day: int) -> tuple[date, date]:
    """(start, next_start) untuk siklus yang dimulai di `start`."""
    y, m = _shift_month(start.year, start.month, 1)
    return start, _day_in_month(y, m, payday_day)


def _at(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=TZ)


def _cycle_period(start: date, payday_day: int) -> Period:
    s, nxt = cycle_bounds(start, payday_day)
    last = nxt - timedelta(days=1)
    return Period(_at(s), _at(nxt), f"Siklus {d_mon(s)} - {d_mon(last)}")


def validate_period_spec(spec: str) -> str:
    spec = spec.strip().lower()
    if spec in _NAMED:
        return spec
    m = _MONTH_RE.match(spec)
    if m and 1 <= int(m.group(2)) <= 12:
        return spec
    r = _RANGE_RE.match(spec)
    if r:
        a, b = date.fromisoformat(r.group(1)), date.fromisoformat(r.group(2))
        if a <= b:
            return spec
    raise ValueError(f"period tidak valid: {spec!r}. Pilihan: {PERIOD_HELP}")


def resolve_period(spec: str, now: datetime, payday_day: int) -> Period:
    spec = validate_period_spec(spec)
    today = now.astimezone(TZ).date()
    if spec == "today":
        return Period(_at(today), _at(today + timedelta(days=1)), f"Hari ini ({d_mon(today)})")
    if spec == "yesterday":
        y = today - timedelta(days=1)
        return Period(_at(y), _at(today), f"Kemarin ({d_mon(y)})")
    if spec == "this_week":
        mon = today - timedelta(days=today.weekday())
        sun = mon + timedelta(days=6)
        return Period(_at(mon), _at(sun + timedelta(days=1)), f"Minggu {d_mon(mon)} - {d_mon(sun)}")
    if spec == "this_cycle":
        return _cycle_period(cycle_start_for(today, payday_day), payday_day)
    if spec == "last_cycle":
        cur = cycle_start_for(today, payday_day)
        prev = cycle_start_for(cur - timedelta(days=1), payday_day)
        return _cycle_period(prev, payday_day)
    m = _MONTH_RE.match(spec)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        ny, nm = _shift_month(y, mo, 1)
        return Period(_at(date(y, mo, 1)), _at(date(ny, nm, 1)), f"{MONTHS[mo - 1]} {y}")
    r = _RANGE_RE.match(spec)
    assert r
    a, b = date.fromisoformat(r.group(1)), date.fromisoformat(r.group(2))
    return Period(_at(a), _at(b + timedelta(days=1)), f"{d_mon(a)} - {d_mon(b)}")
