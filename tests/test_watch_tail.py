from dataclasses import replace
from datetime import date, datetime

import pandas as pd
import pytest

from quant.config import AtrStopCfg, OverlaysCfg, TrendFilterCfg
from quant.market.sources import StockQuote
from quant.signal.scan import scan
from quant.strategy.base import Strategy
from quant.strategy.donchian import Donchian
from quant.strategy.ma_cross import MaCross
from quant.strategy.pipeline import target_positions
from quant.strategy.tsmom import TSMomentum
from quant.watch import tail
from quant.watch.watchlist import Rules
from tests.conftest import make_bars

TODAY = date(2026, 12, 30)
START = date(2026, 1, 1)
RULES = Rules(START, {}, OverlaysCfg())
CROSS = MaCross(fast=2, slow=4)
BREAKOUT = Donchian(entry_n=3, exit_n=2, amount_n=3, amount_ratio=1.5)


def _raw(closes, amounts=None, factors=None) -> pd.DataFrame:
    days = pd.bdate_range(end="2026-12-29", periods=len(closes))
    return make_bars([{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1000,
                       "amount": 1e8 if amounts is None else amounts[i],
                       "adj_factor": 1.0 if factors is None else factors[i]}
                      for i, (d, c) in enumerate(zip(days, closes))])


def _quote(price, prev, *, amount=1e8, low=None, high=None, limits=True, halted=False,
           opened=True) -> StockQuote:
    opn = prev if opened else 0.0
    return StockQuote(symbol="000333", name="美的集团", price=price, prev_close=prev, open=opn,
                      high=max(high or price, opn, price), low=min(low or price, opn or price, price),
                      volume=1e6, amount=amount, ts=datetime(2026, 12, 30, 14, 45, 3), halted=halted,
                      limit_up=round(prev * 1.1, 2) if limits else None,
                      limit_down=round(prev * 0.9, 2) if limits else None, source="tencent")


def _judge(raw, quote, strategy, rules=RULES, symbol="000333"):
    return tail.judge(tail.with_today(raw, quote, TODAY, rules.start), strategy, rules, quote, symbol)


def _signal_if_closed_at(raw, quote, strategy, price, rules=RULES) -> bool:
    closed = replace(quote, price=price, high=max(quote.high, price), low=min(quote.low, price))
    today = tail.with_today(raw, closed, TODAY, rules.start)
    return tail.settled(today, strategy, rules, closed, "000333") is not None


FLAT = _raw([10, 10, 10, 10, 10, 10])
HELD = _raw([10, 10, 10, 11, 11, 11])


def test_a_buy_that_holds_at_the_current_price_comes_with_the_lowest_close_that_keeps_it():
    quote = _quote(10.20, 10.0)
    call = _judge(FLAT, quote, CROSS)
    assert (call.action, call.price, call.threshold, call.above) == (tail.BUY, 10.20, 10.01, True)
    assert call.firm and call.amount == "" and not call.at_limit
    assert _signal_if_closed_at(FLAT, quote, CROSS, 10.01)
    assert not _signal_if_closed_at(FLAT, quote, CROSS, 10.00)


def test_a_sell_comes_with_the_highest_close_that_keeps_it():
    quote = _quote(10.90, 11.0)
    call = _judge(HELD, quote, CROSS)
    assert (call.action, call.threshold, call.above, call.firm) == (tail.SELL, 11.00, False, True)
    assert _signal_if_closed_at(HELD, quote, CROSS, 11.00)
    assert not _signal_if_closed_at(HELD, quote, CROSS, 11.01)


def test_a_signal_no_close_within_todays_limits_can_undo_has_no_threshold():
    raw = _raw([10, 10, 10, 12, 12, 11])
    call = _judge(raw, _quote(11.0, 11.0), CROSS)
    assert call.action == tail.SELL and call.threshold is None and call.firm


def test_nothing_is_called_when_no_close_in_reach_changes_the_position():
    assert _judge(_raw([10, 10, 10, 10, 11, 12]), _quote(12.0, 12.0), CROSS) is None
    assert _judge(FLAT, _quote(9.80, 10.0), CROSS) is None


