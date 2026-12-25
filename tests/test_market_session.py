from datetime import date, datetime, time, timedelta

import pytest

from quant import market
from quant.market import session
from quant.market.session import Calendar, State, TradeDay

WED = date(2026, 9, 23)
SAT = date(2026, 9, 26)
CAL = Calendar(first=date(2026, 9, 1), last=date(2026, 10, 31),
               trading=frozenset({date(2026, 9, 21), date(2026, 9, 22), date(2026, 9, 23),
                                  date(2026, 9, 24), date(2026, 9, 28)}))


def at(h, m, s=0, day=WED):
    return datetime.combine(day, time(h, m, s))


@pytest.mark.parametrize("today,cal,ok,src,now_t,expect", [
    (SAT, None, True, SAT, time(10, 0), TradeDay.NON_TRADING),  # 周末一律休市
    (date(2026, 9, 25), CAL, True, WED, time(10, 0), TradeDay.NON_TRADING),  # 日历说中秋休市
    (WED, CAL, False, None, time(10, 0), TradeDay.TRADING),  # 日历说是交易日，请求失败也算
    (WED, None, True, WED, time(9, 20), TradeDay.TRADING),  # 源日期就是今天
    (WED, None, True, date(2026, 9, 22), time(9, 20), TradeDay.UNKNOWN),  # 还没到截止时刻，源日期旧不下结论
    (WED, None, True, date(2026, 9, 22), time(9, 46), TradeDay.NON_TRADING),  # 过了截止时刻还是旧日期，判休市
    (WED, None, False, None, time(9, 46), TradeDay.UNKNOWN),  # 请求失败不计入
    (date(2026, 11, 5), CAL, True, None, time(9, 46), TradeDay.UNKNOWN),  # 日历不覆盖这一天，源也没给日期
])
def test_trade_day_chain(today, cal, ok, src, now_t, expect):
    assert session.trade_day(today, cal, ok, src, now_t) is expect


def test_calendar_covers_only_its_own_range():
    assert CAL.covers(date(2026, 9, 25)) and not CAL.covers(date(2026, 11, 5))
    assert CAL.is_trading(WED) and not CAL.is_trading(date(2026, 9, 25))


@pytest.mark.parametrize("now,td,expect,interval,ttl", [
    (at(10, 0, day=SAT), TradeDay.NON_TRADING, State.CLOSED_DAY, 60, 600),
    (at(8, 50), TradeDay.TRADING, State.PRE_OPEN, 60, 600),
    (at(9, 14), TradeDay.TRADING, State.AUCTION, 30, 25),
    (at(9, 26), TradeDay.TRADING, State.WAIT_OPEN, 30, 25),
    (at(9, 30), TradeDay.TRADING, State.TRADING, 30, 25),
    (at(11, 30, 0), TradeDay.TRADING, State.LUNCH, 60, 600),
    (at(12, 59, 59), TradeDay.TRADING, State.LUNCH, 60, 600),
    (at(13, 0), TradeDay.TRADING, State.TRADING, 30, 25),
    (at(14, 59, 59), TradeDay.TRADING, State.TRADING, 30, 25),
    (at(15, 0), TradeDay.TRADING, State.CLOSED, 60, 25),
    (at(15, 29, 59), TradeDay.TRADING, State.CLOSED, 60, 25),
    (at(15, 30), TradeDay.TRADING, State.CLOSED, 60, 600),
    (at(20, 0), TradeDay.TRADING, State.CLOSED, 60, 600),
    (at(10, 0), TradeDay.UNKNOWN, State.UNKNOWN, 30, 25),
    (at(20, 0), TradeDay.UNKNOWN, State.UNKNOWN, 60, 600),
])
def test_state_table(now, td, expect, interval, ttl):
    d = session.decide(now, td)
    assert (d.state, d.interval_s, d.cache_ttl) == (expect, interval, ttl)


def test_non_trading_day_overrides_every_clock_row():
    for h in (9, 10, 12, 14, 16):
        assert session.decide(at(h, 15, day=SAT), TradeDay.NON_TRADING).state is State.CLOSED_DAY


