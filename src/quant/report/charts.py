from __future__ import annotations

import math
import unicodedata
from collections.abc import Sequence

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from quant.report import palette

_DARK_LAYOUT = dict(
    paper_bgcolor=palette.BACKGROUND,
    plot_bgcolor=palette.BACKGROUND,
    font=dict(color=palette.TEXT, family=palette.MONO),
    colorway=list(palette.CHART_SERIES),
)
_DARK_AXIS = dict(gridcolor=palette.HAIRLINE, zerolinecolor=palette.HAIRLINE,
                  linecolor=palette.HAIRLINE)


def _apply_dark(fig: go.Figure) -> go.Figure:
    fig.update_layout(**_DARK_LAYOUT)
    # 要用 update_xaxes 刷到每一根轴：净值图有两行子图，只设 layout.xaxis 会漏掉第二行。
    fig.update_xaxes(**_DARK_AXIS)
    fig.update_yaxes(**_DARK_AXIS)
    return fig


EQUITY_HEIGHT = 780


def _log_ticks(low: float, high: float) -> list[float]:
    """对数轴的刻度。让 plotly 自己标的话，涨跌不大时整根轴只有一个 1。"""
    if high < 3 * low:
        step = next((s for s in (0.01, 0.02, 0.05, 0.1, 0.2) if (high - low) / s <= 6), 0.5)
        return [round(n * step, 2) for n in range(math.ceil(low / step), math.floor(high / step) + 1)]
    parts = (1, 1.5, 2, 3, 5, 7) if high < 12 * low else (1, 2, 5)
    return [t for t in (round(p * 10.0 ** e, 3) for e in range(-3, 5) for p in parts) if low <= t <= high]


# 净值图上两条基准线的图例名，次序就是画的次序。面板按这两个名字从较早的回测存下的图里认线，改了名就认不出来。
BENCHMARK_LINES = {"index": "沪深300(价格指数,不含分红)", "hold": "等权买入持有"}


def equity_chart(equity: pd.Series, benchmarks: dict[str, pd.Series]) -> go.Figure:
    lines = [("策略", equity / equity.iloc[0], dict(width=2, color=palette.PRIMARY))]
    for color, (name, series) in zip((palette.NEUTRAL, palette.TEXT), benchmarks.items()):
        s = series.dropna()
        if not s.empty:
            lines.append((name, s / s.iloc[0], dict(width=1.5, dash="dot", color=color)))
    compare = len(lines) > 1
    titles = ["策略净值（期初 = 1）", "回撤（距前高）"]
    if compare:
        titles.insert(1, "和基准比（期初 = 1，对数刻度）")
    fig = make_subplots(rows=len(titles), cols=1, shared_xaxes=True, vertical_spacing=0.07,
                        row_heights=[0.4, 0.38, 0.22] if compare else [0.7, 0.3],
                        subplot_titles=titles)
    name, own, style = lines[0]
    fig.add_trace(go.Scatter(x=own.index, y=own, name=name, line=style, legendgroup=name),
                  row=1, col=1)
    if compare:
        for i, (name, y, style) in enumerate(lines):
            fig.add_trace(go.Scatter(x=y.index, y=y, name=name, line=style, legendgroup=name,
                                     showlegend=i > 0, hovertemplate="%{y:.3f}"), row=2, col=1)
        ticks = _log_ticks(min(y.min() for _, y, _ in lines), max(y.max() for _, y, _ in lines))
        fig.update_yaxes(type="log", tickvals=ticks, ticktext=[f"{t:g}" for t in ticks], row=2, col=1)
    dd = equity / equity.cummax() - 1
    fig.add_trace(go.Scatter(x=dd.index, y=dd, name="回撤", fill="tozeroy", showlegend=False,
                             line=dict(color=palette.DOWN)), row=len(titles), col=1)
    fig.update_yaxes(tickformat=".0%", hoverformat=".1%", row=len(titles), col=1)
    fig.update_yaxes(hoverformat=".3f", row=1, col=1)
    fig.update_xaxes(tickformatstops=_DATE_TICKS, hoverformat="%Y-%m-%d")
    fig.update_layout(height=EQUITY_HEIGHT, hovermode="x unified",
                      margin=dict(l=60, r=24, t=70, b=40),
                      legend=dict(orientation="h", y=1.05, yanchor="bottom", x=0))
    return _apply_dark(fig)


COMPARE_HEIGHT = 540
COMPARE_COLORS = (palette.PRIMARY, palette.TEXT)