def test_a_close_just_short_of_a_signal_is_not_called_however_near():
    assert _judge(FLAT, _quote(10.00, 10.0), CROSS) is None
    assert _judge(FLAT, _quote(9.95, 10.0), CROSS) is None
    assert _judge(HELD, _quote(11.01, 11.0), CROSS) is None


def test_the_search_never_leaves_todays_price_limits():
    # 跌停价 10.01 时，今天怎么收买入都成立；跌停价再低一分，才有一个让它不成立的收盘价。
    quote = _quote(10.20, 10.0)
    assert _judge(FLAT, replace(quote, limit_down=10.01), CROSS).threshold is None
    assert _judge(FLAT, replace(quote, limit_down=10.00), CROSS).threshold == 10.01
    held = _quote(10.90, 11.0)
    assert _judge(HELD, replace(held, limit_up=11.00), CROSS).threshold is None
    assert _judge(HELD, replace(held, limit_up=11.01), CROSS).threshold == 11.00


def test_limits_are_estimated_when_the_source_gives_none():
    call = _judge(FLAT, _quote(10.20, 10.0, limits=False), CROSS)
    assert call.threshold == 10.01


def test_without_limit_prices_the_search_is_as_wide_as_the_stocks_board_allows():
    # 收在 8.50 以下买入才不成立：主板今天跌不到那儿，创业板和科创板（±20%）跌得到。
    raw = _raw([11, 11, 11, 9.0, 9.5, 10.0])
    quote = _quote(10.30, 10.0, limits=False)
    assert _judge(raw, quote, CROSS).threshold is None
    for symbol in ("300750", "301236", "688981", "689009"):
        assert _judge(raw, quote, CROSS, symbol=symbol).threshold == 8.51, symbol
    given = replace(quote, limit_up=11.0, limit_down=9.0)
    assert _judge(raw, given, CROSS, symbol="300750").threshold is None


def test_turnover_already_enough_is_said_so():
    call = _judge(FLAT, _quote(10.30, 10.0, amount=2e8), BREAKOUT)
    assert (call.action, call.threshold, call.amount, call.firm) == (tail.BUY, 10.01, tail.MET, True)


def test_turnover_a_little_short_is_reported_with_how_much_is_missing():
    call = _judge(FLAT, _quote(10.30, 10.0, amount=1.4e8), BREAKOUT)
    assert call.amount == tail.SHORT and not call.firm
    assert 1e7 <= call.short_by <= 1.001e7
    assert call.threshold == 10.01


def test_turnover_too_far_short_to_make_up_before_the_close_is_not_reported():
    assert _judge(FLAT, _quote(10.30, 10.0, amount=1e8), BREAKOUT) is None
    assert _judge(FLAT, _quote(9.95, 10.0, amount=1e8), BREAKOUT) is None


def test_buying_at_the_upper_limit_and_selling_at_the_lower_are_marked():
    up = _judge(FLAT, _quote(11.0, 10.0), CROSS)
    assert up.action == tail.BUY and up.at_limit
    down = _judge(HELD, _quote(9.9, 11.0), CROSS)
    assert down.action == tail.SELL and down.at_limit
    assert not _judge(FLAT, _quote(10.5, 10.0), CROSS).at_limit


def test_an_ex_dividend_day_does_not_look_like_a_fall():
    # 昨收从 11.00 折算成 9.90。不跟着折算的话，9.95 像是跌了一成，会报卖出。
    quote = _quote(9.95, 9.90)
    assert _judge(HELD, quote, CROSS) is None
    assert not _signal_if_closed_at(HELD, quote, CROSS, 9.95)
    assert _signal_if_closed_at(HELD, quote, CROSS, 9.90)
    call = _judge(HELD, _quote(9.90, 9.90), CROSS)
    assert (call.action, call.threshold, call.above) == (tail.SELL, 9.90, False)


