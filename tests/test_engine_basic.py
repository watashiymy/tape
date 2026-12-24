from datetime import date

import pandas as pd
import pytest

from quant.backtest.engine import Backtester
from quant.config import Costs, Settings, StampTaxRule
from tests.conftest import make_bars

COSTS = Costs(
    commission_rate=0.00025, commission_min=5.0, slippage=0.001,
    stamp_tax=(StampTaxRule(rate=0.001, until=date(2023, 8, 27)),
               StampTaxRule(rate=0.0005, frm=date(2023, 8, 28))),
)


def settings(capital=500_000, universe=("TEST",)):
    return Settings(universe=tuple(universe), benchmark="000300",
                    start=date(2024, 1, 1), capital=capital, costs=COSTS, strategies={})


def _bars():
    rows = [
        dict(date="2024-01-02", open=10.0, high=10.5, low=9.8, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.0, high=10.6, low=9.9, close=10.5, volume=1e6, amount=1e7),
        dict(date="2024-01-04", open=11.0, high=11.5, low=10.8, close=11.2, volume=1e6, amount=1e7),
        dict(date="2024-01-05", open=12.0, high=12.2, low=11.7, close=12.0, volume=1e6, amount=1e7),
        dict(date="2024-01-08", open=12.0, high=12.1, low=11.5, close=11.8, volume=1e6, amount=1e7),
    ]
    df = make_bars(rows)
    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c]
    return df


def _positions(df, values):
    return pd.Series(values, index=df.index, dtype=int)


def _mk(dates, prices, factor=1.0):
    df = make_bars([dict(date=d, open=p, high=p * 1.02, low=p * 0.98, close=p,
                         volume=1e6, amount=1e7, adj_factor=factor)
                    for d, p in zip(dates, prices)])
    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c] * factor
    return df


D3 = ["2024-01-02", "2024-01-03", "2024-01-04"]


def test_buy_next_open_and_sell_next_open():
    df = _bars()
    bt = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1, 0, 0])}, settings())
    res = bt.run()

    buys = [t for t in res.trades if t.action == "buy"]
    sells = [t for t in res.trades if t.action == "sell"]
    assert len(buys) == 1 and len(sells) == 1

    # 10.0 × 1.001 = 10.01，499 手成交额 499,499，佣金 124.87475，余现金 376.12525。
    b = buys[0]
    assert b.date == pd.Timestamp("2024-01-03")
    assert b.price == pytest.approx(10.01)
    assert b.shares == 49_900
    assert b.commission == pytest.approx(124.87475)

    # 12.0 × 0.999 = 11.988，成交额 598,201.2，减佣金 149.5503 和印花税 299.1006，净得 597,752.5491；
    # 再减买入成本 499,623.87475 就是盈亏。
    s = sells[0]
    assert s.date == pd.Timestamp("2024-01-08")
    assert s.price == pytest.approx(11.988)
    assert s.stamp == pytest.approx(299.1006)
    assert s.pnl == pytest.approx(98_128.67435)
    assert s.holding_days == 5

    assert res.equity.iloc[-1] == pytest.approx(376.12525 + 597_752.5491)


def test_equity_marks_to_close_daily():
    df = _bars()
    bt = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1, 0, 0])}, settings())
    res = bt.run()
    # 49,900 × 10.5 + 余现金 376.12525
    assert res.equity.loc["2024-01-03"] == pytest.approx(524_326.12525)
    assert res.equity.loc["2024-01-02"] == pytest.approx(500_000.0)


def test_insufficient_budget_is_skipped_not_crash():
    rows = [dict(date=f"2024-01-{d:02d}", open=600.0, high=610.0, low=590.0, close=600.0,
                 volume=1e6, amount=6e8) for d in (2, 3, 4)]
    df = make_bars(rows)
    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c]
    bt = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1])},
                    settings(capital=50_000))
    res = bt.run()
    assert res.trades == []
    assert any("资金不足" in r[2] for r in res.skipped)
    assert (res.equity == 50_000.0).all()


