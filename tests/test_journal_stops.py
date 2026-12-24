from datetime import date

import pandas as pd
import pytest

from quant.config import Costs, StampTaxRule
from quant.journal import pnl, schema, stops
from tests.conftest import make_bars

CFG = Costs(commission_rate=0.00025, commission_min=5.0, slippage=0.001,
            stamp_tax=(StampTaxRule(rate=0.0005),))


def _bars(*closes, start="2026-09-01", factors=None, **last) -> pd.DataFrame:
    days = pd.bdate_range(start, periods=len(closes))
    rows = [{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1000, "amount": 1e7,
             "adj_factor": 1.0 if factors is None else factors[i]}
            for i, (d, c) in enumerate(zip(days, closes))]
    rows[-1].update(last)
    return make_bars(rows)


def _position(*rows) -> pnl.Position:
    records = []
    for i, row in enumerate(rows, 1):
        full = dict(symbol="000333", name="美的集团", kind="buy", shares=100.0, price=75.0,
                    source="discretionary", date=date(2026, 9, 1))
        full.update(row)
        record = schema.apply_defaults(full, costs=CFG)
        record["trade_id"] = f"T{i}"
        records.append(record)
    (position,) = pnl.compute_pnl(pd.DataFrame(records, columns=list(schema.COLUMNS))).positions
    return position


def test_a_holding_without_a_planned_stop_is_not_checked():
    assert stops.check(_position({}), _bars(70.0)) is None
    assert stops.check(_position({"stop_plan": 0.0}), _bars(70.0)) is None, "0 等于没填"


def test_closing_below_the_stop_counts_and_closing_on_it_does_not():
    on_it = stops.check(_position({"stop_plan": 73.0}), _bars(75.0, 73.0))
    assert (on_it.days_below, on_it.stop, on_it.close, on_it.day) == (0, 73.0, 73.0, date(2026, 9, 2))
    below = stops.check(_position({"stop_plan": 73.0}), _bars(75.0, 72.99))
    assert (below.days_below, below.close) == (1, 72.99)


def test_only_the_close_counts_not_the_intraday_low():
    bars = _bars(75.0, 74.0, low=60.0)
    assert stops.check(_position({"stop_plan": 73.0}), bars).days_below == 0


def test_the_run_is_counted_back_from_the_last_day_and_a_recovery_resets_it():
    plan = _position({"stop_plan": 73.0})
    assert stops.check(plan, _bars(72.0, 74.0, 72.0, 71.0, 70.0)).days_below == 3
    assert stops.check(plan, _bars(72.0, 71.0, 74.0)).days_below == 0, "收回去了就不再提醒"


def test_a_three_decimal_stop_is_compared_as_typed_when_nothing_was_adjusted():
    got = stops.check(_position({"stop_plan": 73.005}), _bars(75.0, 73.0))
    assert (got.stop, got.days_below) == (73.005, 1)


def test_days_before_the_purchase_never_count():
    bars = _bars(60.0, 60.0, 60.0, 72.0)
    got = stops.check(_position({"stop_plan": 73.0, "date": date(2026, 9, 4)}), bars)
    assert got.days_below == 1


def test_a_purchase_with_no_close_yet_is_unknown_not_fine():
    late = _position({"stop_plan": 73.0, "date": date(2026, 9, 10)})
    for bars in (_bars(60.0, 60.0), None, pd.DataFrame({"close": [60.0]}, index=pd.to_datetime(["2026-09-11"]))):
        got = stops.check(late, bars)
        assert got.day is None and got.close is None and got.days_below == 0
        assert (got.planned, got.stop) == (73.0, 73.0)


def test_a_suspended_day_is_neither_the_latest_close_nor_a_day_below():
    bars = _bars(75.0, 72.0, 72.0, volume=0, trade_status=0)
    got = stops.check(_position({"stop_plan": 73.0}), bars)
    assert (got.day, got.days_below) == (date(2026, 9, 2), 1)


