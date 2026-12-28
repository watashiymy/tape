import re
import math
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from quant.report import charts, palette
from quant.report.charts import (breadth_chart, equity_chart, journal_cum_pnl_chart,
                                 source_compare_chart)
from quant.report.metrics import compute_metrics

HEX = re.compile(r"#[0-9A-Fa-f]{3,8}\b")


def _eq(values, start="2024-01-02"):
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)), dtype=float)


def test_equity_chart_smoke(tmp_path):
    idx = pd.bdate_range("2024-01-02", periods=10)
    eq = pd.Series(range(100, 110), index=idx, dtype=float)
    bench = {"沪深300": pd.Series(range(100, 120, 2), index=idx, dtype=float)}
    fig = equity_chart(eq, bench)
    assert len(fig.data) == 4
    out = tmp_path / "report.html"
    fig.write_html(out)
    assert out.stat().st_size > 0


def test_equity_and_benchmark_both_start_at_one():
    eq = _eq([200.0, 220.0, 180.0])
    bench = {"HS300": pd.Series([400.0, 440.0, 400.0], index=eq.index)}
    fig = equity_chart(eq, bench)
    assert [t.y[0] for t in fig.data[:3]] == pytest.approx([1.0, 1.0, 1.0])
    assert list(fig.data[0].y) == pytest.approx([1.0, 1.1, 0.9])


def test_drawdown_uses_running_peak_not_global_max():
    # 最高点要在低谷之后：误用全期最高当基准，会得到 [-0.5, -0.55, 0, -0.25]。
    fig = equity_chart(_eq([100.0, 90.0, 200.0, 150.0]), {})
    dd = fig.data[-1]
    assert dd.name == "回撤"
    assert list(dd.y) == pytest.approx([0.0, -0.1, 0.0, -0.25])


def test_drawdown_matches_metrics_max_drawdown():
    eq = _eq([100.0, 130.0, 91.0, 120.0, 60.0, 80.0])
    dd = equity_chart(eq, {}).data[-1]
    assert min(dd.y) == pytest.approx(compute_metrics(eq, [])["max_drawdown"])


def test_strategy_has_its_own_panel_above_the_comparison():
    eq = _eq([100.0, 110.0, 105.0])
    fig = equity_chart(eq, {"HS300": pd.Series([1.0, 2.0, 3.0], index=eq.index)})
    assert [(t.name, t.yaxis) for t in fig.data] == [
        ("策略", "y"), ("策略", "y2"), ("HS300", "y2"), ("回撤", "y3")]
    assert fig.layout.yaxis.type != "log" and fig.layout.yaxis2.type == "log"
    assert [t.name for t in fig.data if t.showlegend is not False] == ["策略", "HS300"]


def test_equity_chart_skips_empty_and_all_nan_benchmark():
    eq = _eq([100.0, 110.0, 120.0])
    bench = {
        "空": pd.Series(dtype=float),
        "全NaN": pd.Series([float("nan")] * 3, index=eq.index),
    }
    fig = equity_chart(eq, bench)
    assert [t.name for t in fig.data] == ["策略", "回撤"]


def test_benchmark_nan_head_dropped_not_silently_blank():
    eq = _eq([100.0, 101.0, 102.0, 103.0])
    bench = pd.Series([float("nan"), 100.0, 110.0, 121.0], index=eq.index)
    b = equity_chart(eq, {"HS300": bench}).data[2]
    assert not pd.isna(list(b.y)).any()
    assert list(b.y) == pytest.approx([1.0, 1.1, 1.21])
    assert pd.Timestamp(b.x[0]) == eq.index[1]


def test_equity_chart_hover_is_rounded():
    fig = equity_chart(_eq([100.0, 110.0, 105.0]), {"HS300": _eq([200.0, 210.0, 190.0])})
    assert fig.layout.yaxis.hoverformat == ".3f" and fig.layout.yaxis3.hoverformat == ".1%"
    assert [t.hovertemplate for t in fig.data if t.yaxis == "y2"] == ["%{y:.3f}"] * 2


