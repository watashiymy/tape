from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from enum import Enum

from quant.market.session import Calendar


class ButtonState(Enum):
    BROKEN = "broken"
    RUNNING = "running"
    BUSY_OTHER = "busy_other"
    FAILED_START = "failed_start"
    FAILED_UPDATE = "failed_update"
    NEVER = "never"
    UPDATE = "update"
    NOT_READY = "not_ready"
    UP_TO_DATE = "up_to_date"


def missing_days(snapshot_dates: list[date], calendar: Calendar | None, permanent: set[date],
                 now: datetime, ready: time, window: int) -> list[date] | None:
    """日历不覆盖今天时返回 None（不知道缺不缺），和「不缺」的空列表不是一回事。"""
    today = now.date()
    if calendar is None or not calendar.covers(today):
        return None
    last_done = today if (calendar.is_trading(today) and now.time() >= ready) \
        else calendar.previous_trading_day(today)
    if last_done is None:
        return []
    have = set(snapshot_dates)
    in_window = sorted(d for d in calendar.trading if d <= last_done)[-window:]
    return sorted(d for d in in_window if d not in have and d not in permanent)


def button_state(*, state_broken: bool, running: bool, busy_other: bool, last_failed: bool,
                 snapshot_dates: list[date], calendar: Calendar | None, permanent: set[date],
                 now: datetime, ready: time, window: int) -> ButtonState:
    if state_broken:
        return ButtonState.BROKEN
    if running:
        return ButtonState.RUNNING
    if busy_other:
        return ButtonState.BUSY_OTHER
    if last_failed:
        return ButtonState.FAILED_START if not snapshot_dates else ButtonState.FAILED_UPDATE
    if not snapshot_dates:
        return ButtonState.NEVER
    missing = missing_days(snapshot_dates, calendar, permanent, now, ready, window)
    if missing is None:
        return ButtonState.UPDATE  # 不知道缺不缺，给按钮让任务自己判断
    if missing:
        return ButtonState.UPDATE
    today = now.date()
    if calendar.is_trading(today) and now.time() < ready and today not in set(snapshot_dates):
        return ButtonState.NOT_READY
    return ButtonState.UP_TO_DATE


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
