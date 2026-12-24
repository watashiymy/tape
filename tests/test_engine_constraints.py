import pandas as pd
import pytest

from quant.backtest.engine import Backtester
from tests.conftest import make_bars
from tests.test_engine_basic import COSTS, settings, _positions


def _df(rows):
    df = make_bars(rows)
    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c] * df["adj_factor"]
    return df


def test_limit_up_blocks_buy_then_fills_next_day():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.0, low=10.0, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=11.0, high=11.0, low=10.9, close=11.0, volume=1e6, amount=1e7),
        dict(date="2024-01-04", open=11.2, high=11.5, low=11.0, close=11.3, volume=1e6, amount=1e7),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1])}, settings()).run()
    assert any("涨停" in r[2] for r in res.skipped)
    buys = [t for t in res.trades if t.action == "buy"]
    assert len(buys) == 1 and buys[0].date == pd.Timestamp("2024-01-04")


def test_one_word_limit_board_blocks_buy():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.0, low=10.0, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.9, high=10.9, low=10.9, close=10.9, volume=1e3, amount=1e4),
        dict(date="2024-01-04", open=11.0, high=11.8, low=11.0, close=11.5, volume=1e6, amount=1e7),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1])}, settings()).run()
    buys = [t for t in res.trades if t.action == "buy"]
    assert len(buys) == 1 and buys[0].date == pd.Timestamp("2024-01-04")


def test_limit_down_blocks_sell_then_fills_next_day():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.0, low=10.0, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.0, high=10.2, low=9.9, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-04", open=9.0, high=9.0, low=8.8, close=8.9, volume=1e6, amount=1e7),
        dict(date="2024-01-05", open=8.8, high=9.0, low=8.5, close=8.6, volume=1e6, amount=1e7),
    ])
    # 仓位次日才生效：写成 [1, 1, 0, 0] 的话 01-04 的目标仍是 1，不会去卖，走不到跌停那条分支。
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 0, 0, 0])}, settings()).run()
    assert any("跌停" in r[2] for r in res.skipped)
    sells = [t for t in res.trades if t.action == "sell"]
    assert len(sells) == 1 and sells[0].date == pd.Timestamp("2024-01-05")


def test_suspension_keeps_last_close_valuation():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.0, low=10.0, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.0, high=10.5, low=10.0, close=10.4, volume=1e6, amount=1e7),
        dict(date="2024-01-05", open=10.5, high=10.8, low=10.3, close=10.6, volume=1e6, amount=1e7),
    ])
    # B 全程空仓，只为让 01-04 出现在日历里（日历是各标的日期的并集）。
    two = _df([
        dict(date="2024-01-02", open=5.0, high=5.0, low=5.0, close=5.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=5.0, high=5.1, low=4.9, close=5.0, volume=1e6, amount=1e7),
        dict(date="2024-01-04", open=5.0, high=5.2, low=5.0, close=5.1, volume=1e6, amount=1e7),
        dict(date="2024-01-05", open=5.1, high=5.3, low=5.0, close=5.2, volume=1e6, amount=1e7),
    ])
    res = Backtester(
        {"A": df, "B": two},
        {"A": _positions(df, [1, 1, 1]), "B": _positions(two, [0, 0, 0, 0])},
        settings(universe=("A", "B")),
    ).run()
    assert "2024-01-04" in res.equity.index.strftime("%Y-%m-%d")
    buys = [t for t in res.trades if t.symbol == "A" and t.action == "buy"]
    qty = buys[0].shares
    cash_a = 250_000 - buys[0].shares * buys[0].price - buys[0].commission
    assert res.equity.loc["2024-01-04"] == pytest.approx(cash_a + qty * 10.4 + 250_000)


def test_ex_dividend_adjusts_shares_and_nav_continuous():
    df = _df([
        dict(date="2024-01-02", open=100.0, high=100.0, low=100.0, close=100.0, volume=1e6, amount=1e8, adj_factor=1.0),
        dict(date="2024-01-03", open=100.0, high=101.0, low=99.0, close=100.0, volume=1e6, amount=1e8, adj_factor=1.0),
        dict(date="2024-01-04", open=80.0, high=81.0, low=79.5, close=80.0, volume=1e6, amount=1e8, adj_factor=1.25),
        dict(date="2024-01-05", open=80.0, high=82.0, low=79.0, close=81.0, volume=1e6, amount=1e8, adj_factor=1.25),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1, 1])},
                     settings(capital=50_000)).run()
    b = [t for t in res.trades if t.action == "buy"][0]
    assert b.shares == 400
    # 除权前 400 × 100，除权后 500 × 80，市值相等。
    eq_before = res.equity.loc["2024-01-03"]
    eq_after = res.equity.loc["2024-01-04"]
    assert eq_after == pytest.approx(eq_before)