@pytest.mark.parametrize("low, high, ticks", [
    (0.505, 1.06, ["0.6", "0.7", "0.8", "0.9", "1"]),
    (0.98, 1.03, ["0.98", "0.99", "1", "1.01", "1.02", "1.03"]),
    (0.9, 2.6, ["1", "1.5", "2", "2.5"]),
    (0.8, 9.6, ["1", "1.5", "2", "3", "5", "7"]),
    (0.7, 48.0, ["1", "2", "5", "10", "20"]),
    (0.02, 1.0, ["0.02", "0.05", "0.1", "0.2", "0.5", "1"]),
])
def test_the_log_axis_has_enough_ticks_written_as_plain_numbers(low, high, ticks):
    axis = equity_chart(_eq([1.0, 1.0, 1.0]), {"HS300": _eq([1.0, low, high])}).layout.yaxis2
    assert list(axis.ticktext) == ticks
    assert list(axis.tickvals) == [float(t) for t in ticks]


@pytest.mark.parametrize("low, high", [(1.0, 1.0), (0.999, 1.001), (0.55, 1.6), (0.34, 1.0), (1.0, 3.0), (0.1, 95.0)])
def test_the_log_axis_never_loses_its_starting_line(low, high):
    ticks = charts._log_ticks(low, high)
    assert 1 in ticks and len(ticks) <= 10 and all(low <= t <= high for t in ticks)


@pytest.mark.parametrize("fig", [
    equity_chart(_eq([100.0, 110.0]), {}), charts.compare_chart([("甲", _eq([100.0, 110.0]))]),
], ids=["净值图", "对比图"])
def test_net_value_dates_are_never_english_months(fig):
    for axis in fig.select_xaxes():
        assert axis.hoverformat == "%Y-%m-%d"
        assert [t.value for t in axis.tickformatstops] == ["%m-%d\n%Y", "%Y-%m", "%Y"]


def test_compare_chart_starts_both_at_one_and_keeps_their_own_days():
    a, b = _eq([200.0, 220.0, 198.0]), _eq([50.0, 40.0], start="2024-02-01")
    fig = charts.compare_chart([("甲 双均线交叉", a), ("乙 时序动量", b)])
    assert [(t.name, t.yaxis, t.line.color) for t in fig.data] == [
        ("甲 双均线交叉", "y", palette.PRIMARY), ("甲 双均线交叉", "y2", palette.PRIMARY),
        ("乙 时序动量", "y", palette.TEXT), ("乙 时序动量", "y2", palette.TEXT)]
    assert list(fig.data[0].y) == pytest.approx([1.0, 1.1, 0.99])
    assert list(fig.data[1].y) == pytest.approx([0.0, 0.0, -0.1])
    assert list(fig.data[2].y) == pytest.approx([1.0, 0.8]) and list(fig.data[2].x) == list(b.index)
    assert [t.showlegend for t in fig.data] == [None, False, None, False], "图例里每次只出现一回"
    assert (fig.layout.paper_bgcolor, fig.layout.plot_bgcolor) == (palette.BACKGROUND, palette.BACKGROUND)


_CUM_POINTS = [(date(2026, 3, 2), 1988.10), (date(2026, 4, 15), 72.05),
               (date(2026, 5, 20), 144.05)]
_BY_SOURCE = {
    "ma_cross": {"total_realized": 1988.10, "win_rate": 0.5},
    "discretionary": {"total_realized": -1916.05, "win_rate": None},
}


def _breadth_table(n: int = 70) -> pd.DataFrame:
    days = pd.bdate_range("2026-06-01", periods=n)
    return pd.DataFrame({"date": days.date, "above20": range(n), "n20": [100] * n,
                         "above60": [50] * n, "n60": [100] * n,
                         "above200": [0] * n, "n200": [0] * (n - 1) + [100],
                         "new_high": [3] * n, "new_low": [5] * n, "n_hl": [100] * n})


