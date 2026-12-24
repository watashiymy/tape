from __future__ import annotations

import unicodedata

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from quant.backtest.portfolio import Trade
from quant.report import palette

_DARK_LAYOUT = dict(
    paper_bgcolor=palette.SURFACE,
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


def equity_chart(equity: pd.Series, benchmarks: dict[str, pd.Series]) -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3],
                        subplot_titles=("净值（归一化）", "回撤"))
    fig.add_trace(go.Scatter(x=equity.index, y=equity / equity.iloc[0],
                             name="策略", line=dict(width=2)), row=1, col=1)
    for name, series in benchmarks.items():
        s = series.dropna()
        if s.empty:
            continue
        fig.add_trace(go.Scatter(x=s.index, y=s / s.iloc[0], name=name,
                                 line=dict(dash="dot")), row=1, col=1)
    dd = equity / equity.cummax() - 1
    fig.add_trace(go.Scatter(x=dd.index, y=dd, name="回撤", fill="tozeroy",
                             line=dict(color=palette.DOWN)), row=2, col=1)
    fig.update_layout(height=600, hovermode="x unified")
    return _apply_dark(fig)


KLINE_FREQS: dict[str, tuple[str, str | None]] = {
    "D": ("日K", None),
    "W": ("周K", "W-FRI"),
    "M": ("月K", "ME"),
    "Y": ("年K", "YE"),
}

KLINE_CONFIG: dict = {"scrollZoom": True, "doubleClick": "reset", "displaylogo": False,
                      "responsive": True}

KLINE_SPANS: dict[str, tuple[str, int | None]] = {
    "120": ("120 根", 120),
    "250": ("250 根", 250),
    "500": ("500 根", 500),
    "all": ("全部", None),
}

BREADTH_LINES: tuple[tuple[int, str, str], ...] = (
    (20, "站上 20 日线", "solid"), (60, "站上 60 日线", "dash"), (200, "站上 200 日线", "dot"))

BREADTH_SPANS: dict[str, tuple[str, int | None]] = {
    "60": ("60 个交易日", 60),
    "120": ("120 个交易日", 120),
    "all": ("全部", None),
}

_CANDLE_LINE_WIDTH = 1

_MARKER_PAD = 0.012

_OHLCV = ("open", "high", "low", "close", "volume", "amount")
_RESAMPLE_HOW = {"open": "first", "high": "max", "low": "min", "close": "last",
                 "volume": "sum", "amount": "sum"}


def resample_bars(df: pd.DataFrame, freq: str) -> pd.DataFrame:
    if freq not in KLINE_FREQS:
        raise ValueError(f"未知的 K 线周期 {freq!r}，只能是 {list(KLINE_FREQS)}")
    rule = KLINE_FREQS[freq][1]
    if rule is None:
        return df
    cols = [c for c in _OHLCV if c in df.columns]
    bars = df[cols].resample(rule).agg({c: _RESAMPLE_HOW[c] for c in cols})
    last_day = df.index.to_series().resample(rule).last()
    keep = bars["close"].notna()
    bars = bars[keep]
    # 日期换成该周期最后一个交易日：resample 给的是周五或月末，不一定是交易日。
    bars.index = pd.DatetimeIndex(last_day[keep].to_numpy(), name=df.index.name)
    return bars


def _bar_for(index: pd.DatetimeIndex, day) -> pd.Timestamp:
    pos = min(int(index.searchsorted(pd.Timestamp(day))), len(index) - 1)
    return index[pos]


def _cat(day) -> str:
    """用类目轴而不是日期轴：日期轴会给周末和节假日留空，K 线会被挤瘦约三成。"""
    return pd.Timestamp(day).strftime("%Y-%m-%d")


def _window(bars: pd.DataFrame, span: str) -> pd.DataFrame:
    """切数据，不是只设 x 轴范围：plotly 的 y 轴不会跟着重算，K 线会挤在一小段里。"""
    if span not in KLINE_SPANS:
        raise ValueError(f"未知的显示范围 {span!r}，只能是 {list(KLINE_SPANS)}")
    n = KLINE_SPANS[span][1]
    return bars if n is None or len(bars) <= n else bars.iloc[-n:]


def _cn_amount(x: float) -> str:
    if pd.isna(x):
        return "—"
    if abs(x) >= 1e8:
        return f"{x / 1e8:,.2f} 亿"
    if abs(x) >= 1e4:
        return f"{x / 1e4:,.0f} 万"
    return f"{x:,.0f} 元"


def _cn_volume(shares: float) -> str:
    if pd.isna(shares):
        return "—"
    hands = shares / 100
    return f"{hands / 1e4:,.2f} 万手" if hands >= 1e4 else f"{hands:,.0f} 手"


def _bar_hover_text(bars: pd.DataFrame) -> list[str]:
    pct = bars["close"].pct_change()
    lines = []
    for (_, row), p in zip(bars.iterrows(), pct):
        parts = [f"开 {row['open']:.2f}　高 {row['high']:.2f}",
                 f"低 {row['low']:.2f}　收 {row['close']:.2f}",
                 f"涨跌 {'—' if pd.isna(p) else f'{p:+.2%}'}"]
        if "volume" in bars.columns:
            parts.append(f"成交量 {_cn_volume(row['volume'])}")
        if "amount" in bars.columns:
            parts.append(f"成交额 {_cn_amount(row['amount'])}")
        lines.append("<br>".join(parts))
    return lines