def test_an_ex_dividend_day_that_fell_inside_a_suspension_is_applied_once():
    days = pd.bdate_range(end="2026-12-29", periods=10)
    # 停牌前收 10.00；停牌的两天里除权，那两行的因子已经是 1.25；今天复牌，昨收是折算过的 8.00。
    raw = make_bars([{"date": d, "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0,
                      "volume": 1000 if i < 8 else 0, "amount": 1e8 if i < 8 else 0.0,
                      "adj_factor": 1.0 if i < 8 else 1.25, "trade_status": 1 if i < 8 else 0}
                     for i, d in enumerate(days)])
    quote = _quote(8.0, 8.0)
    frame = tail.with_today(raw, quote, TODAY, START).frame(8.0, 1e8)
    assert frame["adj_close"].iloc[-1] == pytest.approx(10.0)
    assert _judge(raw, quote, CROSS) is None and not _signal_if_closed_at(raw, quote, CROSS, 8.0)


def test_overlays_are_part_of_the_answer():
    gated = Rules(START, {}, OverlaysCfg(trend_filter=TrendFilterCfg(enabled=True, n=8)))
    raw = _raw([12, 12, 12, 12, 10, 10, 10, 10, 10, 10])
    quote = _quote(10.80, 10.0)
    assert _judge(raw, quote, CROSS).threshold == 10.01
    # 过滤线是八日均线：(72 + c) / 8 < c，收盘价要到 10.29 才放行，比均线交叉要的 10.01 高。
    assert _judge(raw, quote, CROSS, gated).threshold == 10.29
    assert _judge(raw, _quote(10.20, 10.0), CROSS, gated) is None
    stopped = Rules(START, {}, OverlaysCfg(atr_stop=AtrStopCfg(enabled=True, n=2, k=0.5)))
    held = _raw([10, 10, 10, 11, 11.5, 12])
    quote = _quote(11.5, 12.0)
    assert _judge(held, quote, CROSS) is None
    call = _judge(held, quote, CROSS, stopped)
    assert call.action == tail.SELL and call.threshold is not None and not call.above
    assert _signal_if_closed_at(held, quote, CROSS, call.threshold, stopped)
    assert not _signal_if_closed_at(held, quote, CROSS, round(call.threshold + 0.01, 2), stopped)


class Odd(Strategy):
    name = "odd"

    def generate_positions(self, df: pd.DataFrame) -> pd.Series:
        return ((df["adj_close"] > 20) & (df["amount"] > 3e8)).astype(int)


def test_a_strategy_written_later_is_judged_without_being_registered_here():
    raw = _raw([19.5] * 6)
    call = _judge(raw, _quote(20.50, 19.5, amount=2.9e8), Odd())
    assert (call.action, call.threshold, call.amount) == (tail.BUY, 20.01, tail.SHORT)
    assert 1e7 <= call.short_by <= 1.3e7
    assert _judge(raw, _quote(20.50, 19.5, amount=3.5e8), Odd()).amount == tail.MET


class Quiet(Strategy):
    name = "quiet"

    def generate_positions(self, df: pd.DataFrame) -> pd.Series:
        return ((df["adj_close"] > 20) & (df["amount"] < 3e8)).astype(int)


def test_a_rule_that_wants_turnover_under_a_ceiling_is_judged_at_todays_turnover():
    raw = _raw([19.5] * 6)
    quote = _quote(20.50, 19.5, amount=2e8)
    call = _judge(raw, quote, Quiet())
    assert (call.action, call.threshold, call.above, call.firm) == (tail.BUY, 20.01, True, True)
    assert _signal_if_closed_at(raw, quote, Quiet(), 20.01)
    assert not _signal_if_closed_at(raw, quote, Quiet(), 20.00)
    assert _judge(raw, _quote(20.50, 19.5, amount=4e8), Quiet()) is None


class Band(Strategy):
    name = "band"

    def generate_positions(self, df: pd.DataFrame) -> pd.Series:
        return df["adj_close"].between(10.10, 10.50).astype(int)


def test_a_signal_that_only_holds_inside_a_band_comes_with_both_ends_nearest_first():
    call = _judge(FLAT, _quote(10.20, 10.0), Band())
    assert (call.action, call.threshold, call.above, call.far) == (tail.BUY, 10.10, True, 10.50)
    call = _judge(FLAT, _quote(10.45, 10.0), Band())
    assert (call.threshold, call.above, call.far) == (10.50, False, 10.10)
    assert _judge(FLAT, _quote(10.20, 10.0), CROSS).far is None


