from datetime import date, datetime, time, timedelta

import pytest

from quant.market import lag
from quant.market.session import Calendar

READY = time(17, 30)
# 2026-09-25（周五）到 10-15，10-01 到 10-07 休市。
FIRST, LAST = date(2026, 9, 25), date(2026, 10, 15)
HOLIDAY = {date(2026, 10, d) for d in range(1, 8)}
CALENDAR = Calendar(FIRST, LAST, frozenset(
    d for d in (FIRST + timedelta(days=i) for i in range((LAST - FIRST).days + 1))
    if d.weekday() < 5 and d not in HOLIDAY))


def _bars(updated: date, now: datetime, calendar=CALENDAR) -> lag.Lag:
    return lag.measure(updated, now, calendar, READY)


@pytest.mark.parametrize("updated, now, bars", [
    (date(2026, 10, 12), datetime(2026, 10, 12, 18), 0),
    (date(2026, 10, 9), datetime(2026, 10, 12, 18), 1),
    (date(2026, 10, 9), datetime(2026, 10, 12, 17, 29), 0),
    (date(2026, 10, 9), datetime(2026, 10, 11, 20), 0),
    (date(2026, 9, 30), datetime(2026, 10, 7, 20), 0),
    (date(2026, 9, 29), datetime(2026, 10, 9, 18), 3),
    (date(2026, 10, 12), datetime(2026, 10, 12, 10), 0),
], ids=["当天已更新", "差一天", "今天的还没发布", "周末", "长假里", "跨过长假", "比应有的还新"])
def test_only_trading_days_that_have_closed_are_counted(updated, now, bars):
    got = _bars(updated, now)
    assert (got.bars, got.old, got.at_least) == (bars, bars > 0, False)


def test_data_older_than_the_calendar_gives_a_lower_bound():
    got = _bars(date(2026, 9, 1), datetime(2026, 9, 29, 18))
    assert (got.bars, got.old, got.at_least) == (3, True, True)


@pytest.mark.parametrize("calendar", [None, Calendar(FIRST, date(2026, 9, 30), CALENDAR.trading)],
                         ids=["没有日历", "日历没到今天"])
@pytest.mark.parametrize("updated, days, old", [(date(2026, 10, 12), 0, False), (date(2026, 10, 9), 3, False),
                                                (date(2026, 10, 1), 11, False), (date(2026, 9, 30), 12, True)])
def test_without_a_usable_calendar_only_the_elapsed_days_are_known(calendar, updated, days, old):
    got = _bars(updated, datetime(2026, 10, 12, 18), calendar)
    assert got == lag.Lag(None, days, old)
