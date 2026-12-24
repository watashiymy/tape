import pandas as pd
import pytest

from quant.config import OverlaysCfg, TrendFilterCfg
from quant.data.pipeline import prepare_bars
from quant.signal.market_scan import MIN_BARS, classify_and_scan, sort_signals
from quant.strategy.base import Strategy
from tests.conftest import make_bars

EXPECTED = pd.Timestamp("2024-06-28").date()

OFF = OverlaysCfg()


def scan_bars(n=MIN_BARS, end="2024-06-28", closes=None, amounts=None, factors=None,
              symbol="600000", name="浦发银行"):
    dates = pd.bdate_range(end=end, periods=n)
    closes = closes if closes is not None else [10.0] * n
    amounts = amounts if amounts is not None else [1e8] * n
    factors = factors if factors is not None else [1.0] * n
    rows = [dict(date=d.strftime("%Y-%m-%d"), open=c, high=c * 1.05, low=c * 0.95,
                 close=c, volume=1e6, amount=a, adj_factor=f)
            for d, c, a, f in zip(dates, closes, amounts, factors)]
    df, _warns = prepare_bars(make_bars(rows))
    df.attrs["symbol"], df.attrs["name"] = symbol, name
    return df


class TailStub(Strategy):
    def __init__(self, name, tail):
        self.name, self.tail = name, list(tail)

    def generate_positions(self, df):
        vals = [0] * (len(df) - len(self.tail)) + self.tail
        return pd.Series(vals, index=df.index, dtype=int)


BUY = TailStub("buy", [0, 1])
HOLD = TailStub("hold", [1, 1])
SELL = TailStub("sell", [1, 0])


class ExplodingStrategy(Strategy):
    name = "exploding"

    def generate_positions(self, df):
        raise AssertionError("被跳过的标的不应执行策略")


def test_stale_when_latest_bar_before_expected():
    bars = scan_bars(end="2024-06-27")
    assert classify_and_scan(bars, [ExplodingStrategy()], EXPECTED, 5e7, overlays=OFF) == ([], "stale")


def test_date_truncation_scans_as_of_expected_ignoring_later_bars():
    n = MIN_BARS + 10
    dates = pd.bdate_range(end="2024-07-12", periods=n)
    closes = [float(i + 1) for i in range(n)]  # 每根收盘价都不同，取错行才看得出来
    bars = scan_bars(n=n, end="2024-07-12", closes=closes)
    expected = dates[MIN_BARS - 1].date()
    signals, skip = classify_and_scan(bars, [BUY], expected, 5e7, overlays=OFF)
    assert skip is None
    assert [(s["date"], s["close"]) for s in signals] == [
        (str(expected), float(MIN_BARS))]


def test_date_truncation_applies_before_warmup_count():
    n = MIN_BARS + 10
    dates = pd.bdate_range(end="2024-07-12", periods=n)
    bars = scan_bars(n=n, end="2024-07-12")
    expected = dates[99].date()
    assert classify_and_scan(bars, [BUY], expected, 5e7, overlays=OFF) == ([], "insufficient_history")


def test_insufficient_history_below_min_bars():
    bars = scan_bars(n=MIN_BARS - 1)
    assert classify_and_scan(bars, [ExplodingStrategy()], EXPECTED, 5e7, overlays=OFF) == (
        [], "insufficient_history")


def test_exactly_min_bars_passes_warmup():
    bars = scan_bars(n=MIN_BARS)
    signals, skip = classify_and_scan(bars, [HOLD], EXPECTED, 5e7, overlays=OFF)
    assert (signals, skip) == ([], None)


def test_the_trend_filter_needs_history_for_both_today_and_yesterday():
    on = OverlaysCfg(trend_filter=TrendFilterCfg(enabled=True, n=200))
    rising = [10.0 + 0.01 * i for i in range(201)]

    def scan_last(n):
        bars = scan_bars(n=n, closes=rising[-n:])
        return classify_and_scan(bars, [HOLD], EXPECTED, 5e7, overlays=on)

    for n in (MIN_BARS, 199, 200):
        assert scan_last(n) == ([], "insufficient_history"), n
    assert scan_last(201) == ([], None)


def test_st_on_latest_bar_skipped():
    bars = scan_bars()
    bars.loc[bars.index[-1], "is_st"] = 1
    assert classify_and_scan(bars, [ExplodingStrategy()], EXPECTED, 5e7, overlays=OFF) == ([], "is_st")