def test_breadth_chart_puts_three_lines_on_y_and_two_bars_on_y2():
    fig = breadth_chart(_breadth_table(), None)
    lines = [t for t in fig.data if t.type == "scatter"]
    bars = [t for t in fig.data if t.type == "bar"]
    assert [(t.name, t.line.dash) for t in lines] == [(name, dash) for _, name, dash in charts.BREADTH_LINES]
    assert all(t.yaxis in (None, "y") for t in lines) and all(t.yaxis == "y2" for t in bars)
    assert all(t.xaxis in (None, "x") for t in fig.data), "五条 trace 共用同一条横轴"
    assert fig.layout.colorway == palette.CHART_SERIES
    assert all(t.line.color not in (palette.UP, palette.DOWN) for t in lines)
    assert all(t.hovertemplate == "%{y:.1%}" for t in lines)
    hi, lo = bars
    assert hi.name == "新高" and hi.marker.color == palette.UP and min(hi.y) >= 0
    assert lo.name == "新低" and lo.marker.color == palette.DOWN and max(lo.y) <= 0
    assert all(v > 0 for v in lo.customdata) and "customdata" in lo.hovertemplate and "只" in lo.hovertemplate
    assert "只" in hi.hovertemplate and "新高" not in hi.hovertemplate and "新低" not in lo.hovertemplate


def test_breadth_chart_zero_denominator_breaks_the_line_instead_of_drawing_zero():
    import math
    y200 = breadth_chart(_breadth_table(), None).data[2].y
    assert all(math.isnan(v) for v in y200[:-1]) and y200[-1] == 0.0


def test_breadth_chart_axes_fixed_percent_scale_with_fifty_percent_line_and_abs_ticks():
    fig = breadth_chart(_breadth_table(), None)
    assert fig.layout.yaxis.range == (0, 1) and fig.layout.yaxis.tickformat == ".0%"
    assert fig.layout.yaxis.domain[0] > fig.layout.yaxis2.domain[1], "上半幅在下半幅之上、不重叠"
    shapes = [s for s in fig.layout.shapes if s.y0 == 0.5 and s.y1 == 0.5]
    assert len(shapes) == 1 and shapes[0].line.dash == "dot" and shapes[0].line.color == palette.NEUTRAL
    assert list(fig.layout.yaxis2.tickvals) == [-5, 0, 3]
    assert list(fig.layout.yaxis2.ticktext) == ["5", "0", "3"]
    assert fig.layout.xaxis.type == "category" and fig.layout.xaxis.nticks == 8
    assert fig.layout.xaxis.anchor == "y2", "横轴挂在最下面的下半幅底部"
    assert fig.layout.barmode == "relative"
    assert fig.layout.hovermode == "x unified" and fig.layout.hoversubplots == "axis"
    assert fig.layout.legend.orientation == "h" and fig.layout.legend.y > 1 and fig.layout.legend.yanchor == "bottom"
    assert fig.layout.dragmode is False, "不缩放：隐藏工具栏后拖动缩放仍会生效，且每次重跑就复位"


@pytest.mark.parametrize("highs, lows, ticks", [
    (82, 1167, ["1,167", "82"]),
    (1167, 82, ["82", "1,167"]),
    (15, 85, ["85", "0", "15"]),
    (14, 86, ["86", "14"]),
    (40, 40, ["40", "0", "40"]),
])
def test_breadth_chart_drops_the_zero_label_when_one_side_would_sit_on_top_of_it(highs, lows, ticks):
    table = _breadth_table().assign(new_high=highs, new_low=lows)
    axis = breadth_chart(table, None).layout.yaxis2
    assert list(axis.ticktext) == ticks
    assert list(axis.tickvals) == [v for v in (-lows, 0, highs) if len(ticks) == 3 or v]


def test_breadth_chart_x_is_one_category_per_row_without_calendar_gaps():
    table = _breadth_table(10)
    x = list(breadth_chart(table, None).data[0].x)
    assert x == [pd.Timestamp(d).strftime("%Y-%m-%d") for d in table["date"]]
    assert len(x) == 10 and x[0] == "2026-06-01" and x[-1] == "2026-06-12"


def test_breadth_chart_span_keeps_only_the_most_recent_rows():
    table = _breadth_table(70)
    x60 = list(breadth_chart(table, 60).data[0].x)
    assert len(x60) == 60 and x60[-1] == list(breadth_chart(table, None).data[0].x)[-1]
    assert len(breadth_chart(table, None).data[0].x) == 70
    assert len(breadth_chart(table, 120).data[0].x) == 70


def test_breadth_spans_offer_60_120_and_all():
    assert list(charts.BREADTH_SPANS) == ["60", "120", "all"]
    assert [v[1] for v in charts.BREADTH_SPANS.values()] == [60, 120, None]


