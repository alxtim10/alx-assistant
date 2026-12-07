from __future__ import annotations

from datetime import datetime

import pytest

from app.modules.finance.fmt import TZ
from app.modules.finance.periods import resolve_period


def test_this_cycle_before_payday():
    # 7 Des 2026 dengan payday 25 -> 25 Nov s.d. 24 Des
    now = datetime(2026, 12, 7, 15, 0, tzinfo=TZ)
    p = resolve_period("this_cycle", now, payday_day=25)
    assert p.start == datetime(2026, 11, 25, 0, 0, tzinfo=TZ)
    assert p.end == datetime(2026, 12, 25, 0, 0, tzinfo=TZ)
    assert p.label == "Siklus 25 Nov - 24 Des"


def test_this_cycle_on_payday():
    # 25 Des 2026 -> siklus baru 25 Des s.d. 24 Jan
    now = datetime(2026, 12, 25, 9, 0, tzinfo=TZ)
    p = resolve_period("this_cycle", now, payday_day=25)
    assert p.start == datetime(2026, 12, 25, 0, 0, tzinfo=TZ)
    assert p.end == datetime(2027, 1, 25, 0, 0, tzinfo=TZ)
    assert p.label == "Siklus 25 Des - 24 Jan"


def test_last_cycle():
    now = datetime(2026, 12, 7, 15, 0, tzinfo=TZ)
    p = resolve_period("last_cycle", now, payday_day=25)
    assert p.start == datetime(2026, 10, 25, 0, 0, tzinfo=TZ)
    assert p.end == datetime(2026, 11, 25, 0, 0, tzinfo=TZ)
    assert p.label == "Siklus 25 Okt - 24 Nov"


def test_calendar_month():
    now = datetime(2026, 12, 7, 15, 0, tzinfo=TZ)
    p = resolve_period("month:2026-11", now, payday_day=25)
    assert p.start == datetime(2026, 11, 1, 0, 0, tzinfo=TZ)
    assert p.end == datetime(2026, 12, 1, 0, 0, tzinfo=TZ)
    assert p.label == "Nov 2026"


def test_range_and_invalid():
    now = datetime(2026, 12, 7, 15, 0, tzinfo=TZ)
    p = resolve_period("range:2026-12-01..2026-12-07", now, payday_day=25)
    assert p.start == datetime(2026, 12, 1, 0, 0, tzinfo=TZ)
    assert p.end == datetime(2026, 12, 8, 0, 0, tzinfo=TZ)

    with pytest.raises(ValueError):
        resolve_period("month:2026-13", now, payday_day=25)
    with pytest.raises(ValueError):
        resolve_period("range:2026-12-10..2026-12-01", now, payday_day=25)
    with pytest.raises(ValueError):
        resolve_period("invalid", now, payday_day=25)