@pytest.mark.parametrize("a,b,changes", [
    (at(11, 29, 50), at(11, 30, 20), True),
    (at(12, 59, 50), at(13, 0, 20), True),
    (at(8, 59), at(9, 14, 30), True),
    (at(20, 0), at(9, 15, day=date(2026, 9, 24)), True),
    (at(10, 0), at(10, 0, 30), False),
])
def test_transitions_change_the_decision(a, b, changes):
    da, db = session.decide(a, TradeDay.TRADING), session.decide(b, TradeDay.TRADING)
    assert (da != db) is changes


def test_stale_by_last_minute_point():
    # 分时点按分钟的结束时刻标：10:00 那一点的数据只新到 09:59，到 10:02:00 正好落后 180 秒。
    assert session.is_stale(at(10, 2, 1), State.TRADING, at(10, 0), None) is True
    assert session.is_stale(at(10, 2, 0), State.TRADING, at(10, 0), None) is False


def test_stale_falls_back_to_quote_timestamp_when_no_minute():
    assert session.is_stale(at(10, 3, 0), State.TRADING, None, at(10, 0, 59)) is True
    assert session.is_stale(at(10, 1, 0), State.TRADING, None, at(10, 0, 0)) is False


def test_stale_direction_is_not_reversed():
    assert session.is_stale(at(10, 0), State.TRADING, at(10, 5), None) is False


def test_stale_last_point_from_a_previous_day_is_always_stale():
    yesterday_close = datetime.combine(WED, time(15, 0))
    next_day_935 = datetime.combine(date(2026, 9, 24), time(9, 35))
    assert session.is_stale(next_day_935, State.TRADING, yesterday_close, None) is True


@pytest.mark.parametrize("now", [at(9, 20), at(9, 30, 30), at(12, 0), at(14, 58), at(15, 10)])
def test_stale_is_only_judged_in_continuous_auction(now):
    assert session.is_stale(now, State.TRADING, at(9, 0), at(9, 0)) is False


@pytest.mark.parametrize("state", [s for s in State if s is not State.TRADING])
def test_stale_is_only_judged_while_trading(state):
    hour_old = at(10, 15) - timedelta(hours=1)
    assert session.is_stale(at(10, 15), state, hour_old, hour_old) is False


def test_stale_while_trading_is_the_positive_control():
    hour_old = at(10, 15) - timedelta(hours=1)
    assert session.is_stale(at(10, 15), State.TRADING, hour_old, hour_old) is True


def test_stale_quote_ts_boundary_at_exactly_120s():
    assert session.is_stale(at(10, 2, 0), State.TRADING, None, at(10, 0, 0)) is False
    assert session.is_stale(at(10, 2, 1), State.TRADING, None, at(10, 0, 0)) is True


def test_in_continuous_auction_boundary_at_lunch_end():
    assert session.in_continuous_auction(time(13, 0)) is False
    assert session.in_continuous_auction(time(13, 1)) is True


def test_clock_row_boundary_at_auction_end():
    state, _, _ = session._clock_row(time(9, 25, 0))
    assert state is State.WAIT_OPEN


def test_trade_day_boundary_at_non_trading_cutoff():
    assert session.trade_day(WED, None, True, date(2026, 9, 22), time(9, 45, 0)) is TradeDay.NON_TRADING


def test_expected_trade_day_order():
    e = session.expected_trade_day
    assert e(WED, CAL, time(10, 0), None, today=WED) == WED
    assert e(None, CAL, time(10, 0), None, today=WED) == WED
    assert e(None, CAL, time(9, 0), None, today=WED) == date(2026, 9, 22)
    assert e(None, None, time(10, 0), date(2026, 9, 22), today=WED) == date(2026, 9, 22)
    assert e(None, None, time(10, 0), None, today=WED) is None


def test_expected_trade_day_falls_back_to_last_known_when_calendar_has_no_earlier_day():
    cal = Calendar(first=WED, last=date(2026, 10, 31), trading=frozenset())
    last_known = date(2026, 9, 20)
    assert session.expected_trade_day(None, cal, time(10, 0), last_known, today=WED) == last_known