def _figs() -> dict:
    return {"equity": equity_chart(_eq([100.0, 110.0, 105.0]),
                                   {"HS300": _eq([200.0, 210.0, 190.0])}),
            "journal_cum": journal_cum_pnl_chart(_CUM_POINTS),
            "source": source_compare_chart(_BY_SOURCE),
            "breadth": breadth_chart(_breadth_table(), 60)}


@pytest.mark.parametrize("kind", ["equity", "journal_cum", "source", "breadth"])
def test_charts_sit_flat_on_the_page(kind):
    layout = _figs()[kind].layout
    assert layout.paper_bgcolor == layout.plot_bgcolor == palette.BACKGROUND, "图外面再垫一层别的底色，就成了框里套框"


@pytest.mark.parametrize("kind", ["equity", "journal_cum", "source", "breadth"])
def test_chart_font_is_palette_text_in_mono(kind):
    layout = _figs()[kind].layout
    assert layout.font.color == palette.TEXT
    assert layout.font.family == palette.MONO


@pytest.mark.parametrize("kind", ["equity", "journal_cum", "source", "breadth"])
def test_chart_grid_lines_are_the_low_contrast_hairline(kind):
    fig = _figs()[kind]
    axes = list(fig.select_xaxes()) + list(fig.select_yaxes())
    assert len(axes) >= 2, "至少 x/y 各一条轴"
    for ax in axes:
        assert ax.gridcolor == palette.HAIRLINE, ax
        assert ax.zerolinecolor == palette.HAIRLINE, ax


@pytest.mark.parametrize("kind", ["equity", "journal_cum", "source", "breadth"])
def test_chart_colorway_avoids_the_direction_colors(kind):
    colorway = _figs()[kind].layout.colorway
    assert colorway == palette.CHART_SERIES
    assert palette.UP not in colorway and palette.DOWN not in colorway


def test_equity_drawdown_is_green_like_the_metric_card():
    dd = equity_chart(_eq([100.0, 90.0, 120.0]), {}).data[-1]
    assert dd.name == "回撤"
    assert dd.line.color == palette.DOWN


def test_charts_module_never_writes_a_bare_hex_color():
    src = Path(charts.__file__).read_text(encoding="utf-8")
    assert HEX.findall(src) == [], "charts.py 里有裸写色值，应从 palette 取"


def test_cum_pnl_curve_is_a_step_line_in_primary():
    fig = journal_cum_pnl_chart(_CUM_POINTS)
    assert len(fig.data) == 1
    trace = fig.data[0]
    assert trace.line.shape == "hv"
    assert trace.line.color == palette.PRIMARY
    assert fig.layout.showlegend is False


def test_cum_pnl_curve_carries_the_points_verbatim():
    trace = journal_cum_pnl_chart(_CUM_POINTS).data[0]
    assert [pd.Timestamp(x) for x in trace.x] == \
        [pd.Timestamp(d) for d, _ in _CUM_POINTS]
    assert list(trace.y) == pytest.approx([v for _, v in _CUM_POINTS])


def test_cum_pnl_curve_draws_the_zero_baseline_in_hairline():
    fig = journal_cum_pnl_chart(_CUM_POINTS)
    zero = [s for s in fig.layout.shapes if s.y0 == 0 and s.y1 == 0]
    assert zero and zero[0].line.color == palette.HAIRLINE


def test_cum_pnl_chart_survives_an_empty_journal():
    fig = journal_cum_pnl_chart([])
    assert len(fig.data) == 0


def test_label_width_estimate_matches_what_the_browser_measured():
    # 120 和 98 是在 Chrome 里量出来的像素宽度（等宽字体 12px）。
    assert charts._text_px("66.6% · 12,000 元") == pytest.approx(120, abs=1)
    assert charts._text_px("000333 美的集团") == pytest.approx(98, abs=1)
    assert charts._text_px("") == 0


def test_source_compare_leaves_room_for_its_longest_label():
    fig = source_compare_chart(_BY_SOURCE, {"ma_cross": "双均线交叉信号", "discretionary": "自主决策"})
    longest = max(charts._text_px(t) for t in _source_notes(fig).values())
    assert fig.layout.margin.r >= longest + 8, (fig.layout.margin.r, longest)
    assert fig.layout.margin.l >= charts._text_px("双均线交叉信号") + 16


