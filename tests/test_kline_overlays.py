import numpy as np
import pandas as pd
import pytest

from quant.data.pipeline import prepare_bars
from quant.report import charts, palette
from quant.report.charts import SignalMark
from quant.strategy.donchian import Donchian
from quant.strategy.ma_cross import MaCross
from quant.strategy.tsmom import TSMomentum
from tests.conftest import make_bars

EX_DAY = 60


def _bars(n: int = 120) -> pd.DataFrame:
    """第 EX_DAY 根除权：价格腰斩，复权因子翻倍。"""
    days = pd.bdate_range("2026-01-05", periods=n)
    adj = 20 + 3 * np.sin(np.arange(n) / 7) + np.arange(n) * 0.02
    factor = np.where(np.arange(n) < EX_DAY, 1.0, 2.0)
    close = adj / factor
    raw = make_bars([{"date": d, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                      "volume": 2_000_000, "amount": 1e8, "adj_factor": f}
                     for d, c, f in zip(days, close, factor)])
    return prepare_bars(raw)[0]


def _line(lines, prefix):
    return next(line for line in lines if line.name.startswith(prefix)).values


def test_the_periods_in_the_names_come_from_the_strategies():
    lines = charts.strategy_lines(_bars(), [MaCross(5, 15), Donchian(entry_n=12, exit_n=6),
                                            TSMomentum()])
    assert [line.name for line in lines] == [
        "5 日均线", "15 日均线", "进场通道（12 日）", "离场通道（6 日）"]


def test_lines_agree_with_the_strategy_across_an_ex_rights_day():
    df = _bars()
    strat = MaCross(5, 15)
    lines = charts.strategy_lines(df, [strat, Donchian(entry_n=12, exit_n=6)])

    fast, slow = _line(lines, "5 日"), _line(lines, "15 日")
    assert ((fast > slow).astype(int) == strat.generate_positions(df)).all()

    adj, shown = df["adj_close"].tolist(), df["close"]
    above = [i >= 12 and adj[i] > max(adj[i - 12:i]) for i in range(len(df))]
    below = [i >= 6 and adj[i] < min(adj[i - 6:i]) for i in range(len(df))]
    assert (shown > _line(lines, "进场")).tolist() == above
    assert (shown < _line(lines, "离场")).tolist() == below
    assert any(above[EX_DAY - 5:EX_DAY + 12] + below[EX_DAY - 5:EX_DAY + 12]), "除权日附近没有突破，等于没测到"


def test_lines_are_drawn_at_the_raw_price_level_after_the_split():
    df = _bars()
    slow = _line(charts.strategy_lines(df, [MaCross(5, 15)]), "15 日")
    gap = (slow / df["close"] - 1).abs().dropna()
    assert gap.max() < 0.3, "线和 K 线不在一个价位上，没有折回原始价"


def test_weekly_bars_show_the_daily_line_on_the_last_day_of_the_week():
    df = _bars()
    lines = charts.strategy_lines(df, [MaCross(5, 15)])
    fig = charts.kline_chart(df, [], "x", freq="W", lines=lines)
    trace = next(t for t in fig.data if t.name == "5 日均线")
    assert len(trace.x) < 30
    want = _line(lines, "5 日")
    for day, value in list(zip(trace.x, trace.y))[3:]:
        assert value == pytest.approx(want[pd.Timestamp(day)], abs=0.001)


def test_signals_sit_on_their_day_in_the_direction_color():
    df = _bars()
    buy, sell = df.index[100], df.index[110]
    fig = charts.kline_chart(df, [], "x", signals=[
        SignalMark(buy, "buy", "双均线交叉（全市场扫描）"),
        SignalMark(buy, "buy", "双均线交叉（信号跟踪）"),
        SignalMark(sell, "sell", "双均线交叉（信号跟踪）")])
    marks = {t.name: t for t in fig.data if t.name in ("买入信号", "卖出信号")}
    assert list(marks["买入信号"].x) == [f"{buy:%Y-%m-%d}"], "同一天两条应画成一个标记"
    assert "全市场扫描" in marks["买入信号"].customdata[0][0]
    assert "信号跟踪" in marks["买入信号"].customdata[0][0]
    assert marks["买入信号"].marker.color == palette.UP
    assert marks["卖出信号"].marker.color == palette.DOWN
    assert marks["买入信号"].y[0] < df.loc[buy, "low"]
    assert marks["卖出信号"].y[0] > df.loc[sell, "high"]


def test_signals_outside_the_window_are_not_piled_on_its_edge():
    df = _bars(200)
    fig = charts.kline_chart(df, [], "x", span="120", signals=[
        SignalMark(df.index[10], "buy", "早于窗口"),
        SignalMark(df.index[-1] + pd.Timedelta(days=5), "buy", "晚于最后一根")])
    assert not [t for t in fig.data if t.name == "买入信号"]


def test_volume_is_in_wan_hands_on_its_own_fixed_axis():
    df = _bars()
    fig = charts.kline_chart(df, [], "x", volume=True)
    bars = next(t for t in fig.data if t.type == "bar")
    assert bars.y[0] == pytest.approx(2.0), "200 万股是 2 万手"
    assert fig.layout.yaxis2.fixedrange is True
    assert fig.layout.yaxis2.domain[1] < fig.layout.yaxis.domain[0]


def test_nothing_extra_is_drawn_by_default():
    fig = charts.kline_chart(_bars(), [], "x")
    assert [t.type for t in fig.data] == ["candlestick"]