def _marker_trace(bars: pd.DataFrame, placed: list[tuple[pd.Timestamp, Trade]], *,
                  action: str) -> go.Scatter:
    buying = action == "buy"
    xs, ys, custom = [], [], []
    for x, t in placed:
        bar = bars.loc[x]
        ys.append(bar["low"] * (1 - _MARKER_PAD) if buying else bar["high"] * (1 + _MARKER_PAD))
        xs.append(_cat(x))
        custom.append([_cat(t.date), t.price, t.shares])
    verb = "买入" if buying else "卖出"
    return go.Scatter(
        x=xs, y=ys, mode="markers", name=verb, customdata=custom,
        marker=dict(symbol="triangle-up" if buying else "triangle-down", size=11,
                    color=palette.UP if buying else palette.DOWN),
        hovertemplate=(f"{verb} %{{customdata[2]:,.0f}} 股 @ %{{customdata[1]:.2f}}"
                       "<br>成交日 %{customdata[0]}<extra></extra>"))


def kline_chart(df: pd.DataFrame, trades: list[Trade], title: str, *,
                freq: str = "D", span: str = "all") -> go.Figure:
    """用原始价，不用复权价：图上看到的就是真实价位。"""
    full = resample_bars(df, freq)
    # 在全部 bar 上算好再切窗口：窗口里第一根的涨跌是对它前一根的。
    hover = pd.Series(_bar_hover_text(full), index=full.index) if len(full) else pd.Series(dtype=str)
    bars = _window(full, span)
    fig = go.Figure(go.Candlestick(
        x=[_cat(d) for d in bars.index], open=bars["open"], high=bars["high"],
        low=bars["low"], close=bars["close"], name=title,
        increasing=dict(line=dict(color=palette.UP, width=_CANDLE_LINE_WIDTH)),
        decreasing=dict(line=dict(color=palette.DOWN, width=_CANDLE_LINE_WIDTH)),
        text=list(hover.loc[bars.index]) if len(bars) else [],
        hovertemplate="%{text}<extra></extra>"))
    if len(bars):
        first = bars.index[0]
        # 要在全部 bar 上找，再留下窗口里的：直接在窗口里找，更早的成交会全堆到第一根上。
        placed = [(x, t) for t in trades
                  if (x := _bar_for(full.index, t.date)) >= first]
        buys = [(x, t) for x, t in placed if t.action == "buy"]
        sells = [(x, t) for x, t in placed if t.action == "sell"]
        if buys:
            fig.add_trace(_marker_trace(bars, buys, action="buy"))
        if sells:
            fig.add_trace(_marker_trace(bars, sells, action="sell"))
    fig.update_layout(
        title=dict(text=title, x=0, xanchor="left"), height=550,
        xaxis=dict(type="category", categoryorder="category ascending",
                   rangeslider_visible=False,
                   nticks=8),
        hovermode="x unified",
        dragmode="pan",
        hoverlabel=dict(align="left"),
        legend=dict(orientation="h", x=1, xanchor="right", y=1.0, yanchor="bottom"),
        # 这三项不变时，页面重跑会保留使用者缩放到的位置。
        uirevision=f"{title}:{freq}:{span}",
    )
    return _apply_dark(fig)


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


def source_compare_chart(by_source: dict, labels: dict | None = None) -> go.Figure:
    names = labels or {}
    rows = sorted(by_source.items(),
                  key=lambda kv: -(kv[1].get("total_realized") or 0.0))
    categories = [names.get(source, source) or "—" for source, _ in rows]
    values = [summary.get("total_realized") or 0.0 for _, summary in rows]
    notes = [_source_note(summary) for _, summary in rows]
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


def _source_note(summary: dict) -> str:
    total = summary.get("total_realized") or 0.0
    money = f"{total:,.0f}" if round(total) == 0 else f"{total:+,.0f}"
    win = summary.get("win_rate")
    return f"{money} 元 · 胜率 {'—' if win is None else f'{win:.0%}'}"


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
    fig.update_layout(
        xaxis=dict(type="category", categoryorder="category ascending", nticks=8, anchor="y2"),
        yaxis=dict(domain=[0.36, 1.0], range=[0, 1], tickformat=".0%", tickvals=[0, 0.25, 0.5, 0.75, 1]),
        yaxis2=dict(domain=[0.0, 0.30], anchor="x", tickvals=[-lo_top, 0, hi_top],
                    ticktext=[f"{lo_top:,d}", "0", f"{hi_top:,d}"]),
        barmode="relative", hovermode="x unified", hoversubplots="axis", dragmode=False, height=420,
        margin=dict(t=40, b=30, l=50, r=20), legend=dict(orientation="h", y=1.02, yanchor="bottom"))
    return _apply_dark(fig)