def _span(fig) -> tuple[pd.Timestamp, pd.Timestamp]:
    lo, hi = fig.layout.xaxis.range
    return pd.Timestamp(lo), pd.Timestamp(hi)


def test_cum_pnl_axis_spreads_out_when_there_is_only_one_point():
    fig = journal_cum_pnl_chart([(date(2026, 9, 8), 1500.0)])
    assert _span(fig) == (pd.Timestamp("2026-09-01"), pd.Timestamp("2026-09-15"))


# 要有奇数天：两边各让出半天时，用 date 加减会丢掉那半天，只凑出 13 天。
@pytest.mark.parametrize("gap", [1, 3, 4, 7, 12])
def test_cum_pnl_axis_pads_a_short_run_up_to_exactly_two_weeks(gap):
    first, last = date(2026, 9, 8), date(2026, 9, 8) + timedelta(days=gap)
    lo, hi = _span(journal_cum_pnl_chart([(first, 100.0), (last, 250.0)]))
    assert hi - lo == pd.Timedelta(days=14), (lo, hi)
    assert pd.Timestamp(first) - lo == hi - pd.Timestamp(last), "两边让出的一样多"


def test_cum_pnl_axis_never_leaves_an_end_point_on_the_frame():
    # 隔 13 天：只凑满两周的话每边只让出半天，端点会压在图框上。
    first, last = date(2026, 9, 8), date(2026, 9, 21)
    lo, hi = _span(journal_cum_pnl_chart([(first, 100.0), (last, 250.0)]))
    assert pd.Timestamp(first) - lo >= pd.Timedelta(days=1)
    assert hi - pd.Timestamp(last) >= pd.Timedelta(days=1)


def test_cum_pnl_ticks_are_short_dates_in_digits():
    fig = journal_cum_pnl_chart(_CUM_POINTS)
    assert fig.layout.xaxis.tickformat is None, "不要再钉一个固定的长格式"
    stops = list(fig.layout.xaxis.tickformatstops)
    assert [tuple(s.dtickrange) for s in stops] == [(None, "M1"), ("M1", "M12"), ("M12", None)]
    day = pd.Timestamp("2026-09-08")
    shown = [day.strftime(s.value.split("\n")[0]) for s in stops]
    assert shown == ["09-08", "2026-09", "2026"], shown
    assert max(charts._text_px(t) for t in shown) < 52, "最宽的一档（2026-09）是 50.4px"
    assert stops[0].value.split("\n")[1] == "%Y", "不到一个月一格时年份要另起一行写出来"
    assert fig.layout.xaxis.nticks == 6


def test_cum_pnl_axis_is_left_to_plotly_once_the_points_span_two_weeks():
    assert journal_cum_pnl_chart(_CUM_POINTS).layout.xaxis.range is None
    assert journal_cum_pnl_chart([]).layout.xaxis.range is None
    edge = journal_cum_pnl_chart([(date(2026, 9, 1), 1.0), (date(2026, 9, 15), 2.0)])
    assert edge.layout.xaxis.range is None


def test_source_compare_bars_are_single_amber_with_axis_labels():
    fig = source_compare_chart(_BY_SOURCE, {"ma_cross": "双均线信号",
                                            "discretionary": "自主决策"})
    assert len(fig.data) == 1
    bar = fig.data[0]
    assert bar.orientation == "h"
    assert bar.marker.color == palette.PRIMARY
    assert set(bar.y) == {"双均线信号", "自主决策"}
    assert fig.layout.showlegend is False


def _source_notes(fig) -> dict[str, str]:
    notes = dict(zip(fig.data[0].y, fig.data[0].text))
    notes |= {a.y: a.text for a in fig.layout.annotations}
    return notes


def test_source_compare_annotates_pnl_and_win_rate_without_nan():
    fig = source_compare_chart(_BY_SOURCE)
    by_label = _source_notes(fig)
    assert "1,988" in by_label["ma_cross"] and "50%" in by_label["ma_cross"]
    assert "-1,916" in by_label["discretionary"]
    assert "—" in by_label["discretionary"]
    blob = "".join(by_label.values())
    assert "None" not in blob and "nan" not in blob.lower()