def test_historical_st_with_clean_latest_bar_not_skipped():
    bars = scan_bars()
    bars.loc[bars.index[0], "is_st"] = 1
    signals, skip = classify_and_scan(bars, [BUY], EXPECTED, 5e7, overlays=OFF)
    assert skip is None and len(signals) == 1


def test_is_st_checked_before_liquidity():
    bars = scan_bars(amounts=[1e6] * MIN_BARS)
    bars.loc[bars.index[-1], "is_st"] = 1
    assert classify_and_scan(bars, [ExplodingStrategy()], EXPECTED, 5e7, overlays=OFF) == ([], "is_st")


def test_low_liquidity_skipped():
    bars = scan_bars(amounts=[1e7] * MIN_BARS)
    assert classify_and_scan(bars, [ExplodingStrategy()], EXPECTED, 5e7, overlays=OFF) == (
        [], "low_liquidity")


def test_liquidity_uses_last_20_bars_mean():
    amounts = [1e10] * (MIN_BARS - 20) + [1e7] * 20
    bars = scan_bars(amounts=amounts)
    assert classify_and_scan(bars, [ExplodingStrategy()], EXPECTED, 5e7, overlays=OFF) == (
        [], "low_liquidity")


def test_liquidity_at_threshold_passes():
    bars = scan_bars(amounts=[5e7] * MIN_BARS)
    assert classify_and_scan(bars, [HOLD], EXPECTED, 5e7, overlays=OFF) == ([], None)


def test_only_new_buy_emits_signal():
    bars = scan_bars()
    signals, skip = classify_and_scan(bars, [BUY, HOLD, SELL], EXPECTED, 5e7, overlays=OFF)
    assert skip is None
    assert [s["strategy"] for s in signals] == ["buy"]


def test_two_strategies_can_both_signal_same_symbol():
    bars = scan_bars()
    signals, skip = classify_and_scan(bars, [BUY, TailStub("buy2", [0, 1])], EXPECTED, 5e7, overlays=OFF)
    assert skip is None
    assert [s["strategy"] for s in signals] == ["buy", "buy2"]


def test_no_signal_returns_none_skip_and_empty_list():
    assert classify_and_scan(scan_bars(), [HOLD], EXPECTED, 5e7, overlays=OFF) == ([], None)


def test_signal_record_fields():
    closes = [10.0] * (MIN_BARS - 1) + [11.0]
    amounts = [1e8] * (MIN_BARS - 1) + [2e8]  # 近 20 日均额 (19 × 1e8 + 2e8) / 20 = 1.05e8
    bars = scan_bars(closes=closes, amounts=amounts, symbol="000333", name="美的集团")
    signals, skip = classify_and_scan(bars, [BUY], EXPECTED, 5e7, overlays=OFF)
    assert skip is None and len(signals) == 1
    s = signals[0]
    assert s["date"] == "2024-06-28"
    assert s["symbol"] == "000333"
    assert s["name"] == "美的集团"
    assert s["strategy"] == "buy"
    assert s["close"] == 11.0
    assert s["pct_chg"] == pytest.approx(10.0)
    assert s["amount"] == 2e8
    assert s["amount_ratio_20d"] == pytest.approx(2e8 / 1.05e8, rel=1e-3)


def test_pct_chg_uses_adjusted_close_across_ex_div_day():
    closes = [10.0] * (MIN_BARS - 1) + [5.05]
    factors = [1.0] * (MIN_BARS - 1) + [2.0]
    bars = scan_bars(closes=closes, factors=factors)
    signals, skip = classify_and_scan(bars, [BUY], EXPECTED, 5e7, overlays=OFF)
    assert skip is None
    # 复权价 10 → 5.05 × 2 = 10.1，涨 1%；close 仍给原始价。
    assert signals[0]["pct_chg"] == pytest.approx(1.0)
    assert signals[0]["close"] == 5.05


def test_sort_signals_by_amount_desc():
    sigs = [{"symbol": "a", "strategy": "s", "amount": 1e8},
            {"symbol": "b", "strategy": "s", "amount": 3e8},
            {"symbol": "c", "strategy": "s", "amount": 2e8}]
    assert [s["symbol"] for s in sort_signals(sigs)] == ["b", "c", "a"]


def test_sort_signals_tie_breaks_by_symbol_then_strategy():
    sigs = [{"symbol": "b", "strategy": "s2", "amount": 1e8},
            {"symbol": "b", "strategy": "s1", "amount": 1e8},
            {"symbol": "a", "strategy": "s9", "amount": 1e8}]
    assert [(s["symbol"], s["strategy"]) for s in sort_signals(sigs)] == [
        ("a", "s9"), ("b", "s1"), ("b", "s2")]
