from dataclasses import replace
import math

import pandas as pd
import pytest

from quant.research.engine import Plan, simulate
from quant.research.markets import Asset

STOCK = Asset("US", "XYZ", "stock")
ETF = Asset("US", "SPY", "etf")
BTC = Asset("CRYPTO", "BTC-USD", "crypto")
PLAN = Plan("tsmom", {"lookback": 1}, 1000., 0., 0., "daily", 1., "2024-01-01", "2024-12-31")
ROTATION = replace(PLAN, strategy="rotation", params={"lookback": 1, "top_n": 1})


def bars(closes, opens=None, start="2024-01-02", freq="B"):
    return pd.DataFrame({"adj_close": closes, "adj_open": opens if opens else closes,
                         "amount": list(range(1, len(closes) + 1))},
                        index=pd.date_range(start, periods=len(closes), freq=freq, name="date"))


def test_one_day_after_warmup_buys_at_open_and_end_of_day_target_is_not_filled():
    df = bars([8, 10, 5, 1000], [8, 9, 20, 500])
    plan = replace(PLAN, start="2024-01-04", end="2024-01-04")
    result = simulate(plan, {STOCK: df})
    assert result.equity.tolist() == [1000, 250]
    assert result.benchmark.tolist() == [1000, 250]
    trade, = result.trades.itertuples()
    assert trade.signal_date == df.index[1]
    assert trade.date == df.index[2]
    assert trade.price == 20
    assert trade.shares == 50
    held, = result.holdings.itertuples()
    assert (held.symbol, held.shares, held.value, held.weight) == ("XYZ", 50, 250, 1)
    assert (held.target_weight, held.delta_value) == (0, -250)
    assert result.metrics["max_drawdown"] == -0.75
    assert result.metrics["sharpe"] == 0
    assert result.metrics["cagr"] is None


def test_trades_at_open_are_unchanged_by_close_or_future_prices():
    a, b = bars([1, 3, 4, 1, 100]), bars([4, 1, 2, 5, 1])
    full = simulate(ROTATION, {ETF: a, STOCK: b})
    assert set(full.trades.action) == {"buy", "sell"}
    for k in range(1, len(a) + 1):
        day = a.index[k - 1]
        short = simulate(ROTATION, {ETF: a.iloc[:k], STOCK: b.iloc[:k]})
        pd.testing.assert_series_equal(short.equity, full.equity.loc[:day])
        pd.testing.assert_series_equal(short.benchmark, full.benchmark.loc[:day])
        with_different_close = a.iloc[:k].copy()
        with_different_close.loc[day, "adj_close"] *= 1000
        other = simulate(ROTATION, {ETF: with_different_close, STOCK: b.iloc[:k]})
        pd.testing.assert_frame_equal(short.trades, other.trades)
        assert (short.trades["date"] > short.trades["signal_date"]).all()


def test_fee_and_slippage_cash_accounting_and_full_exit():
    df = bars([8, 10, 7, 4], [8, 10, 15, 6])
    result = simulate(replace(PLAN, fee_bps=5, slippage_bps=20), {STOCK: df})
    units = 1000 / (15 * 1.002 * 1.0005)
    cash = units * 6 * 0.998 * 0.9995
    assert result.equity.tolist() == pytest.approx([1000., 1000., 1000., units * 7, cash])
    assert result.trades.price.tolist() == pytest.approx([15 * 1.002, 6 * 0.998])
    assert result.trades.shares.tolist() == pytest.approx([units] * 2)
    assert result.metrics["fees"] == pytest.approx((15 * 1.002 + 6 * 0.998) * units * 0.0005)
    assert result.metrics["slippage"] == pytest.approx((15 + 6) * units * 0.002)
    assert result.metrics["cash"] == pytest.approx(cash)
    assert result.metrics["n_trades"] == 2
    assert result.holdings.value.sum() == pytest.approx(0)


def test_rotation_switch_sells_first_and_tie_breaking_is_independent_of_input_order():
    # 第二日同分，先选 SPY。第三日 XYZ 跑赢，在第四日换仓。
    a, b = bars([1, 2, 3, 4]), bars([1, 2, 4, 8])
    r = simulate(ROTATION, {STOCK: b, ETF: a})
    assert r.trades.symbol.tolist() == ["SPY", "SPY", "XYZ"]
    assert r.trades.action.tolist() == ["buy", "sell", "buy"]
    assert r.trades.amount.tolist() == pytest.approx([1000, 4000 / 3, 4000 / 3])
    assert r.metrics["cash"] == pytest.approx(0)
    other = simulate(ROTATION, {ETF: a, STOCK: b})
    pd.testing.assert_frame_equal(r.trades, other.trades)


def test_proportional_buy_and_caps_leave_remainder_as_cash():
    data = {STOCK: bars([10, 20, 30]), ETF: bars([1, 2, 3])}
    all_in = simulate(replace(PLAN, fee_bps=100), data)
    assert all_in.trades.amount.tolist() == pytest.approx([500 / 1.01] * 2)
    assert all_in.metrics["cash"] == pytest.approx(0)
    limited = simulate(replace(PLAN, max_weight=.3), data)
    assert limited.trades.amount.tolist() == pytest.approx([300] * 2)
    assert limited.metrics["cash"] == pytest.approx(400)
    assert limited.holdings.target_weight.tolist() == pytest.approx([.3] * 2)