def test_an_ex_dividend_drop_is_not_a_breach():
    # 每股分 2 元：前一天收 75，因子按 75/73 往上走，除权当天平开平收在 73。
    factors = [1.0, 1.0, 75.0 / 73.0]
    got = stops.check(_position({"stop_plan": 73.5}), _bars(75.0, 75.0, 73.0, factors=factors))
    assert got.days_below == 0
    # 73.5 × 73/75 = 71.54
    assert (got.planned, got.stop) == (73.5, 71.54)
    broken = stops.check(_position({"stop_plan": 73.5}), _bars(75.0, 75.0, 71.53, factors=factors))
    assert broken.days_below == 1


def test_the_run_uses_each_days_own_price_level():
    # 10 送 10：价格与止损价都减半，除权前后各有两天收在止损价下方，中间不该断开。
    got = stops.check(_position({"stop_plan": 73.0}), _bars(75.0, 72.0, 71.0, 35.0, 36.0,
                                                            factors=[1.0, 1.0, 1.0, 2.0, 2.0]))
    assert (got.stop, got.days_below) == (36.5, 4)


def test_buying_before_the_first_local_bar_uses_that_bars_level():
    got = stops.check(_position({"stop_plan": 73.0, "date": date(2026, 8, 3)}),
                      _bars(72.0, 72.0, factors=[3.0, 3.0]))
    assert (got.stop, got.days_below) == (73.0, 2)


def test_a_purchase_dated_on_a_day_without_a_bar_uses_the_level_before_it():
    bars = _bars(75.0, 75.0, 75.0, 75.0, 36.0, factors=[1.0, 1.0, 1.0, 1.0, 2.0])
    saturday = _position({"stop_plan": 73.0, "date": date(2026, 9, 5)})
    assert bars.index[-1].date() == date(2026, 9, 7), "前提：周末之后那天除权"
    assert stops.check(saturday, bars).stop == 36.5


def test_the_highest_stop_among_the_open_purchases_is_used():
    position = _position({"stop_plan": 70.0}, {}, {"stop_plan": 74.0, "date": date(2026, 9, 2)})
    got = stops.check(position, _bars(75.0, 75.0, 73.0))
    assert (got.planned, got.days_below) == (74.0, 1)


def test_a_purchase_without_a_close_yet_does_not_hide_an_older_breach():
    position = _position({"stop_plan": 73.0}, {"stop_plan": 80.0, "date": date(2026, 9, 10)})
    got = stops.check(position, _bars(75.0, 72.0))
    assert (got.planned, got.days_below) == (73.0, 1)


def test_the_stop_of_a_purchase_that_was_sold_no_longer_counts():
    position = _position({"stop_plan": 74.0}, {"stop_plan": 70.0, "date": date(2026, 9, 2)},
                         {"kind": "sell", "shares": 100.0, "price": 73.0, "date": date(2026, 9, 3)})
    assert position.stop_plans == (pnl.StopPlan(date(2026, 9, 2), 70.0),)
    assert stops.check(position, _bars(75.0, 75.0, 73.0)).days_below == 0


def test_bonus_shares_leave_the_plan_alone():
    # 送股记成股数调整：止损价由行情里的复权因子折算，这里再改一次就折了两遍。
    position = _position({"stop_plan": 73.0}, {"kind": "adjust", "shares": 100.0, "date": date(2026, 9, 3)})
    assert position.stop_plans == (pnl.StopPlan(date(2026, 9, 1), 73.0),)


@pytest.mark.parametrize("raw", [None, float("nan"), "", -1.0, "abc"])
def test_an_unusable_stop_is_treated_as_not_filled(raw):
    rows = pd.DataFrame([dict.fromkeys(schema.COLUMNS) | dict(
        trade_id="T1", date=date(2026, 9, 1), symbol="000333", kind="buy", shares=100.0,
        price=75.0, stop_plan=raw)], columns=list(schema.COLUMNS))
    (position,) = pnl.compute_pnl(rows).positions
    assert position.stop_plans == ()
