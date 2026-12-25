import json
from dataclasses import replace
from datetime import date

import pandas as pd
import pytest

from quant.config import Costs, StampTaxRule
from quant.journal import pnl, schema, stop_seen, stops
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


def _planned(position: pnl.Position) -> list[tuple]:
    return [(lot.trade_id, lot.bought, lot.stop_plan) for lot in position.lots]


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
    assert _planned(position) == [("T2", date(2026, 9, 2), 70.0)]
    assert stops.check(position, _bars(75.0, 75.0, 73.0)).days_below == 0


def test_bonus_shares_leave_the_plan_alone():
    # 送股记成股数调整：止损价由行情里的复权因子折算，这里再改一次就折了两遍。
    position = _position({"stop_plan": 73.0}, {"kind": "adjust", "shares": 100.0, "date": date(2026, 9, 3)})
    assert _planned(position) == [("T1", date(2026, 9, 1), 73.0)]


@pytest.mark.parametrize("raw", [None, float("nan"), "", -1.0, "abc"])
def test_an_unusable_stop_is_treated_as_not_filled(raw):
    rows = pd.DataFrame([dict.fromkeys(schema.COLUMNS) | dict(
        trade_id="T1", date=date(2026, 9, 1), symbol="000333", kind="buy", shares=100.0,
        price=75.0, stop_plan=raw)], columns=list(schema.COLUMNS))
    (position,) = pnl.compute_pnl(rows).positions
    assert _planned(position) == [("T1", date(2026, 9, 1), None)]
    assert stops.check(position, _bars(70.0)) is None


def test_room_is_how_far_the_close_still_has_to_fall():
    plan = _position({"stop_plan": 60.0})
    assert stops.check(plan, _bars(80.0)).room == pytest.approx(0.25), "80 跌 25% 到 60"
    assert stops.check(plan, _bars(60.0)).room == 0.0
    below = stops.check(plan, _bars(50.0))
    assert below.room == pytest.approx(-0.2) and below.days_below, "跌破了的是负数"
    assert stops.check(_position({"stop_plan": 60.0, "date": date(2026, 9, 9)}), _bars(80.0)).room is None


def test_the_run_remembers_the_day_it_began():
    plan = _position({"stop_plan": 73.0})
    assert stops.check(plan, _bars(72.0, 74.0, 72.0, 71.0)).since == date(2026, 9, 3)
    assert stops.check(plan, _bars(72.0, 71.0, 70.0)).since == date(2026, 9, 1)
    assert stops.check(plan, _bars(72.0, 74.0)).since is None


FACTORS = {"没除过权": [1.0, 1.0, 1.0], "分红": [1.0, 1.0, 1.0137], "10 送 5": [2.0, 2.0, 3.0],
           "分两次除权": [1.03, 1.71, 2.6113], "缩股": [1.0, 1.0, 0.1]}


@pytest.mark.parametrize("factors", list(FACTORS.values()), ids=list(FACTORS))
def test_a_new_stop_reads_back_to_the_cent(factors):
    bars = _bars(75.0, 74.0, 73.0, factors=factors)
    position = _position({"stop_plan": 60.0}, {}, {"date": date(2026, 9, 2), "stop_plan": 71.234567})
    for cents in (*range(307, 9000, 97), 140001, 140099):
        stop = cents / 100
        again = json.loads(json.dumps([lot.stop_plan for lot in stops.replan(position, stop, bars).lots]))
        assert len(again) == 3
        for lot, plan in zip(position.lots, again):
            alone = replace(position, lots=(replace(lot, stop_plan=plan),))
            assert stops.check(alone, bars).stop == stop, (stop, plan)


def test_a_new_stop_is_written_in_the_fewest_digits_that_still_read_back():
    bars = _bars(75.0, 75.0, 37.0, factors=[1.0, 1.0, 1.9973])
    (lot,) = stops.replan(_position({"stop_plan": 60.0}), 36.5, bars).lots
    assert lot.stop_plan == round(36.5 * 1.9973, 2)
    untouched = _bars(3.9, 3.9)
    (lot,) = stops.replan(_position({}), 3.855, untouched).lots
    assert lot.stop_plan == 3.855, "没除过权的照填的存，三位小数也不丢"


def test_a_new_stop_covers_every_open_purchase_and_none_takes_them_all_off():
    position = _position({"stop_plan": 70.0}, {}, {"date": date(2026, 9, 2), "stop_plan": 74.0},
                         {"date": date(2026, 9, 30), "stop_plan": 71.0})
    bars = _bars(75.0, 75.0, 37.5, factors=[1.0, 1.0, 2.0])
    moved = stops.replan(position, 35.0, bars)
    assert [lot.stop_plan for lot in moved.lots] == [70.0, 70.0, 70.0, 35.0], "行情还没到买入那天的，照填的存"
    assert [(lot.trade_id, lot.bought) for lot in moved.lots] == \
        [(lot.trade_id, lot.bought) for lot in position.lots]
    assert stops.check(moved, bars).stop == 35.0
    assert stops.check(stops.replan(position, None, bars), bars) is None