def compare_chart(curves: Sequence[tuple[str, pd.Series]]) -> go.Figure:
    """curves 是（图例名, 净值），颜色按 COMPARE_COLORS 的次序；各自从自己的第一行起算成 1。"""
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.09, row_heights=[0.68, 0.32],
                        subplot_titles=["净值（起点 = 1）", "回撤（距前高）"])
    for color, (name, equity) in zip(COMPARE_COLORS, curves):
        style = dict(width=1.8, color=color)
        fig.add_trace(go.Scatter(x=equity.index, y=equity / equity.iloc[0], name=name, line=style,
                                 legendgroup=name, hovertemplate="%{y:.3f}"), row=1, col=1)
        fig.add_trace(go.Scatter(x=equity.index, y=equity / equity.cummax() - 1, name=name, line=style,
                                 legendgroup=name, showlegend=False, hovertemplate="%{y:.1%}"), row=2, col=1)
    fig.update_yaxes(tickformat=".0%", row=2, col=1)
    fig.update_xaxes(tickformatstops=_DATE_TICKS, hoverformat="%Y-%m-%d")
    fig.update_layout(height=COMPARE_HEIGHT, hovermode="x unified", margin=dict(l=60, r=24, t=70, b=40),
                      legend=dict(orientation="h", y=1.07, yanchor="bottom", x=0))
    return _apply_dark(fig)


BREADTH_LINES: tuple[tuple[int, str, str], ...] = (
    (20, "站上 20 日线", "solid"), (60, "站上 60 日线", "dash"), (200, "站上 200 日线", "dot"))

BREADTH_SPANS: dict[str, tuple[str, int | None]] = {
    "60": ("60 个交易日", 60),
    "120": ("120 个交易日", 120),
    "all": ("全部", None),
}


def journal_cum_pnl_chart(points: list[tuple]) -> go.Figure:
    fig = go.Figure()
    if points:
        fig.add_trace(go.Scatter(
            x=[day for day, _ in points], y=[value for _, value in points],
            mode="lines+markers", name="累计已实现",
            line=dict(color=palette.PRIMARY, width=2, shape="hv"),
            marker=dict(color=palette.PRIMARY, size=6),
            hovertemplate="%{x|%Y-%m-%d}<br>累计 %{y:,.2f} 元<extra></extra>"))
    fig.add_hline(y=0, line_color=palette.HAIRLINE, line_width=1)
    fig.update_layout(title="累计已实现盈亏（元，含分红）", showlegend=False,
                      height=340)
    fig.update_xaxes(tickformatstops=_DATE_TICKS, nticks=6)
    if points and (span := _padded_span(points[0][0], points[-1][0])) is not None:
        fig.update_xaxes(range=list(span))
    return _apply_dark(fig)


# 格式串里 \n 后面的年份，plotly 只在第一个刻度和跨年处画。
_DATE_TICKS = [
    dict(dtickrange=[None, "M1"], value="%m-%d\n%Y"),
    dict(dtickrange=["M1", "M12"], value="%Y-%m"),
    dict(dtickrange=["M12", None], value="%Y"),
]

_CUM_MIN_SPAN_DAYS = 14


def _padded_span(first, last):
    """点太少时把横轴撑到两周：只有一个点时自动范围是零宽的，plotly 会把刻度标成毫秒。"""
    spread = (last - first).days
    if spread >= _CUM_MIN_SPAN_DAYS:
        return None
    pad = pd.Timedelta(days=max(1.0, (_CUM_MIN_SPAN_DAYS - spread) / 2))
    # 要先转成 Timestamp：date 加减半天会把那半天丢掉。
    return pd.Timestamp(first) - pad, pd.Timestamp(last) + pad


# plotly 的默认字号；图里另设字号的话这里要一起改。
_LABEL_FONT_PX = 12
_LABEL_GAP_PX = 16
_LABEL_PAD_PX = 14
# 类目标签与纵轴之间 plotly 自己留的空，量出来的。
_TICK_GAP_PX = 10


def _text_px(text: str) -> float:
    """等宽字体下的估算：全角一个字宽，半角 0.6 个，和浏览器里量的差不到 1px。"""
    wide = sum(unicodedata.east_asian_width(ch) in ("W", "F") for ch in text)
    return _LABEL_FONT_PX * (wide + 0.6 * (len(text) - wide))


def _bar_margins(categories: list[str], notes: list[str]) -> dict:
    """plotly 不给条外标注留位置，要按最长的一条自己留，否则会被裁掉。"""
    left = max((_text_px(c) for c in categories), default=0.0)
    right = max((_text_px(n) for n in notes), default=0.0)
    return dict(l=round(left) + _TICK_GAP_PX + _LABEL_PAD_PX, r=round(right) + _LABEL_GAP_PX)


