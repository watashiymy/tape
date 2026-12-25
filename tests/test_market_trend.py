from datetime import date

import pytest

from quant.market import trend
from quant.market.session import Calendar

D = lambda s: date.fromisoformat(s)
CAL = Calendar(D("2026-09-01"), D("2026-10-31"),
               frozenset(D(f"2026-09-{d:02d}") for d in (21, 22, 23, 24, 28, 29, 30)))


def _missing(day: str, have: list[str], *, permanent: tuple[str, ...] = (), window: int = 310,
             calendar: Calendar = CAL) -> list[date]:
    return trend.missing_days(D(day), [D(d) for d in have], calendar, {D(d) for d in permanent}, window)


def test_missing_days():
    have = ["2026-09-21", "2026-09-22", "2026-09-23"]
    assert _missing("2026-09-24", have) == [D("2026-09-24")]
    assert _missing("2026-09-23", have) == []
    assert _missing("2026-09-24", ["2026-09-24"]) == [D(d) for d in have], "从新往旧补，补到一半停下的也算缺"


def test_permanent_gaps_do_not_count_as_missing():
    have = ["2026-09-22", "2026-09-23", "2026-09-24"]
    assert _missing("2026-09-24", have, permanent=("2026-09-21",)) == []
    assert _missing("2026-09-24", have) == [D("2026-09-21")]


def test_nothing_is_missing_before_the_first_trading_day_in_the_calendar():
    holiday_first = Calendar(D("2026-09-25"), D("2026-10-31"), frozenset({D("2026-09-28")}))
    assert _missing("2026-09-25", [], calendar=holiday_first) == []


def test_missing_days_only_looks_inside_the_window():
    fifteen = Calendar(D("2026-09-01"), D("2026-09-30"),
                       frozenset(D(f"2026-09-{d:02d}") for d in range(1, 16)))
    last5 = [f"2026-09-{d:02d}" for d in range(11, 16)]
    assert _missing("2026-09-15", last5, calendar=fifteen, window=5) == []
    assert _missing("2026-09-15", last5[1:], calendar=fifteen, window=5) == [D("2026-09-11")]
    assert len(_missing("2026-09-15", last5, calendar=fifteen)) == 10


def _weekdays(first: date, last: date) -> list[date]:
    out, d = [], first
    while d <= last:
        if d.weekday() < 5:
            out.append(d)
        d = date.fromordinal(d.toordinal() + 1)
    return out


WEEKDAYS = _weekdays(D("2025-06-02"), D("2026-10-30"))
BIG_CAL = Calendar(WEEKDAYS[0], WEEKDAYS[-1], frozenset(WEEKDAYS))
ASOF = D("2026-09-23")
UPTO = [d for d in WEEKDAYS if d <= ASOF]


@pytest.mark.parametrize("n,have,permanent,expect", [
    (60, set(UPTO[-45:]), set(), trend.Shortfall("short", 15)),
    # 缺口之后有 10 天快照，还差 10 天。
    (20, set(UPTO[-40:]) - {UPTO[-11]}, {UPTO[-11]}, trend.Shortfall("gap", 10, (UPTO[-11],))),
    # 缺口是倒数第 25 个交易日，20 日的回看期看不到它。
    (20, set(UPTO[-18:]), {UPTO[-25]}, trend.Shortfall("short", 2)),
    # 两个缺口从较新的那个往后数：有 7 天，还差 53 天。
    (60, set(UPTO[-60:]) - {UPTO[-50], UPTO[-8]}, {UPTO[-50], UPTO[-8]},
     trend.Shortfall("gap", 53, (UPTO[-50], UPTO[-8]))),
    (250, set(UPTO[-200:]), set(), trend.Shortfall("short", 50)),
    # 快照齐全也至少写 1 天，不写「还差约 0 天」。
    (20, set(UPTO[-20:]), set(), trend.Shortfall("short", 1)),
])
def test_shortfall_counts_the_cards_own_lookback(n, have, permanent, expect):
    assert trend.shortfall(n, ASOF, BIG_CAL, have, permanent) == expect


def test_shortfall_counts_trading_days_before_the_calendar_starts_as_missing():
    days = UPTO[-100:]
    short_cal = Calendar(days[0], D("2026-10-30"), frozenset(d for d in WEEKDAYS if d >= days[0]))
    assert trend.shortfall(250, ASOF, short_cal, set(days), set()) == trend.Shortfall("short", 150)


def test_shortfall_without_a_calendar_falls_back_to_counting_snapshots():
    have = set(UPTO[-45:]) | {D("2026-09-24")}  # 24 日在 ASOF 之后，不算数
    assert trend.shortfall(60, ASOF, None, have, {UPTO[-10]}) == trend.Shortfall("short", 15)
    uncovered = Calendar(D("2026-10-01"), D("2026-10-30"), frozenset())
    assert trend.shortfall(60, ASOF, uncovered, have, set()) == trend.Shortfall("short", 15)
    assert trend.shortfall(20, ASOF, None, set(UPTO[-30:]), set()) == trend.Shortfall("short", 1)
