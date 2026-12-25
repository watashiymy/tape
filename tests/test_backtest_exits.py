from datetime import date

import pandas as pd
import pytest

from quant.backtest.engine import Backtester
from quant.config import load_settings
from quant.strategy import build_strategies
from quant.strategy.pipeline import EXIT_ATR, EXIT_SIGNAL, EXIT_TREND, exit_reasons, target_positions
from tests.test_backtest_choices import ROOT
from tests.test_backtest_choices import _bars as long_bars
from tests.test_engine_basic import _mk, _positions, settings
from tests.test_strategy_pipeline import BLOCKED, ENTER_AT_2, OFF, TRIGGERED, Fixed, bars, both, gate, stop

RISING = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0]
# MA(4) 在最后一根是 (12+13+14+9)/4 = 12，收盘 9 跌到它下面。
BROKEN = [10.0, 11.0, 12.0, 13.0, 14.0, 9.0]

D5 = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]


@pytest.mark.parametrize("closes, signal, overlays, reason", [
    (RISING, [0, 0, 0, 1, 1, 0], OFF, EXIT_SIGNAL),
    (RISING, [0, 0, 0, 1, 1, 0], both(), EXIT_SIGNAL),
    (BROKEN, [0, 0, 0, 1, 1, 1], gate(), EXIT_TREND),
    (TRIGGERED, ENTER_AT_2, stop(), EXIT_ATR),
    # 同一天有几层都要空仓的，写最先的那一层。
    (BROKEN, [0, 0, 0, 1, 1, 0], both(k=0.1), EXIT_SIGNAL),
    (BROKEN, [0, 0, 0, 1, 1, 1], both(k=0.1), EXIT_TREND),
], ids=["策略", "策略_叠加层都开着", "趋势线", "止损", "策略和另两层同一天", "趋势线和止损同一天"])
def test_the_reason_is_the_first_layer_that_let_go(closes, signal, overlays, reason):
    df = bars(closes)
    got = exit_reasons(df, Fixed(signal), overlays)
    assert got.index.equals(df.index)
    assert got.dropna().to_dict() == {df.index[-1]: reason}


def test_a_stopped_out_position_has_one_reason_until_it_is_bought_again():
    df = bars(BLOCKED)
    signal = [0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 1]
    pos = target_positions(df, Fixed(signal), stop())
    got = exit_reasons(df, Fixed(signal), stop()).dropna()
    assert list(got) == [EXIT_ATR], "止损之后策略才转空仓，不能再算一次卖出"
    assert pos[got.index[0]] == 0 and pos.shift(1)[got.index[0]] == 1


@pytest.mark.parametrize("phase", [0, 3, 6])
def test_every_exit_of_the_real_strategies_has_exactly_one_reason(phase):
    cfg, df = load_settings(ROOT / "config" / "settings.yaml"), long_bars(phase)
    for col in ("open", "high", "low", "close"):
        df["adj_" + col] = df[col]
    for strategy in build_strategies(cfg.strategies):
        pos = target_positions(df, strategy, cfg.overlays)
        got = exit_reasons(df, strategy, cfg.overlays).dropna()
        assert list(got.index) == list(pos.index[(pos.shift(1) == 1) & (pos == 0)]), strategy.name
        assert set(got) <= {EXIT_SIGNAL, EXIT_TREND, EXIT_ATR}


def _exits(df, values) -> dict:
    return {"TEST": pd.Series(values, index=df.index, dtype=object)}


def test_only_the_sell_row_says_why():
    df = _mk(D5, [10.0] * 5)
    bt = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 0, 0, 0])}, settings(),
                    exits=_exits(df, [None, None, EXIT_ATR, None, None]))
    buy, sell = bt.run().trades
    assert (buy.action, buy.exit_reason) == ("buy", None)
    assert (sell.date, sell.exit_reason) == (pd.Timestamp("2024-01-05"), EXIT_ATR)


def test_a_sale_put_off_by_a_limit_down_keeps_its_reason():
    # 01-05 开盘 9.0，低于昨收 10 × 0.905，卖不掉；01-08 开盘 8.8 才卖出。
    df = _mk(D5, [10.0, 10.0, 10.0, 9.0, 8.8])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 0, 0, 0])}, settings(),
                     exits=_exits(df, [None, None, EXIT_TREND, None, None])).run()
    assert [(t.date.date().isoformat(), t.exit_reason) for t in res.trades[1:]] == [("2024-01-08", EXIT_TREND)]
    assert [why for _, _, why in res.skipped] == ["跌停无法卖出，顺延"]