def source_compare_chart(by_source: dict, labels: dict | None = None,
                         win_notes: dict | None = None) -> go.Figure:
    names = labels or {}
    rows = sorted(by_source.items(),
                  key=lambda kv: -(kv[1].get("total_realized") or 0.0))
    categories = [names.get(source, source) or "—" for source, _ in rows]
    values = [summary.get("total_realized") or 0.0 for _, summary in rows]
    notes = [_source_note(summary, (win_notes or {}).get(source)) for source, summary in rows]
    fig = go.Figure()
    if rows:
        fig.add_trace(go.Bar(
            x=values, y=categories,
            orientation="h", marker_color=palette.PRIMARY,
            # 亏损的条朝左，条外标注会压在类目标签上，所以这几行不写 text，改在零线右侧加注记。
            text=[note if value >= 0 else "" for value, note in zip(values, notes)],
            customdata=notes, textposition="outside", cliponaxis=False,
            hovertemplate="%{y}<br>%{customdata}<extra></extra>"))
    for value, category, note in zip(values, categories, notes):
        if value < 0:
            fig.add_annotation(x=0, y=category, text=note, showarrow=False,
                               xanchor="left", xshift=6)
    fig.add_vline(x=0, line_color=palette.HAIRLINE, line_width=1)
    fig.update_layout(title="按来源对比：总已实现（元，含分红）", showlegend=False,
                      height=max(300, 140 + 44 * len(rows)),
                      margin=_bar_margins(categories, notes))
    return _apply_dark(fig)


def _source_note(summary: dict, win_note: str | None = None) -> str:
    total = summary.get("total_realized") or 0.0
    money = f"{total:+,.0f}" if round(total) else "0"
    win = summary.get("win_rate")
    return f"{money} 元 · {win_note or '胜率 ' + ('—' if win is None else f'{win:.0%}')}"


def breadth_chart(table: pd.DataFrame, span: int | None) -> go.Figure:
    """不用 make_subplots：分行子图各有自己的横轴，统一悬停会上下各弹一个框，看不到同一天的全部数据。"""
    rows = table if span is None else table.tail(span)
    x = [pd.Timestamp(d).strftime("%Y-%m-%d") for d in rows["date"]]
    fig = go.Figure()
    for n, name, dash in BREADTH_LINES:
        denom = rows[f"n{n}"].astype(float)
        ratio = (rows[f"above{n}"] / denom.where(denom > 0)).tolist()
        fig.add_trace(go.Scatter(x=x, y=ratio, name=name, mode="lines", line=dict(width=2, dash=dash),
                                 hovertemplate="%{y:.1%}"))
    fig.add_hline(y=0.5, line=dict(dash="dot", color=palette.NEUTRAL))
    highs = [int(v) for v in rows["new_high"]]
    lows = [int(v) for v in rows["new_low"]]
    fig.add_trace(go.Bar(x=x, y=highs, name="新高", marker_color=palette.UP, hovertemplate="%{y:,d} 只", yaxis="y2"))
    fig.add_trace(go.Bar(x=x, y=[-v for v in lows], name="新低", marker_color=palette.DOWN, customdata=lows,
                         hovertemplate="%{customdata:,d} 只", yaxis="y2"))
    hi_top = max(highs, default=0) or 1
    lo_top = max(lows, default=0) or 1
    ticks = {-lo_top: f"{lo_top:,d}", 0: "0", hi_top: f"{hi_top:,d}"}
    # 下半幅只有一百像素高。一头比另一头小得多时，它的数离 0 只有几个像素，两个数会叠在一起，这时不标 0。
    if min(hi_top, lo_top) / (hi_top + lo_top) < 0.15:
        del ticks[0]
    fig.update_layout(
        xaxis=dict(type="category", categoryorder="category ascending", nticks=8, anchor="y2"),
        yaxis=dict(domain=[0.36, 1.0], range=[0, 1], tickformat=".0%", tickvals=[0, 0.25, 0.5, 0.75, 1]),
        yaxis2=dict(domain=[0.0, 0.30], anchor="x", tickvals=list(ticks), ticktext=list(ticks.values())),
        barmode="relative", hovermode="x unified", hoversubplots="axis", dragmode=False, height=420,
        margin=dict(t=40, b=30, l=50, r=20), legend=dict(orientation="h", y=1.02, yanchor="bottom"))
    return _apply_dark(fig)
