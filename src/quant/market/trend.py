from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from quant.market.session import Calendar


def missing_days(day: date, snapshot_dates: Iterable[date], calendar: Calendar,
                 permanent: set[date], window: int) -> list[date]:
    """到 day 为止的 window 个交易日里，还能补上却没有数据的日子。"""
    have = set(snapshot_dates)
    recent = sorted(d for d in calendar.trading if d <= day)[-window:]
    return [d for d in recent if d not in have and d not in permanent]


@dataclass(frozen=True)
class Shortfall:
    """分母为 0 的卡片还差多少。short：还能补上；gap：回看期里有永久缺口，要等窗口滚过去。
    count 在 short 时是还差的天数，在 gap 时是还要等的交易日数。
    """
    kind: str
    count: int
    gap_days: tuple[date, ...] = ()


def shortfall(n: int, asof: date, calendar: Calendar | None, have: set[date],
              permanent: set[date]) -> Shortfall:
    if calendar is None or not calendar.covers(asof):
        return Shortfall("short", max(1, n - len({d for d in have if d <= asof})))
    recent = sorted(d for d in calendar.trading if d <= asof)[-n:]
    gaps = tuple(d for d in recent if d in permanent)
    if gaps:
        # 要等窗口滚过最新的永久缺口；它之后已有快照的日子可以抵掉。
        after = sum(1 for d in recent if d > gaps[-1] and d in have)
        return Shortfall("gap", n - after, gaps)
    missing = sum(1 for d in recent if d not in have) + max(0, n - len(recent))
    return Shortfall("short", max(1, missing))
