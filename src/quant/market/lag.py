from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time

from quant.market.session import Calendar, bars_behind, last_closed_day


@dataclass(frozen=True)
class Lag:
    """bars 为 None：日历不覆盖今天，算不出落后几个交易日，只知道过去了几天。"""
    bars: int | None
    days: int
    old: bool
    at_least: bool = False  # 数据比日历还早，实际落后的比 bars 多


def measure(updated: date, now: datetime, calendar: Calendar | None, ready: time) -> Lag:
    days = max(0, (now.date() - updated).days)
    expected = last_closed_day(now, calendar, ready)
    if expected is None:
        return Lag(None, days, bars_behind(updated, now, calendar, ready))
    bars = sum(updated < day <= expected for day in calendar.trading)
    return Lag(bars, days, bars > 0, at_least=bars > 0 and updated < calendar.first)