def test_t_plus_1_guard():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.0, low=10.0, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.0, high=10.5, low=9.9, close=10.2, volume=1e6, amount=1e7),
    ])
    bt = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1])}, settings())
    from quant.backtest.portfolio import Slot
    slot = Slot(symbol="TEST", cash=0.0, shares=100.0,
                entry_date=pd.Timestamp("2024-01-03"), cost_basis=1000.0,
                last_close=10.0, last_factor=1.0)
    trades, skipped = [], []
    # 目标仓位隔日才生效，run() 走不到「当天买当天卖」，只能直接调私有方法。
    bt._try_sell(slot, df.loc[pd.Timestamp("2024-01-03")], pd.Timestamp("2024-01-03"), trades, skipped)
    assert trades == [] and any("T+1" in r[2] for r in skipped)


def test_ex_dividend_day_is_not_mistaken_for_a_limit_board():
    df = _df([
        dict(date="2024-01-02", open=100.0, high=100.0, low=100.0, close=100.0,
             volume=1e6, amount=1e8, adj_factor=1.0),
        dict(date="2024-01-03", open=100.0, high=101.0, low=99.0, close=100.0,
             volume=1e6, amount=1e8, adj_factor=1.0),
        dict(date="2024-01-04", open=50.0, high=50.5, low=49.5, close=50.0,
             volume=1e6, amount=1e8, adj_factor=2.0),
        dict(date="2024-01-05", open=50.0, high=51.0, low=49.0, close=50.5,
             volume=1e6, amount=1e8, adj_factor=2.0),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 0, 0, 0])},
                     settings(capital=50_000)).run()
    assert res.skipped == []
    sells = [t for t in res.trades if t.action == "sell"]
    assert len(sells) == 1 and sells[0].date == pd.Timestamp("2024-01-04")


def test_ex_dividend_day_one_word_limit_up_still_blocks_buy():
    df = _df([
        dict(date="2024-01-02", open=100.0, high=100.0, low=100.0, close=100.0,
             volume=1e6, amount=1e8, adj_factor=1.0),
        # 昨收 100 除权后是 50，55 正好是涨停价；拿 100 去比就成了大跌。
        dict(date="2024-01-03", open=55.0, high=55.0, low=55.0, close=55.0,
             volume=1e3, amount=1e5, adj_factor=2.0),
        dict(date="2024-01-04", open=56.0, high=58.0, low=55.5, close=57.0,
             volume=1e6, amount=1e8, adj_factor=2.0),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 1])},
                     settings(capital=50_000)).run()
    assert any("涨停" in r[2] for r in res.skipped)
    buys = [t for t in res.trades if t.action == "buy"]
    assert len(buys) == 1 and buys[0].date == pd.Timestamp("2024-01-04")


def test_ex_dividend_scales_shares_by_factor_ratio_not_by_factor():
    # 因子从 2.0 起步：从 1.0 起步时，乘 f 和乘 f/last_factor 结果一样，分不出对错。
    df = _df([
        dict(date="2024-01-02", open=100.0, high=100.0, low=100.0, close=100.0,
             volume=1e6, amount=1e8, adj_factor=2.0),
        dict(date="2024-01-03", open=100.0, high=101.0, low=99.0, close=100.0,
             volume=1e6, amount=1e8, adj_factor=2.0),
        dict(date="2024-01-04", open=80.0, high=81.0, low=79.5, close=80.0,
             volume=1e6, amount=1e8, adj_factor=2.5),
        dict(date="2024-01-05", open=80.0, high=82.0, low=79.0, close=81.0,
             volume=1e6, amount=1e8, adj_factor=2.5),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 0, 0])},
                     settings(capital=50_000)).run()
    # 400 × 100.1 + 佣金 10.01 之后余现金 9,949.99，加上 400 × 100（除权后 500 × 80）。
    assert res.equity.loc["2024-01-03"] == pytest.approx(49_949.99)
    assert res.equity.loc["2024-01-04"] == pytest.approx(49_949.99)
    sells = [t for t in res.trades if t.action == "sell"]
    assert len(sells) == 1 and sells[0].shares == 500.0