def test_source_compare_keeps_a_losing_rows_note_off_the_category_labels():
    fig = source_compare_chart(_BY_SOURCE)
    bar = fig.data[0]
    on_bar = dict(zip(bar.y, bar.text))
    assert on_bar["discretionary"] == "", "亏损那一行的条上还写着字，会压住左边的类目标签"
    assert on_bar["ma_cross"], "盈利那一行的标注还是在条的右端"
    notes = [a for a in fig.layout.annotations if a.y == "discretionary"]
    assert len(notes) == 1, fig.layout.annotations
    note = notes[0]
    assert "-1,916" in note.text
    assert note.x == 0 and note.xanchor == "left" and note.xshift > 0, "注记要锚在零线上、向右排"
    assert note.showarrow is False
    assert not [a for a in fig.layout.annotations if a.y == "ma_cross"], "盈利的行不该再多一条注记"
    assert dict(zip(bar.y, bar.customdata)) == _source_notes(fig), "悬停与图上写的是同一句话"
    assert "customdata" in bar.hovertemplate


def test_source_compare_keeps_the_note_of_a_row_that_broke_even():
    fig = source_compare_chart({"ma_cross": {"total_realized": 0.0, "win_rate": 0.0}})
    assert fig.data[0].text[0] and "0 元" in fig.data[0].text[0], fig.data[0].text
    assert not fig.layout.annotations


def test_source_compare_never_writes_minus_zero():
    fig = source_compare_chart({"ma_cross": {"total_realized": -0.4, "win_rate": 0.0}})
    assert _source_notes(fig)["ma_cross"] == "0 元 · 胜率 0%"


def test_source_compare_values_are_the_total_realized():
    fig = source_compare_chart(_BY_SOURCE)
    by_label = dict(zip(fig.data[0].y, fig.data[0].x))
    assert by_label["ma_cross"] == pytest.approx(1988.10)
    assert by_label["discretionary"] == pytest.approx(-1916.05)


def test_source_compare_survives_an_empty_grouping():
    assert len(source_compare_chart({}).data) == 0


@pytest.mark.parametrize("kind", ["journal_cum", "source"])
def test_dashboard_charts_never_color_by_category(kind):
    for trace in _figs()[kind].data:
        color = (trace.marker.color if trace.type == "bar" else trace.line.color)
        assert color == palette.PRIMARY, (kind, trace)


def _oklab(hex_color: str) -> tuple[float, float, float]:
    def lin(c: int) -> float:
        v = c / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(int(hex_color[i:i + 2], 16)) for i in (1, 3, 5))
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
            1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
            0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_)


def _contrast(a: str, b: str) -> float:
    def lum(hex_color: str) -> float:
        def lin(c: int) -> float:
            v = c / 255
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        r, g, bl = (lin(int(hex_color[i:i + 2], 16)) for i in (1, 3, 5))
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_the_amber_ramp_starts_at_primary_and_has_five_steps():
    assert palette.PRIMARY_RAMP[0] == palette.PRIMARY
    assert len(palette.PRIMARY_RAMP) == 5 and len(set(palette.PRIMARY_RAMP)) == 5
    assert all(HEX.fullmatch(c) for c in palette.PRIMARY_RAMP)


def test_neighbouring_steps_of_the_amber_ramp_can_be_told_apart():
    lightness = [_oklab(c)[0] for c in palette.PRIMARY_RAMP]
    gaps = [a - b for a, b in zip(lightness, lightness[1:])]
    assert all(gap >= 0.06 for gap in gaps), gaps


def test_the_amber_ramp_is_one_hue_and_its_darkest_step_still_shows():
    hues = [math.degrees(math.atan2(b, a)) for _, a, b in map(_oklab, palette.PRIMARY_RAMP)]
    assert max(hues) - min(hues) < 5, hues
    assert _contrast(palette.PRIMARY_RAMP[-1], palette.BACKGROUND) >= 2.0
    assert _contrast(palette.NEUTRAL, palette.BACKGROUND) >= 3.0
    for banned in (palette.UP, palette.DOWN):
        assert banned not in palette.PRIMARY_RAMP, "红绿专门表示涨跌，不许拿来分块"
