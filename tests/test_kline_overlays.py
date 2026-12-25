import numpy as np
import pandas as pd
import pytest

from quant.backtest.portfolio import Trade
from quant.data.pipeline import prepare_bars
from quant.report import charts, palette
from quant.report.charts import PriceLevel, SignalMark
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


def _own(day, action="buy", shares=100, price=20.0) -> Trade:
    return Trade("x", action, pd.Timestamp(day), price, shares, 0.0)


def _marks(fig, name):
    return next(t for t in fig.data if t.name == name and t.mode == "markers")


def test_your_own_trades_are_marked_in_words_and_colors():
    df = _bars()
    buy, sell = df.index[100], df.index[110]
    fig = charts.kline_chart(df, [], "x", own=[
        _own(buy, price=20.5), _own(buy, shares=200, price=20.125), _own(sell, "sell")])
    bought, sold = _marks(fig, "你的买入"), _marks(fig, "你的卖出")
    assert list(bought.x) == [f"{buy:%Y-%m-%d}"], "同一天两笔应画成一个标记"
    assert "100 股 @ 20.50" in bought.customdata[0][0] and "200 股 @ 20.125" in bought.customdata[0][0]
    assert bought.marker.color == palette.UP and sold.marker.color == palette.DOWN
    assert bought.y[0] < df.loc[buy, "low"] and sold.y[0] > df.loc[sell, "high"]
    words = {t.name: t for t in fig.data if t.type == "scatter" and t.mode == "text"}
    assert list(words["你的买入"].text) == ["买"] and list(words["你的卖出"].text) == ["卖"]
    assert list(words["你的买入"].y) == list(bought.y), "字没有落在方块上"
    assert not any(t.showlegend for t in words.values())


@pytest.mark.parametrize("backtest, signal", [(True, False), (False, True), (True, True)])
def test_your_mark_keeps_the_same_distance_from_whatever_is_already_on_that_day(backtest, signal):
    df = _bars()
    day = df.index[100]
    alone = _marks(charts.kline_chart(df, [], "x", own=[_own(day)]), "你的买入").y[0]
    fig = charts.kline_chart(df, [_own(day)] if backtest else [], "x", own=[_own(day)],
                             signals=[SignalMark(day, "buy", "双均线交叉（信号跟踪）")] if signal else [])
    outermost = min(t.y[0] for t in fig.data if t.name in ("回测买入", "买入信号"))
    assert outermost < df.loc[day, "low"]
    assert outermost - _marks(fig, "你的买入").y[0] == pytest.approx(df.loc[day, "low"] - alone)


def test_trades_the_chart_has_no_bar_for_are_left_out():
    df = _bars(200)
    outside = [_own(df.index[10]), _own(df.index[0] - pd.Timedelta(days=9)),
               _own(df.index[-1] + pd.Timedelta(days=1))]
    fig = charts.kline_chart(df, [], "x", span="120", own=outside)
    assert not [t for t in fig.data if t.name == "你的买入"]
    fig = charts.kline_chart(df, [], "x", own=outside)
    assert list(_marks(fig, "你的买入").x) == [f"{df.index[10]:%Y-%m-%d}"]


def test_price_levels_run_across_the_chart_and_are_named_at_the_right_edge():
    df = _bars()
    mid = float(df["close"].iloc[-1])
    fig = charts.kline_chart(df, [], "x", show_title=False, levels=[
        PriceLevel("成本", mid, palette.PRIMARY), PriceLevel("止损", mid * 0.99, palette.TEXT)])
    lines = {shape.name: shape for shape in fig.layout.shapes}
    assert lines["成本"].y0 == lines["成本"].y1 == mid
    assert (lines["成本"].xref, lines["成本"].x0, lines["成本"].x1) == ("paper", 0, 1)
    labels = {a.text.split("<br>")[0]: a for a in fig.layout.annotations}
    assert labels["成本"].text == f"成本<br>{charts.price_text(mid)}"
    assert (labels["成本"].yanchor, labels["止损"].yanchor) == ("bottom", "top"), "挨得近时名字会叠在一起"
    assert fig.layout.margin.r > charts._text_px(charts.price_text(mid)), "右边留的空放不下价格"


def test_a_level_far_from_the_visible_prices_does_not_squash_the_candles():
    df = _bars()
    low, high = df["low"].min(), df["high"].max()
    near, far = high + (high - low) * 0.4, high + (high - low) * 0.6
    fig = charts.kline_chart(df, [], "x", levels=[PriceLevel("近", near, palette.TEXT),
                                                  PriceLevel("远", far, palette.TEXT)])
    assert [shape.name for shape in fig.layout.shapes] == ["近"]


def _dates(fig) -> list[str]:
    return list(fig.data[0].x)


def test_the_chart_can_stop_around_an_old_day():
    df = _bars(400)
    day = df.index[150]
    trades = [_own(df.index[k]) for k in (20, 150, 380)]
    fig = charts.kline_chart(df, trades, "600519", span="120", around=day, own=trades,
                             signals=[SignalMark(t.date, "buy", "双均线交叉（信号跟踪）") for t in trades],
                             levels=[PriceLevel("成本", float(df.loc[day, "close"]), palette.PRIMARY)])
    shown = _dates(fig)
    assert len(shown) == 120 and shown[60] == f"{day:%Y-%m-%d}", "那一天要在正中间"
    for name in ("回测买入", "买入信号", "你的买入"):
        assert list(_marks(fig, name).x) == [f"{day:%Y-%m-%d}"], f"窗口外的{name}堆到了头尾两根上"
    assert not fig.layout.shapes, "现在的成本价不该画在几百天前的价格上"
    assert fig.layout.uirevision != charts.kline_chart(df, [], "600519", span="120").layout.uirevision


@pytest.mark.parametrize("at, first, last", [(3, 0, 119), (399, 280, 399)], ids=["靠近开头", "最后一天"])
def test_the_window_around_a_day_stays_full_at_both_ends(at, first, last):
    df = _bars(400)
    shown = _dates(charts.kline_chart(df, [], "600519", span="120", around=df.index[at]))
    assert (shown[0], shown[-1], len(shown)) == (f"{df.index[first]:%Y-%m-%d}", f"{df.index[last]:%Y-%m-%d}", 120)


def test_whether_a_day_is_already_in_the_latest_window():
    df = _bars(400)
    assert charts.in_latest_window(df, df.index[280], span="120")
    assert not charts.in_latest_window(df, df.index[279], span="120")
    assert charts.in_latest_window(df, df.index[0], span="all")
    assert charts.in_latest_window(df, df.index[0], freq="W", span="120"), "周 K 上 120 根够看到那一天"