def test_missing_data_freezes_and_marks_at_last_close_until_resumption():
    a = bars([1, 4, 4, 99, 2, 4])
    b = bars([1, 2, 3, 6, 6, 6])
    interrupted = a.drop(a.index[3])
    result = simulate(ROTATION, {STOCK: interrupted, ETF: b})
    assert result.equity.loc[a.index[3]] == 1000
    assert result.equity.loc[a.index[4]] == 500
    assert result.trades.date.tolist() == [a.index[2], a.index[5], a.index[5]]
    assert result.trades.action.tolist() == ["buy", "sell", "buy"]
    assert result.warnings
    frozen = simulate(ROTATION, {STOCK: a.iloc[:3], ETF: b})
    assert frozen.equity.iloc[-1] == 1000
    assert frozen.holdings.target_weight.sum() == pytest.approx(1)
    assert (frozen.holdings.delta_value == 0).all()


def test_benchmark_holds_late_listing_sleeve_as_cash_until_its_own_first_open():
    a, b = bars([1, 2, 3, 4]), bars([2, 4], [1, 5], start="2024-01-04")
    r = simulate(PLAN, {STOCK: a, ETF: b})
    assert r.benchmark.tolist() == [1000, 1000, 1500, 2500, 4000]
    assert r.metrics["benchmark_return"] == 3
    assert r.metrics["excess_return"] == r.metrics["total_return"] - 3


def test_a_multi_day_suspension_does_not_block_trades_in_the_rest_of_the_portfolio():
    held = bars([1, 1.5, 2])
    liquid = bars([1, 1.5, 2, 1, 1])
    r = simulate(PLAN, {STOCK: held, ETF: liquid})
    # 持有一半停牌资产，另一半的离场指令在第二个停牌日执行。
    sell, = r.trades.loc[r.trades.action == "sell"].itertuples()
    assert sell.symbol == ETF.symbol and sell.date == liquid.index[-1]
    assert r.metrics["cash"] == 250
    assert r.equity.iloc[-1] == 750


@pytest.mark.parametrize("period,day", [("weekly", "2024-01-29"), ("monthly", "2024-02-01")])
def test_next_period_first_bar_is_an_open_after_the_signal(period, day):
    df = bars([1, 2, 3, 4, 5, 6, 7], start="2024-01-24")
    r = simulate(replace(PLAN, rebalance=period, start="2024-01-26"), {ETF: df})
    assert r.trades.date.tolist() == [pd.Timestamp(day)]
    assert r.trades.signal_date.iloc[0] == df.index[df.index.get_loc(day) - 1]


def test_market_specific_annualization_and_fractional_shares():
    prices = bars([1000, 3000, 5000, 8000, 2000], freq="D")
    coin = simulate(PLAN, {BTC: prices})
    stock = simulate(PLAN, {STOCK: prices})
    assert coin.trades.shares.iloc[0] == pytest.approx(.2)
    for metric in ("sharpe", "volatility"):
        assert coin.metrics[metric] == pytest.approx(stock.metrics[metric] * math.sqrt(365 / 252))


@pytest.mark.parametrize("base", [PLAN, ROTATION])
def test_trend_gate_applies_to_both_strategy_paths(base):
    df = bars([100, 1, 2, 3])
    assert not simulate(base, {STOCK: df}).trades.empty
    filtered = simulate(replace(base, trend_n=3), {STOCK: df})
    assert filtered.trades.empty
    assert filtered.warnings


@pytest.mark.parametrize("strategy,params", [
    ("ma_cross", {"fast": 1, "slow": 2}),
    ("donchian", {"entry_n": 1, "exit_n": 1, "amount_n": 1, "amount_ratio": 1}),
])
def test_existing_strategies_use_adjusted_prices_and_no_market_specific_lot_size(strategy, params):
    df = bars([500, 600, 800, 400, 900])
    df["close"] = [500, 600, 400, 200, 450]
    plan = replace(PLAN, strategy=strategy, params=params)
    result = simulate(plan, {Asset("HK", "00700", "stock"): df})
    assert result.trades.action.tolist() == ["buy", "sell"]
    assert result.trades.shares.tolist() == pytest.approx([1.25, 1.25])
    assert result.equity.iloc[-1] == pytest.approx(1125)


@pytest.mark.parametrize("change", [
    {"capital": float("nan")}, {"fee_bps": -1}, {"slippage_bps": 10000}, {"max_weight": 1.1},
    {"max_weight": 0}, {"trend_n": -1}, {"strategy": "unknown"}, {"rebalance": "foo"},
    {"start": "2025-01-01"}, {"params": {"lookback": 0}}, {"params": {"unknown": 42}},
    {"strategy": "rotation", "params": {"lookback": 2, "top_n": 2}},
])
def test_bad_plans_fail_before_execution(change):
    with pytest.raises(ValueError):
        simulate(replace(PLAN, **change), {ETF: bars([1, 2])})


def test_reject_mixed_markets_and_invalid_series():
    df = bars([1, 2, 3])
    with pytest.raises(ValueError, match="同一市场"):
        simulate(PLAN, {ETF: df, BTC: df})  # 同为 USD 但交易日历不同
    with pytest.raises(ValueError, match="重复"):
        simulate(PLAN, {ETF: pd.concat([df, df])})
    with pytest.raises(ValueError, match="复权"):
        simulate(PLAN, {ETF: bars([1, 0, 3])})
    with pytest.raises(ValueError, match="没有行情"):
        simulate(PLAN, {ETF: df, STOCK: bars([1, 2], start="2025-01-01")})