def test_moderate_gap_up_is_not_a_limit_board():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.1, low=9.9, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.5, high=10.8, low=10.4, close=10.7, volume=1e6, amount=1e7),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1])}, settings()).run()
    assert res.skipped == []
    buys = [t for t in res.trades if t.action == "buy"]
    assert len(buys) == 1 and buys[0].date == pd.Timestamp("2024-01-03")


def test_moderate_gap_down_is_not_a_limit_board():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.1, low=9.9, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.0, high=10.2, low=9.9, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-04", open=9.5, high=9.7, low=9.3, close=9.4, volume=1e6, amount=1e7),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 0, 0])}, settings()).run()
    assert res.skipped == []
    sells = [t for t in res.trades if t.action == "sell"]
    assert len(sells) == 1 and sells[0].date == pd.Timestamp("2024-01-04")


def test_limit_thresholds_are_inclusive_at_the_boundary():
    # 昨收取 10.0：10.0 × 1.095 的浮点结果恰好是 10.95，能正好测到边界。
    on = _df([
        dict(date="2024-01-02", open=10.0, high=10.1, low=9.9, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.95, high=11.2, low=10.9, close=11.0, volume=1e6, amount=1e7),
    ])
    res_on = Backtester({"TEST": on}, {"TEST": _positions(on, [1, 1])}, settings()).run()
    assert any("涨停" in r[2] for r in res_on.skipped) and res_on.trades == []

    off = _df([
        dict(date="2024-01-02", open=10.0, high=10.1, low=9.9, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.94, high=11.2, low=10.9, close=11.0, volume=1e6, amount=1e7),
    ])
    res_off = Backtester({"TEST": off}, {"TEST": _positions(off, [1, 1])}, settings()).run()
    assert res_off.skipped == [] and len(res_off.trades) == 1


def test_one_word_limit_down_blocks_sell_then_fills_next_day():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.1, low=9.9, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.0, high=10.2, low=9.9, close=10.0, volume=1e6, amount=1e7),
        # 只跌 5%，够不到 −9.5% 的阈值，要靠「一字板」那条判据才认得出。
        dict(date="2024-01-04", open=9.5, high=9.5, low=9.5, close=9.5, volume=1e3, amount=1e4),
        dict(date="2024-01-05", open=9.5, high=9.7, low=9.4, close=9.6, volume=1e6, amount=1e7),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 0, 0, 0])}, settings()).run()
    assert any("跌停" in r[2] for r in res.skipped)
    sells = [t for t in res.trades if t.action == "sell"]
    assert len(sells) == 1 and sells[0].date == pd.Timestamp("2024-01-05")


def test_flat_one_word_bar_is_not_a_limit_board():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.1, low=9.9, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-03", open=10.0, high=10.0, low=10.0, close=10.0, volume=1e3, amount=1e4),
        dict(date="2024-01-04", open=10.0, high=10.3, low=9.8, close=10.0, volume=1e6, amount=1e7),
        dict(date="2024-01-05", open=10.0, high=10.0, low=10.0, close=10.0, volume=1e3, amount=1e4),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 1, 0, 0])}, settings()).run()
    assert res.skipped == []
    assert [(t.action, t.date) for t in res.trades] == [
        ("buy", pd.Timestamp("2024-01-03")), ("sell", pd.Timestamp("2024-01-05"))]


def test_limit_down_is_judged_on_raw_price_not_adjusted_price():
    df = _df([
        dict(date="2024-01-02", open=10.0, high=10.1, low=9.9, close=10.0,
             volume=1e6, amount=1e7, adj_factor=5.0),
        dict(date="2024-01-03", open=10.0, high=10.2, low=9.9, close=10.0,
             volume=1e6, amount=1e7, adj_factor=5.0),
        dict(date="2024-01-04", open=9.0, high=9.2, low=8.8, close=9.0,
             volume=1e6, amount=1e7, adj_factor=5.0),
        dict(date="2024-01-05", open=9.0, high=9.2, low=8.9, close=9.1,
             volume=1e6, amount=1e7, adj_factor=5.0),
    ])
    res = Backtester({"TEST": df}, {"TEST": _positions(df, [1, 0, 0, 0])}, settings()).run()
    assert any("跌停" in r[2] for r in res.skipped)
    sells = [t for t in res.trades if t.action == "sell"]
    assert len(sells) == 1 and sells[0].date == pd.Timestamp("2024-01-05")