def _seen(position: pnl.Position, bars: pd.DataFrame) -> dict:
    return json.loads(json.dumps(stops.situation(position, bars)))


BELOW = (75.0, 72.0, 71.0)
SAME = {
    "什么都没变": ({"stop_plan": 73.0}, {}),
    "又跌了几天": ({"stop_plan": 73.0}, {}, (*BELOW, 70.0, 60.0)),
    "收回去了": ({"stop_plan": 73.0}, {}, (*BELOW, 74.0)),
}
MOVED = {
    "改了止损价": ({"stop_plan": 72.5}, {}),
    "给另一笔填了止损价": ({"stop_plan": 73.0}, {"stop_plan": 50.0}),
    "又买了一笔": ({"stop_plan": 73.0}, {}, BELOW, {"date": date(2026, 9, 3)}),
    "收回去之后又跌破": ({"stop_plan": 73.0}, {}, (*BELOW, 74.0, 72.0)),
}


@pytest.mark.parametrize("name, changed", [(n, False) for n in SAME] + [(n, True) for n in MOVED])
def test_an_acknowledged_breach_comes_back_only_when_something_changed(name, changed):
    first, second, closes, *more = (*(SAME | MOVED)[name], BELOW)[:3] + (SAME | MOVED)[name][3:]
    seen = _seen(_position({"stop_plan": 73.0}, {}), _bars(*BELOW))
    now = stops.situation(_position(first, second, *more), _bars(*closes))
    assert stops.unchanged(seen, now) is not changed


def test_selling_part_of_it_stays_acknowledged_but_another_stop_giving_way_does_not():
    two = ({"stop_plan": 73.0}, {"stop_plan": 65.0, "date": date(2026, 9, 2)})
    seen = _seen(_position(*two), _bars(*BELOW))
    sold = _position(*two, {"kind": "sell", "shares": 100.0, "date": date(2026, 9, 4)})
    assert len(sold.lots) == 1 and stops.unchanged(seen, stops.situation(sold, _bars(*BELOW, 70.0)))
    lower = stops.situation(_position(*two), _bars(*BELOW, 64.0))
    assert not stops.unchanged(seen, lower), "更低的那道止损价也破了，是新的一件事"


@pytest.mark.parametrize("junk", [None, {}, [], "x", {"stops": 1, "since": 2}, {"stops": {}}, {"stops": [], "since": []}])
def test_a_record_that_makes_no_sense_counts_as_not_seen(junk):
    now = stops.situation(_position({"stop_plan": 73.0}), _bars(*BELOW))
    assert not stops.unchanged(junk, now)


def test_what_was_acknowledged_is_kept_per_stock(tmp_path):
    path = tmp_path / stop_seen.SEEN_PATH
    assert stop_seen.load(path) == {}
    one, two = (_seen(_position({"stop_plan": s}), _bars(*BELOW)) for s in (73.0, 74.0))
    stop_seen.remember("000333", one, path)
    stop_seen.remember("600519", one, path)
    stop_seen.remember("000333", two, path)
    assert stop_seen.load(path) == {"000333": two, "600519": one}
    assert sorted(p.name for p in path.parent.iterdir()) == ["stop_seen.json", "stop_seen.json.lock"]


@pytest.mark.parametrize("content", [b"", b"{", b"[1]", b"\xff\xfe"])
def test_a_broken_acknowledgement_file_reminds_again_and_can_be_written_over(tmp_path, content):
    path = tmp_path / "stop_seen.json"
    path.write_bytes(content)
    assert stop_seen.load(path) == {}
    stop_seen.remember("000333", {"stops": {}, "since": {}}, path)
    assert set(stop_seen.load(path)) == {"000333"}


def test_days_held_count_from_the_earliest_purchase_not_sold_yet():
    buys = ({}, {"date": date(2026, 9, 10)})
    today = date(2026, 9, 25)
    assert _position(*buys).days_held(today) == 24
    left = _position(*buys, {"kind": "sell", "shares": 100.0, "date": date(2026, 9, 15)})
    assert left.days_held(today) == 15
    assert pnl.Position("000333", "", 0.0, 0.0, None).days_held(today) is None


def test_days_held_agree_with_the_average_on_closed_trades():
    rows = [dict(symbol="000333", kind=kind, shares=100.0, price=75.0, source="other", date=day)
            for kind, day in (("buy", date(2026, 9, 1)), ("sell", date(2026, 9, 25)))]
    records = pd.DataFrame([schema.apply_defaults(r, costs=CFG) for r in rows], columns=list(schema.COLUMNS))
    closed = pnl.compute_pnl(records).summary["avg_holding_days"]
    assert closed == _position({}).days_held(date(2026, 9, 25))
