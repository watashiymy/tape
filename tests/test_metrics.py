import pandas as pd
import pytest

from quant.backtest.portfolio import Trade
from quant.report.metrics import compute_metrics, trade_stats


def _equity(values, start="2024-01-02"):
    idx = pd.bdate_range(start, periods=len(values))
    return pd.Series(values, index=idx, dtype=float)


def test_total_return_and_drawdown():
    m = compute_metrics(_equity([100, 110, 99]), trades=[])
    assert m["total_return"] == pytest.approx(-0.01)
    assert m["max_drawdown"] == pytest.approx(-0.10)


def test_max_drawdown_uses_running_peak_not_global_max():
    # 最高点放在低谷之后：拿全期最高点当基准会算成 −0.55。
    m = compute_metrics(_equity([100, 90, 200]), trades=[])
    assert m["max_drawdown"] == pytest.approx(-0.10)


def test_sharpe_value():
    # 日收益 [0.1, 0.2, 0.6]：均值 0.3，样本标准差 √0.07；0.3 / √0.07 × √252 = 0.3 × √3600 = 18。
    m = compute_metrics(_equity([100, 110, 132, 211.2]), trades=[])
    assert m["sharpe"] == pytest.approx(18.0)


def test_sharpe_sign_follows_returns():
    up = compute_metrics(_equity([100, 110, 132, 211.2]), trades=[])["sharpe"]
    down = compute_metrics(_equity([211.2, 132, 110, 100]), trades=[])["sharpe"]
    assert up > 0 and down < 0


def test_cagr_annualizes_by_calendar_days():
    m = compute_metrics(_equity([100.0] * 299 + [121.0]), trades=[])
    # 300 个工作日跨 419 个自然日（2024-01-02 到 2025-02-24）：1.21 ** (365.25 / 419) − 1。
    assert m["cagr"] == pytest.approx(1.21 ** (365.25 / 419) - 1)


def test_cagr_exact_four_julian_years():
    # 1461 天 = 4 × 365.25 天，正好 4 年；146.41 = 100 × 1.1⁴。
    idx = pd.DatetimeIndex([pd.Timestamp("2023-01-01"), pd.Timestamp("2027-01-01")])
    m = compute_metrics(pd.Series([100.0, 146.41], index=idx), trades=[])
    assert m["cagr"] == pytest.approx(0.1)


@pytest.mark.parametrize("first, last, told", [
    ("2024-01-02", "2024-01-02", False), ("2024-10-09", "2024-10-16", False), ("2024-01-02", "2024-12-16", False),
    ("2024-01-02", "2024-12-17", True), ("2022-12-30", "2023-12-29", True), ("2022-09-30", "2023-09-28", True)])
def test_less_than_a_year_is_not_annualised(first, last, told):
    """一周涨 1% 折成一年是 68%，没有意义。整整一年的，首尾碰上假日也要算得出来。"""
    days = pd.DatetimeIndex(sorted({pd.Timestamp(first), pd.Timestamp(last)}))
    m = compute_metrics(pd.Series([100.0, 101.0][:len(days)], index=days), trades=[])
    assert (m["cagr"] is not None) == told, m


def test_trade_stats():
    t = pd.Timestamp("2024-01-05")
    trades = [
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=100.0, holding_days=10),
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=-50.0, holding_days=20),
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=200.0, holding_days=30),
        Trade("A", "buy", t, 10, 100, 5),
    ]
    m = compute_metrics(_equity([100, 101, 102]), trades)
    assert m["n_trades"] == 3
    assert m["win_rate"] == pytest.approx(2 / 3)
    assert m["profit_factor"] == pytest.approx(300.0 / 50.0)
    assert m["avg_holding_days"] == pytest.approx(20.0)


def test_breakeven_trade_counts_as_loss():
    t = pd.Timestamp("2024-01-05")
    trades = [
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=100.0, holding_days=10),
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=0.0, holding_days=10),
    ]
    m = compute_metrics(_equity([100, 101]), trades)
    assert m["n_trades"] == 2
    assert m["win_rate"] == pytest.approx(0.5)


def test_profit_factor_none_when_no_losses():
    t = pd.Timestamp("2024-01-05")
    trades = [Trade("A", "sell", t, 10, 100, 5, 5, pnl=100.0, holding_days=10)]
    m = compute_metrics(_equity([100, 101]), trades)
    assert m["profit_factor"] is None
    assert m["win_rate"] == pytest.approx(1.0)


def test_profit_factor_zero_when_all_losses():
    t = pd.Timestamp("2024-01-05")
    trades = [
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=-30.0, holding_days=10),
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=-70.0, holding_days=20),
    ]
    m = compute_metrics(_equity([100, 99]), trades)
    assert m["profit_factor"] == 0.0
    assert m["win_rate"] == 0.0


def test_profit_factor_none_when_no_closed_trades():
    m = compute_metrics(_equity([100, 101]), trades=[])
    assert m["profit_factor"] is None


def test_flat_equity_no_crash():
    m = compute_metrics(_equity([100, 100, 100]), trades=[])
    assert m["sharpe"] == 0.0
    assert m["max_drawdown"] == 0.0


def test_trade_stats_matches_compute_metrics():
    t = pd.Timestamp("2024-01-05")
    trades = [
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=100.0, holding_days=10),
        Trade("A", "sell", t, 10, 100, 5, 5, pnl=-50.0, holding_days=20),
    ]
    m = compute_metrics(_equity([100, 101]), trades)
    s = trade_stats([100.0, -50.0], [10, 20])
    assert s == {k: m[k] for k in s}


def test_trade_stats_skips_unclosed_entries():
    s = trade_stats([100.0, None, -50.0], [10, None, 20])
    assert s["n_trades"] == 2
    assert s["win_rate"] == pytest.approx(0.5)
    assert s["avg_holding_days"] == pytest.approx(15.0)


def test_trade_stats_holding_days_may_be_missing():
    s = trade_stats([100.0, -50.0], [None, None])
    assert s["n_trades"] == 2
    assert s["avg_holding_days"] is None


def test_trade_stats_empty():
    s = trade_stats([], [])
    assert s == {"n_trades": 0, "win_rate": None,
                 "profit_factor": None, "avg_holding_days": None}


def test_trade_stats_rejects_misaligned_inputs():
    with pytest.raises(ValueError):
        trade_stats([100.0, -50.0], [10])
