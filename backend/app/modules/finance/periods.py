"""Periode laporan. 'Bulan' di finance = siklus gajian (hari gajian efektif: payday_day,
maju ke hari kerja sebelumnya kalau jatuh di Sabtu/Minggu/libur nasional/cuti bersama),
kecuali pengguna menyebut nama bulan (`month:YYYY-MM`)."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache

import holidays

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


@lru_cache(maxsize=16)
def _id_holidays(year: int):
    return holidays.country_holidays("ID", years=[year - 1, year, year + 1])


@dataclass(frozen=True)
class PaydayCalendar:
    payday_day: int = 25
    extra_holidays: frozenset[date] = field(default_factory=frozenset)
    use_holidays: bool = True

    def is_holiday(self, d: date) -> bool:
        if d.weekday() >= 5:  # Sabtu=5, Minggu=6
            return True
        if d in self.extra_holidays:
            return True
        if self.use_holidays and d in _id_holidays(d.year):
            return True
        return False

    def effective_payday(self, year: int, month: int) -> date:
        """Hari gajian efektif untuk (year, month): maju ke hari kerja sebelumnya bila libur."""
        d = _day_in_month(year, month, self.payday_day)
        if not self.use_holidays and not self.extra_holidays:
            return d
        for _ in range(15):
            if not self.is_holiday(d):
                return d
            d -= timedelta(days=1)
        return d

    def cycle_start_for(self, d: date) -> date:
        """Hari gajian efektif terakhir yang <= d."""
        eff_this = self.effective_payday(d.year, d.month)
        if d >= eff_this:
            return eff_this
        y, m = _shift_month(d.year, d.month, -1)
        return self.effective_payday(y, m)

    def cycle_bounds(self, start: date) -> tuple[date, date]:
        """(start, next_start) untuk siklus yang dimulai di `start`."""
        cand = self.effective_payday(start.year, start.month)
        if cand > start:
            return start, cand
        y, m = _shift_month(start.year, start.month, 1)
        nxt = self.effective_payday(y, m)
        if nxt <= start:
            y2, m2 = _shift_month(y, m, 1)
            nxt = self.effective_payday(y2, m2)
        return start, nxt

    def shift_cycle(self, start: date, delta: int) -> date:
        """Geser `delta` siklus dari `start` (negatif = ke belakang, positif = ke depan)."""
        cur = start
        if delta > 0:
            for _ in range(delta):
                _, cur = self.cycle_bounds(cur)
        elif delta < 0:
            for _ in range(-delta):
                cur = self.cycle_start_for(cur - timedelta(days=1))
        return cur

    def is_effective_payday(self, d: date) -> bool:
        """True jika `d` adalah hari gajian efektif (berdasarkan effective_payday bulan itu / berikutnya)."""
        if self.effective_payday(d.year, d.month) == d:
            return True
        ny, nm = _shift_month(d.year, d.month, 1)
        return self.effective_payday(ny, nm) == d

    def salary_target_cycle_start(self, d: date) -> date:
        """Siklus tujuan untuk income Salary pada tanggal `d`:
        kalau `d` berada dalam rentang [next_eff - 3 hari, next_eff], dihitung untuk siklus baru."""
        cur = self.cycle_start_for(d)
        _, nxt = self.cycle_bounds(cur)
        if d >= nxt - timedelta(days=3):
            return nxt
        return cur


def _as_calendar(payday_or_cal: int | PaydayCalendar) -> PaydayCalendar:
    if isinstance(payday_or_cal, PaydayCalendar):
        return payday_or_cal
    return PaydayCalendar(payday_day=payday_or_cal, use_holidays=False)


def cycle_start_for(d: date, payday_or_cal: int | PaydayCalendar) -> date:
    """Hari gajian terakhir yang <= d."""
    return _as_calendar(payday_or_cal).cycle_start_for(d)


def cycle_bounds(start: date, payday_or_cal: int | PaydayCalendar) -> tuple[date, date]:
    """(start, next_start) untuk siklus yang dimulai di `start`."""
    return _as_calendar(payday_or_cal).cycle_bounds(start)


def _at(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=TZ)


def _cycle_period(start: date, cal: PaydayCalendar) -> Period:
    s, nxt = cal.cycle_bounds(start)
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


def resolve_period(spec: str, now: datetime, payday_day: int | PaydayCalendar) -> Period:
    spec = validate_period_spec(spec)
    cal = _as_calendar(payday_day)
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
        return _cycle_period(cal.cycle_start_for(today), cal)
    if spec == "last_cycle":
        cur = cal.cycle_start_for(today)
        prev = cal.cycle_start_for(cur - timedelta(days=1))
        return _cycle_period(prev, cal)
    m = _MONTH_RE.match(spec)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        ny, nm = _shift_month(y, mo, 1)
        return Period(_at(date(y, mo, 1)), _at(date(ny, nm, 1)), f"{MONTHS[mo - 1]} {y}")
    r = _RANGE_RE.match(spec)
    assert r
    a, b = date.fromisoformat(r.group(1)), date.fromisoformat(r.group(2))
    return Period(_at(a), _at(b + timedelta(days=1)), f"{d_mon(a)} - {d_mon(b)}")