def test_a_sale_put_off_and_then_wanted_back_uses_the_newer_reason():
    # 01-05 跌停没卖掉，当天收盘策略又转成持有；01-08 收盘再转空仓，01-09 卖出的原因是后来那个。
    days = [*D5, "2024-01-09"]
    df = _mk(days, [10.0, 10.0, 10.0, 9.0, 9.0, 9.0])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 0, 1, 0, 0])}, settings(),
                     exits=_exits(df, [None, None, EXIT_ATR, None, EXIT_SIGNAL, None])).run()
    assert [(t.date.date().isoformat(), t.exit_reason) for t in res.trades[1:]] == [("2024-01-09", EXIT_SIGNAL)]


def test_without_reasons_the_sell_row_is_blank_not_a_guess():
    df = _mk(D5, [10.0] * 5)
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 0, 0, 0])}, settings()).run()
    assert [t.exit_reason for t in res.trades] == [None, None]


def test_a_position_already_held_on_the_start_day_is_bought_that_morning():
    df = _mk(D5, [10.0, 11.0, 12.0, 13.0, 14.0])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1, 1, 1])}, settings(),
                     start=date(2024, 1, 4)).run()
    [buy] = res.trades
    assert buy.date == pd.Timestamp("2024-01-04") and buy.price == pytest.approx(12.0 * 1.001)
    # 净值从前一个交易日的本金算起，第一天的盈亏才不会漏掉。
    assert list(res.equity.index) == list(df.index[1:])
    assert res.equity.iloc[0] == 500_000
    assert res.equity.iloc[1] == pytest.approx(500_000 - buy.commission - buy.shares * 12.0 * 0.001)


def test_nothing_is_traded_before_the_start_day():
    df = _mk(D5, [10.0, 11.0, 12.0, 13.0, 14.0])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 0, 0, 1, 1])}, settings(),
                     start=date(2024, 1, 4)).run()
    assert [(t.action, t.date) for t in res.trades] == [("buy", pd.Timestamp("2024-01-08"))]
    assert res.skipped == []


def test_a_start_day_without_trading_moves_to_the_next_one():
    df = _mk(D5, [10.0, 11.0, 12.0, 13.0, 14.0])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1, 1, 1])}, settings(),
                     start=date(2024, 1, 6)).run()
    assert [t.date for t in res.trades] == [pd.Timestamp("2024-01-08")]
    assert list(res.equity.index) == [pd.Timestamp("2024-01-05"), pd.Timestamp("2024-01-08")]


def test_the_price_limit_on_the_start_day_reads_the_close_before_it():
    df = _mk(D5, [10.0, 10.0, 11.0, 11.5, 12.0])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1, 1, 1])}, settings(),
                     start=date(2024, 1, 4)).run()
    assert [why for _, _, why in res.skipped] == ["涨停无法买入，顺延"], "昨收 10，开盘 11 是涨停"
    assert [t.date for t in res.trades] == [pd.Timestamp("2024-01-05")]


def test_a_start_after_every_trading_day_buys_nothing():
    df = _mk(D5, [10.0] * 5)
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1] * 5)}, settings(), start=date(2024, 2, 1)).run()
    assert res.trades == [] and res.open_trades == []


def test_what_is_still_held_at_the_end_is_listed_with_its_floating_profit():
    df = _mk(D5, [10.0, 10.0, 10.0, 12.0, 12.5])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1, 1, 1])}, settings()).run()
    [buy], [left] = res.trades, res.open_trades
    assert (left.symbol, left.date, left.shares, left.price) == ("TEST", buy.date, buy.shares, 12.5)
    assert left.pnl == pytest.approx(buy.shares * 12.5 - buy.shares * buy.price - buy.commission)


def test_sold_and_still_held_profits_add_up_to_the_whole_run():
    # 持有期间 10 送 10：股价减半、因子加倍，股数跟着变多。
    a = _mk(D5, [10.0, 10.0, 11.0, 11.0, 10.5])
    b = pd.concat([_mk(D5[:3], [20.0, 20.0, 21.0]), _mk(D5[3:], [10.5, 11.0], factor=2.0)])
    res = Backtester({"A": a, "B": b}, {"A": _positions(a, [1, 1, 0, 0, 0]), "B": _positions(b, [1] * 5)},
                     settings()).run()
    [left] = res.open_trades
    bought = next(t for t in res.trades if t.symbol == "B")
    assert left.symbol == "B" and left.shares == pytest.approx(bought.shares * 2)
    sold = sum(t.pnl for t in res.trades if t.action == "sell")
    assert sold + left.pnl == pytest.approx(res.equity.iloc[-1] - 500_000)