def test_a_stock_that_has_not_traded_today_is_not_judged():
    assert tail.with_today(FLAT, _quote(10.0, 10.0, opened=False), TODAY, START) is None
    assert tail.with_today(FLAT, _quote(10.0, 10.0, halted=True), TODAY, START) is None


def test_history_before_the_start_day_is_left_out_like_the_nightly_run_does():
    long = _raw([10] * 30)
    today = tail.with_today(long, _quote(10.2, 10.0), TODAY, date(2026, 12, 21))
    frame = today.frame(10.2, 1e8)
    assert frame.index[0] == pd.Timestamp("2026-12-21") and frame.index[-1] == pd.Timestamp(TODAY)
    assert tail.with_today(long, _quote(10.2, 10.0), TODAY, TODAY) is None


def test_todays_bar_lives_in_memory_only():
    raw = FLAT.copy()
    today = tail.with_today(raw, _quote(10.20, 10.0), TODAY, START)
    first = today.frame(10.20, 1e8)
    tail.judge(today, CROSS, RULES, _quote(10.20, 10.0), "000333")
    pd.testing.assert_frame_equal(raw, FLAT)
    pd.testing.assert_frame_equal(first, today.frame(10.20, 1e8))
    assert raw.index.max() < pd.Timestamp(TODAY)


def test_a_trial_close_also_stretches_the_days_high_and_low():
    today = tail.with_today(FLAT, _quote(10.20, 10.0, low=9.9, high=10.3), TODAY, START)
    row = today.frame(10.50, 5e7).iloc[-1]
    assert (row["close"], row["high"], row["low"], row["amount"]) == (10.50, 10.50, 9.9, 5e7)
    assert (row["adj_close"], row["adj_high"], row["adj_low"]) == (10.50, 10.50, 9.9)
    assert today.frame(9.5, 5e7).iloc[-1]["low"] == 9.5


@pytest.mark.parametrize("strategy", [CROSS, BREAKOUT, TSMomentum(lookback=3)])
@pytest.mark.parametrize("close", [9.2, 9.99, 10.0, 10.01, 10.6, 11.0])
def test_the_close_gives_the_same_signal_as_the_nightly_scan(strategy, close):
    quote = _quote(close, 10.0, amount=2.2e8, low=9.2, high=11.0)
    today = tail.with_today(FLAT, quote, TODAY, START)
    mine = tail.settled(today, strategy, RULES, quote, "000333")
    days = [*FLAT.index, pd.Timestamp(TODAY)]
    nightly = make_bars([{"date": d, "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0,
                          "volume": 1000, "amount": 1e8} for d in days])
    nightly.loc[pd.Timestamp(TODAY), ["high", "low", "close", "amount"]] = [11.0, 9.2, close, 2.2e8]
    for column in ("open", "high", "low", "close"):
        nightly["adj_" + column] = nightly[column] * nightly["adj_factor"]
    theirs = scan({"000333": nightly}, [strategy], overlays=RULES.overlays)
    assert ([mine.action] if mine else []) == [s["action"] for s in theirs]
    assert int(target_positions(today.frame(close, 2.2e8), strategy, RULES.overlays).iloc[-2]) == 0


def test_sweep_asks_every_strategy_about_every_stock():
    quote = _quote(10.30, 10.0, amount=2e8)
    today = tail.with_today(FLAT, quote, TODAY, START)
    calls = tail.sweep({"000333": today}, [CROSS, BREAKOUT], RULES, {"000333": quote})
    assert [(c.symbol, c.strategy, c.action) for c in calls] == \
        [("000333", "ma_cross", tail.BUY), ("000333", "donchian", tail.BUY)]
    done = tail.sweep({"000333": today}, [CROSS, BREAKOUT], RULES, {"000333": quote}, ask=tail.settled)
    assert [c.key for c in done] == [c.key for c in calls]
