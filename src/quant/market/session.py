from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import Enum

AUCTION_START = time(9, 14)
AUCTION_END = time(9, 25)
OPEN = time(9, 30)
LUNCH_START = time(11, 30)
LUNCH_END = time(13, 0)
CLOSE = time(15, 0)
# 东财的涨跌分布收盘后还会变动约 20 分钟，15:30 之后才算定稿。
CLOSE_CUTOFF = time(15, 30)
# 过了这个点，数据源给的日期还是旧的，才判定今天休市。
NON_TRADING_CUTOFF = time(9, 45)
CONTINUOUS = ((time(9, 31), LUNCH_START), (time(13, 1), time(14, 57)))
STALE_MINUTE_S = 180
# 最长的一次休市：从节前最后一个交易日数到节后开市那天是 11 个自然日。
LONGEST_BREAK_DAYS = 11
STALE_QUOTE_S = 120

LIVE_INTERVAL_S, TICK_INTERVAL_S = 30, 60
SHORT_TTL_S, LONG_TTL_S = 25, 600


class TradeDay(Enum):
    TRADING = "trading"
    NON_TRADING = "non_trading"
    UNKNOWN = "unknown"


class State(Enum):
    CLOSED_DAY = "closed_day"  # 休市（非交易日）
    PRE_OPEN = "pre_open"
    AUCTION = "auction"
    WAIT_OPEN = "wait_open"
    TRADING = "trading"
    LUNCH = "lunch"
    CLOSED = "closed"  # 已收盘
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Calendar:
    """只在 first 到 last 之间有效；范围外的日子要当作「未知」，不能当作休市。"""
    first: date
    last: date
    trading: frozenset[date]

    def covers(self, day: date) -> bool:
        return self.first <= day <= self.last

    def is_trading(self, day: date) -> bool:
        return day in self.trading

    def previous_trading_day(self, day: date) -> date | None:
        d = day - timedelta(days=1)
        while d >= self.first:
            if d in self.trading:
                return d
            d -= timedelta(days=1)
        return None


@dataclass(frozen=True)
class Decision:
    state: State
    interval_s: int
    cache_ttl: int


def trade_day(today: date, calendar: Calendar | None, source_ok: bool,
              source_date: date | None, now_t: time,
              cutoff: time = NON_TRADING_CUTOFF) -> TradeDay:
    if today.weekday() >= 5:
        return TradeDay.NON_TRADING
    if calendar is not None and calendar.covers(today):
        return TradeDay.TRADING if calendar.is_trading(today) else TradeDay.NON_TRADING
    if source_ok and source_date is not None:
        if source_date == today:
            return TradeDay.TRADING
        if source_date < today and now_t >= cutoff:
            return TradeDay.NON_TRADING
    return TradeDay.UNKNOWN


def last_closed_day(now: datetime, calendar: Calendar | None, ready: time) -> date | None:
    """收盘数据应该已经发布的最近一个交易日。日历不覆盖今天时返回 None，意思是不知道。"""
    today = now.date()
    if calendar is None or not calendar.covers(today):
        return None
    if calendar.is_trading(today) and now.time() >= ready:
        return today
    return calendar.previous_trading_day(today)


def guess_closed_day(now: datetime, ready: time) -> date:
    """没有日历时按工作日猜，碰上节假日会猜晚。"""
    day = now.date() - timedelta(days=now.time() < ready)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def weekdays_between(after: date, upto: date) -> int:
    return sum((after + timedelta(days=i)).weekday() < 5 for i in range(1, (upto - after).days + 1))


def bars_behind(updated: date, now: datetime, calendar: Calendar | None, ready: time) -> bool:
    expected = last_closed_day(now, calendar, ready)
    if expected is not None:
        return updated < expected
    # 没有日历就分不清是没更新还是在放假，只有比最长的休市还久才敢说旧。
    return (now.date() - updated).days > LONGEST_BREAK_DAYS


def _clock_row(now_t: time) -> tuple[State, int, int]:
    if now_t < AUCTION_START:
        return State.PRE_OPEN, TICK_INTERVAL_S, LONG_TTL_S
    if now_t < AUCTION_END:
        return State.AUCTION, LIVE_INTERVAL_S, SHORT_TTL_S
    if now_t < OPEN:
        return State.WAIT_OPEN, LIVE_INTERVAL_S, SHORT_TTL_S
    if now_t < LUNCH_START:
        return State.TRADING, LIVE_INTERVAL_S, SHORT_TTL_S
    if now_t < LUNCH_END:
        return State.LUNCH, TICK_INTERVAL_S, LONG_TTL_S
    if now_t < CLOSE:
        return State.TRADING, LIVE_INTERVAL_S, SHORT_TTL_S
    if now_t < CLOSE_CUTOFF:
        return State.CLOSED, TICK_INTERVAL_S, SHORT_TTL_S
    return State.CLOSED, TICK_INTERVAL_S, LONG_TTL_S


def decide(now: datetime, td: TradeDay) -> Decision:
    if td is TradeDay.NON_TRADING:
        return Decision(State.CLOSED_DAY, TICK_INTERVAL_S, LONG_TTL_S)
    state, interval, ttl = _clock_row(now.time())
    if td is TradeDay.UNKNOWN:
        state = State.UNKNOWN
    return Decision(state, interval, ttl)


def in_continuous_auction(now_t: time) -> bool:
    return any(a <= now_t < b for a, b in CONTINUOUS)


def is_stale(now: datetime, state: State, last_point: datetime | None,
             quote_ts: datetime | None) -> bool:
    """只在连续竞价时判断：其余时段数据本来就停着，收盘后腾讯、新浪的时间戳又跟着请求时刻走，看不出新旧。
    last_point 要带日期：只给时刻的话，昨天的点会被当成今天的。
    """
    if state is not State.TRADING or not in_continuous_auction(now.time()):
        return False
    if last_point is not None:
        # 分时点按那一分钟的结束时刻标注，所以要减一分钟。
        point = last_point - timedelta(minutes=1)
        return (now - point).total_seconds() > STALE_MINUTE_S
    if quote_ts is not None:
        return (now - quote_ts).total_seconds() > STALE_QUOTE_S
    return False


_LIVE_STATES = frozenset({State.AUCTION, State.WAIT_OPEN, State.TRADING})


def is_live(state: State) -> bool:
    return state in _LIVE_STATES


def allow_cross_day(state: State) -> bool:
    return state not in _LIVE_STATES


def stamp_kind(state: State) -> str:
    if state is State.LUNCH:
        return "minute"
    if state in _LIVE_STATES:
        return "quote"
    # 收盘后腾讯、新浪的时间戳跟着请求时刻走，不能当作数据时刻显示。
    return "date"


def sealed_at_close(state: State, block_day: date | None, today: date) -> bool:
    if state in (State.CLOSED, State.CLOSED_DAY):
        return True
    # 盘前显示的可能是上一交易日的数据，那也是收盘后的结果。
    return block_day is not None and block_day != today


def expected_trade_day(source_date: date | None, calendar: Calendar | None, now_t: time,
                       last_known: date | None, *, today: date) -> date | None:
    if source_date is not None:
        return source_date
    if calendar is not None and calendar.covers(today):
        if calendar.is_trading(today) and now_t >= AUCTION_START:
            return today
        prev = calendar.previous_trading_day(today)
        if prev is not None:
            return prev
    return last_known