def test_budget_is_fixed_and_does_not_compound_after_a_winning_round():
    dates = ["2024-01-02", "2024-01-03", "2024-01-04",
             "2024-01-05", "2024-01-08", "2024-01-09"]
    df = _mk(dates, [10.0, 10.0, 10.0, 20.0, 20.0, 20.0])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 0, 1, 1, 1])},
                     settings(capital=500_000)).run()

    buys = [t for t in res.trades if t.action == "buy"]
    assert len(buys) == 2
    # 第一轮了结后有现金 996,630.37375（376.12525 + 997,002 − 佣金 249.2505 − 印花税 498.501），
    # 第二轮仍只能用 500,000：249 手，成交额 498,498，佣金 124.6245，末日再加 24,900 × 20。
    b2 = buys[1]
    assert b2.date == pd.Timestamp("2024-01-08")
    assert b2.shares == 24_900  # 额度若跟着权益涨，会是 49,700
    assert b2.price == pytest.approx(20.02)
    assert b2.commission == pytest.approx(124.6245)
    assert b2.shares * b2.price + b2.commission <= 500_000
    assert res.equity.iloc[-1] == pytest.approx(996_007.74925)


def test_each_symbol_gets_independent_budget():
    a, b = _mk(D3, [10.0] * 3), _mk(D3, [20.0] * 3)
    bt = Backtester({"A": a, "B": b},
                    {"A": _positions(a, [1, 1, 1]), "B": _positions(b, [1, 1, 1])},
                    settings(capital=500_000, universe=("A", "B")))
    res = bt.run()
    ta = next(t for t in res.trades if t.symbol == "A")
    tb = next(t for t in res.trades if t.symbol == "B")
    # 每腿 25 万。A：249 手 × 10.01 = 249,249，佣金 62.31225，余 688.68775；
    # B：124 手 × 20.02 = 248,248，佣金 62.062，余 1,689.938。
    assert ta.shares == 24_900 and tb.shares == 12_400
    assert ta.commission == pytest.approx(62.31225)
    assert tb.commission == pytest.approx(62.062)
    assert res.equity.iloc[-1] == pytest.approx(688.68775 + 24_900 * 10.0
                                                + 1_689.938 + 12_400 * 20.0)


def test_fill_uses_raw_price_not_adjusted():
    df = _mk(D3, [10.0] * 3, factor=3.0)
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 0, 0])}, settings()).run()
    b, s = res.trades[0], res.trades[1]
    assert b.action == "buy" and s.action == "sell"
    assert b.price == pytest.approx(10.01)
    assert b.shares == 49_900
    assert s.price == pytest.approx(9.99)
    assert s.commission == pytest.approx(124.62525)
    assert s.stamp == pytest.approx(249.2505)


def test_commission_never_overdraws_the_budget():
    # 本金 100,100 恰好够买 10,000 股 × 10.01，加上佣金就透支，只能退到 9,900 股：
    # 成交额 99,099，佣金 24.77475，余 976.22525。
    df = _mk(D3, [10.0] * 3)
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1])},
                     settings(capital=100_100)).run()
    b = res.trades[0]
    assert b.shares == 9_900
    assert b.commission == pytest.approx(24.77475)
    assert res.equity.iloc[-1] == pytest.approx(976.22525 + 9_900 * 10.0)


def test_engine_charges_the_minimum_commission_on_both_sides():
    # 买 200 × 10.01 + 5 = 2,007，余 93；卖 200 × 9.99 − 5 − 印花税 0.999 = 1,992.001，盈亏 −14.999。
    df = _mk(D3, [10.0] * 3)
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 0, 0])},
                     settings(capital=2_100)).run()
    b, s = res.trades[0], res.trades[1]
    assert b.shares == 200
    assert b.commission == pytest.approx(5.0)
    assert s.commission == pytest.approx(5.0)
    assert s.stamp == pytest.approx(0.999)
    assert s.pnl == pytest.approx(-14.999)
    assert res.equity.iloc[-1] == pytest.approx(2_085.001)


def test_existing_position_is_never_rebought():
    # 跌到 40 时，剩下的 9,387.3775（500,000 − 490,490 − 122.6225）才够再买；
    # 价格不变的话，漏了「已持仓不再买」也测不出来。
    df = _mk(D3, [100.0, 100.0, 40.0])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1])},
                     settings(capital=500_000)).run()
    assert len(res.trades) == 1
    b = res.trades[0]
    assert b.date == pd.Timestamp("2024-01-03")
    assert b.shares == 4_900
    assert b.commission == pytest.approx(122.6225)
    assert res.equity.iloc[-1] == pytest.approx(9_387.3775 + 4_900 * 40.0)