PAGE_RULES = [
    (State.CLOSED_DAY, True, False, "date"),
    (State.PRE_OPEN, True, False, "date"),
    (State.AUCTION, False, True, "quote"),
    (State.WAIT_OPEN, False, True, "quote"),
    (State.TRADING, False, True, "quote"),
    (State.LUNCH, True, False, "minute"),
    (State.CLOSED, True, False, "date"),
    (State.UNKNOWN, True, False, "date"),
]


def test_page_rules_table_covers_every_state():
    assert {row[0] for row in PAGE_RULES} == set(State)


@pytest.mark.parametrize("state,cross_day,live,stamp", PAGE_RULES)
def test_page_rules_per_state(state, cross_day, live, stamp):
    assert session.allow_cross_day(state) is cross_day
    assert session.is_live(state) is live
    assert session.stamp_kind(state) == stamp


def test_breadth_ready_flips_exactly_at_the_constant():
    ready = datetime.combine(WED, market.BREADTH_READY)
    assert market.breadth_ready(ready) is True
    assert market.breadth_ready(ready - timedelta(seconds=1)) is False


SEALED_SAME_DAY = {
    State.CLOSED_DAY: True, State.PRE_OPEN: False, State.AUCTION: False, State.WAIT_OPEN: False,
    State.TRADING: False, State.LUNCH: False, State.CLOSED: True, State.UNKNOWN: False,
}


def test_sealed_table_covers_every_state():
    assert set(SEALED_SAME_DAY) == set(State)


@pytest.mark.parametrize("state", list(State))
def test_sealed_at_close_by_state_and_by_the_datas_own_day(state):
    prev = date(2026, 9, 24)
    assert session.sealed_at_close(state, WED, WED) is SEALED_SAME_DAY[state]
    assert session.sealed_at_close(state, None, WED) is SEALED_SAME_DAY[state]
    assert session.sealed_at_close(state, prev, date(2026, 9, 25)) is True


THU = date(2026, 9, 24)
READY = time(17, 30)


def _closed(when: datetime, cal=CAL):
    return session.last_closed_day(when, cal, READY)


def test_the_last_closed_day_moves_on_only_after_the_close_data_is_out():
    assert _closed(datetime.combine(THU, time(17, 29))) == WED
    assert _closed(datetime.combine(THU, time(17, 30))) == THU
    assert _closed(datetime.combine(SAT, time(20, 0))) == THU, "周五休市、周六不开市，都该退到周四"


def test_the_last_closed_day_is_unknown_without_a_calendar_for_today():
    assert _closed(datetime.combine(THU, time(20, 0)), None) is None
    assert _closed(datetime(2026, 12, 24, 20, 0)) is None


@pytest.mark.parametrize("when, day", [
    (datetime(2026, 9, 24, 17, 29), WED),
    (datetime(2026, 9, 24, 17, 30), THU),
    (datetime(2026, 9, 27, 20, 0), date(2026, 9, 25)),  # 周日
    (datetime(2026, 9, 28, 9, 0), date(2026, 9, 25)),  # 周一早上
])
def test_without_a_calendar_the_last_closed_day_is_guessed_from_weekdays(when, day):
    assert session.guess_closed_day(when, READY) == day


def test_weekdays_between_leaves_out_the_first_day_and_the_weekend():
    assert session.weekdays_between(THU, date(2026, 9, 28)) == 2
    assert session.weekdays_between(THU, THU) == session.weekdays_between(THU, WED) == 0


def test_bars_are_behind_as_soon_as_one_trading_day_is_missing():
    evening = datetime.combine(THU, time(20, 0))
    assert not session.bars_behind(THU, evening, CAL, READY)
    assert session.bars_behind(WED, evening, CAL, READY)
    assert not session.bars_behind(WED, datetime.combine(THU, time(16, 0)), CAL, READY), "当天的还没发布"
    assert not session.bars_behind(THU, datetime.combine(SAT, time(20, 0)), CAL, READY), "休市日不算落后"


def test_without_a_calendar_a_long_holiday_is_not_called_behind():
    # 2026 年春节：2 月 13 日收盘后休市，2 月 24 日开市。
    eve, reopen = date(2026, 2, 13), datetime(2026, 2, 24, 10, 0)
    assert not session.bars_behind(eve, reopen, None, READY)
    assert session.bars_behind(eve, datetime(2026, 2, 25, 10, 0), None, READY)
