from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from quant.backtest.portfolio import Trade
from quant.indicators import ma, rolling_high, rolling_low
from quant.report import palette
from quant.strategy.base import Strategy
from quant.strategy.donchian import Donchian
from quant.strategy.ma_cross import MaCross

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


EQUITY_HEIGHT = 780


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
                                     showlegend=i > 0), row=2, col=1)
        fig.update_yaxes(type="log", dtick="D2", row=2, col=1)
    dd = equity / equity.cummax() - 1
    fig.add_trace(go.Scatter(x=dd.index, y=dd, name="回撤", fill="tozeroy", showlegend=False,
                             line=dict(color=palette.DOWN)), row=len(titles), col=1)
    fig.update_yaxes(tickformat=".0%", row=len(titles), col=1)
    fig.update_yaxes(hoverformat=".3f", row=1, col=1)
    fig.update_layout(height=EQUITY_HEIGHT, hovermode="x unified",
                      margin=dict(l=60, r=24, t=70, b=40),
                      legend=dict(orientation="h", y=1.05, yanchor="bottom", x=0))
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
# 比 _MARKER_PAD 大：同一根 K 线上又有信号又有回测成交时，两个标记不叠在一起。
_SIGNAL_PAD = 0.03
# 占窗口内价格高低差的比例，不是占股价的比例：价格波动小的票，按股价算会离 K 线很远。
_OWN_GAP = 0.045
# 价位线离窗口内的价格超过高低差的一半就不画：y 轴会跟着撑开，K 线被压成一条。
_LEVEL_REACH = 0.5

_SHARES_PER_WAN_HANDS = 1_000_000
KLINE_VOLUME_HEIGHT = 640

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


def _window(bars: pd.DataFrame, span: str, around=None) -> pd.DataFrame:
    """切数据，不是只设 x 轴范围：plotly 的 y 轴不会跟着重算，K 线会挤在一小段里。"""
    if span not in KLINE_SPANS:
        raise ValueError(f"未知的显示范围 {span!r}，只能是 {list(KLINE_SPANS)}")
    n = KLINE_SPANS[span][1]
    if n is None or len(bars) <= n:
        return bars
    end = len(bars)
    if around is not None:
        end = min(end, max(n, int(bars.index.searchsorted(pd.Timestamp(around))) + n // 2))
    return bars.iloc[end - n:end]


def in_latest_window(df: pd.DataFrame, day, *, freq: str = "D", span: str = "all") -> bool:
    bars = resample_bars(df, freq)
    return not len(bars) or _bar_for(bars.index, day) >= _window(bars, span).index[0]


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
    verb = "回测买入" if buying else "回测卖出"
    return go.Scatter(
        x=xs, y=ys, mode="markers", name=verb, customdata=custom,
        marker=dict(symbol="triangle-up" if buying else "triangle-down", size=11,
                    color=palette.UP if buying else palette.DOWN),
        hovertemplate=(f"{verb} %{{customdata[2]:,.0f}} 股 @ %{{customdata[1]:.2f}}"
                       "<br>成交日 %{customdata[0]}<extra></extra>"))


@dataclass(frozen=True)
class PriceLine:
    name: str
    values: pd.Series
    color: str
    dash: str = "solid"
    shape: str = "linear"


@dataclass(frozen=True)
class SignalMark:
    day: pd.Timestamp
    action: str  # buy / sell
    note: str


@dataclass(frozen=True)
class PriceLevel:
    name: str
    price: float
    color: str
    dash: str = "dashdot"


def strategy_lines(df: pd.DataFrame, strategies: Iterable[Strategy]) -> list[PriceLine]:
    """策略按复权价判断，图上画的是原始价：先用复权价算，再除以当天的复权因子折回来。
    直接拿原始价算的话，除权日前后画出来的突破和跌破与策略报的对不上。
    """
    close, factor = df["adj_close"], df["adj_factor"]
    lines: list[PriceLine] = []
    for strat in strategies:
        if isinstance(strat, MaCross):
            lines += [
                PriceLine(f"{strat.fast} 日均线", ma(close, strat.fast) / factor, palette.PRIMARY),
                PriceLine(f"{strat.slow} 日均线", ma(close, strat.slow) / factor, palette.TEXT),
            ]
        elif isinstance(strat, Donchian):
            # 与策略一样先 shift(1)：通道不含当天，收盘价越过它才算突破。
            before = close.shift(1)
            lines += [
                PriceLine(f"进场通道（{strat.entry_n} 日）",
                          rolling_high(before, strat.entry_n) / factor,
                          palette.NEUTRAL, "dash", "hvh"),
                PriceLine(f"离场通道（{strat.exit_n} 日）",
                          rolling_low(before, strat.exit_n) / factor,
                          palette.NEUTRAL, "dot", "hvh"),
            ]
    return lines


def _signal_trace(bars: pd.DataFrame, placed: list[tuple[pd.Timestamp, SignalMark]], *,
                  action: str) -> go.Scatter:
    buying = action == "buy"
    notes: dict[pd.Timestamp, list[str]] = {}
    for x, mark in placed:
        notes.setdefault(x, []).append(f"{_cat(mark.day)} {mark.note}")
    ys = [bars.loc[x, "low"] * (1 - _SIGNAL_PAD) if buying else bars.loc[x, "high"] * (1 + _SIGNAL_PAD)
          for x in notes]
    name = "买入信号" if buying else "卖出信号"
    return go.Scatter(
        x=[_cat(x) for x in notes], y=ys, mode="markers", name=name,
        customdata=[["<br>".join(lines)] for lines in notes.values()],
        marker=dict(symbol="diamond", size=10, color=palette.UP if buying else palette.DOWN),
        hovertemplate=f"{name}<br>%{{customdata[0]}}<extra></extra>")


def price_text(price: float) -> str:
    text = f"{price:,.3f}"
    return text[:-1] if text.endswith("0") else text


def _own_traces(bars: pd.DataFrame, placed: list[tuple[pd.Timestamp, Trade]], *, action: str,
                taken: dict[pd.Timestamp, float]) -> list[go.Scatter]:
    """taken 是同一根 K 线上别的标记已经占到多远，自己的标记排在它外面。"""
    buying = action == "buy"
    notes: dict[pd.Timestamp, list[str]] = {}
    for x, t in placed:
        notes.setdefault(x, []).append(f"{_cat(t.date)}　{t.shares:,.0f} 股 @ {price_text(t.price)}")
    gap = (bars["high"].max() - bars["low"].min()) * _OWN_GAP
    ys = [bars.loc[x, "low"] * (1 - taken.get(x, 0.0)) - gap if buying
          else bars.loc[x, "high"] * (1 + taken.get(x, 0.0)) + gap for x in notes]
    xs, name = [_cat(x) for x in notes], "你的买入" if buying else "你的卖出"
    return [
        go.Scatter(x=xs, y=ys, mode="markers", name=name, legendgroup=name,
                   customdata=[["<br>".join(lines)] for lines in notes.values()],
                   marker=dict(symbol="square", size=17, color=palette.UP if buying else palette.DOWN,
                               line=dict(color=palette.BACKGROUND, width=1)),
                   hovertemplate=f"{name}<br>%{{customdata[0]}}<extra></extra>"),
        # 字单独画一层：和方块写在一起的话，图例里会多出一个「Aa」。
        go.Scatter(x=xs, y=ys, mode="text", text=["买" if buying else "卖"] * len(xs), name=name,
                   legendgroup=name, showlegend=False, hoverinfo="skip",
                   textposition="middle center", textfont=dict(size=11, color=palette.BACKGROUND)),
    ]


def _add_levels(fig: go.Figure, bars: pd.DataFrame, levels: Sequence[PriceLevel]) -> None:
    low, high = bars["low"].min(), bars["high"].max()
    reach = (high - low) * _LEVEL_REACH
    drawn = sorted((lv for lv in levels if low - reach <= lv.price <= high + reach),
                   key=lambda lv: lv.price)
    for i, level in enumerate(drawn):
        fig.add_shape(type="line", name=level.name, xref="paper", x0=0, x1=1, yref="y",
                      y0=level.price, y1=level.price, layer="below",
                      line=dict(color=level.color, dash=level.dash, width=1.2))
        # 两条线挨得近时名字会叠在一起，所以高的写在线上面，低的写在线下面。
        side = "middle" if len(drawn) == 1 else "bottom" if i else "top"
        fig.add_annotation(xref="paper", x=1, xanchor="left", xshift=6, yref="y", y=level.price,
                           yanchor=side, showarrow=False, align="left",
                           text=f"{level.name}<br>{price_text(level.price)}",
                           font=dict(size=_LABEL_FONT_PX, color=palette.TEXT))
    if drawn:
        widest = max(_text_px(text) for lv in drawn for text in (lv.name, price_text(lv.price)))
        fig.update_layout(margin_r=round(widest) + _LABEL_GAP_PX)


def _volume_trace(bars: pd.DataFrame) -> go.Bar:
    rising = bars["close"] >= bars["open"]
    return go.Bar(x=[_cat(d) for d in bars.index], y=bars["volume"] / _SHARES_PER_WAN_HANDS,
                  marker=dict(color=[palette.UP if up else palette.DOWN for up in rising],
                              line_width=0),
                  opacity=0.55, name="成交量", showlegend=False, yaxis="y2", hoverinfo="skip")


def kline_chart(df: pd.DataFrame, trades: list[Trade], title: str, *,
                freq: str = "D", span: str = "all", lines: Sequence[PriceLine] = (),
                signals: Sequence[SignalMark] = (), own: Sequence[Trade] = (),
                levels: Sequence[PriceLevel] = (), around=None, volume: bool = False,
                show_title: bool = True) -> go.Figure:
    """用原始价，不用复权价：图上看到的就是真实价位。给了 around，窗口就停在那一天前后，不是最近一段。"""
    full = resample_bars(df, freq)
    # 在全部 bar 上算好再切窗口：窗口里第一根的涨跌是对它前一根的。
    hover = pd.Series(_bar_hover_text(full), index=full.index) if len(full) else pd.Series(dtype=str)
    bars = _window(full, span, around)
    fig = go.Figure(go.Candlestick(
        x=[_cat(d) for d in bars.index], open=bars["open"], high=bars["high"],
        low=bars["low"], close=bars["close"], name=title, showlegend=show_title,
        increasing=dict(line=dict(color=palette.UP, width=_CANDLE_LINE_WIDTH)),
        decreasing=dict(line=dict(color=palette.DOWN, width=_CANDLE_LINE_WIDTH)),
        text=list(hover.loc[bars.index]) if len(bars) else [],
        hovertemplate="%{text}<extra></extra>"))
    for line in lines:
        # 周 K、月 K 上取该周期最后一天的值，画的仍是「N 日」线，不是 N 周线。
        fig.add_trace(go.Scatter(
            x=[_cat(d) for d in bars.index], y=line.values.reindex(bars.index).round(3),
            mode="lines", name=line.name, line=dict(color=line.color, dash=line.dash,
                                                    shape=line.shape, width=1.3),
            hovertemplate=f"{line.name} %{{y:.2f}}<extra></extra>"))
    if len(bars):
        first, last = bars.index[0], bars.index[-1]
        # 要在全部 bar 上找，再留下窗口里的：直接在窗口里找，窗口外的成交会全堆到头尾两根上。
        placed = [(x, t) for t in trades
                  if first <= (x := _bar_for(full.index, t.date)) <= last]
        flagged = [(x, s) for s in signals if s.day <= full.index[-1]
                   and first <= (x := _bar_for(full.index, s.day)) <= last]
        for action in ("buy", "sell"):
            if picked := [(x, t) for x, t in placed if t.action == action]:
                fig.add_trace(_marker_trace(bars, picked, action=action))
        for action in ("buy", "sell"):
            if picked := [(x, s) for x, s in flagged if s.action == action]:
                fig.add_trace(_signal_trace(bars, picked, action=action))
        mine = [(x, t) for t in own if df.index[0] <= t.date <= df.index[-1]
                and first <= (x := _bar_for(full.index, t.date)) <= last]
        for action in ("buy", "sell"):
            if picked := [(x, t) for x, t in mine if t.action == action]:
                taken = {x: _MARKER_PAD for x, t in placed if t.action == action}
                taken |= {x: _SIGNAL_PAD for x, s in flagged if s.action == action}
                fig.add_traces(_own_traces(bars, picked, action=action, taken=taken))
    fig.update_layout(
        height=550,
        xaxis=dict(type="category", categoryorder="category ascending",
                   rangeslider_visible=False,
                   nticks=8),
        hovermode="x unified",
        dragmode="pan",
        hoverlabel=dict(align="left"),
        legend=dict(orientation="h", x=1, xanchor="right", y=1.0, yanchor="bottom"),
        # 这三项不变时，页面重跑会保留使用者缩放到的位置。
        uirevision=f"{title}:{freq}:{span}" + (f":{around}" if around else ""),
    )
    if show_title:
        fig.update_layout(title=dict(text=title, x=0, xanchor="left"))
    else:
        fig.update_layout(legend=dict(x=0, xanchor="left"), margin=dict(t=60, b=30, l=50, r=20))
    if len(bars) and last == full.index[-1]:
        _add_levels(fig, bars, levels)
    if volume and "volume" in bars.columns:
        fig.add_trace(_volume_trace(bars))
        fig.update_layout(
            height=KLINE_VOLUME_HEIGHT, bargap=0.25,
            # 日期横着写、最多五个：窗口窄时 plotly 会把它们斜过来，底边放不下就被裁掉；六个会挤到一起。
            xaxis=dict(anchor="y2", tickangle=0, nticks=5),
            yaxis=dict(domain=[0.24, 1.0]),
            # 纵向钉死：在 K 线上滚轮缩放时，成交量的零点不能跟着跑。
            yaxis2=dict(domain=[0.0, 0.18], anchor="x", rangemode="tozero", fixedrange=True,
                        nticks=3, tickformat=",~g", title=dict(text="万手", font_size=11)))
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
    fig.update_layout(
        xaxis=dict(type="category", categoryorder="category ascending", nticks=8, anchor="y2"),
        yaxis=dict(domain=[0.36, 1.0], range=[0, 1], tickformat=".0%", tickvals=[0, 0.25, 0.5, 0.75, 1]),
        yaxis2=dict(domain=[0.0, 0.30], anchor="x", tickvals=[-lo_top, 0, hi_top],
                    ticktext=[f"{lo_top:,d}", "0", f"{hi_top:,d}"]),
        barmode="relative", hovermode="x unified", hoversubplots="axis", dragmode=False, height=420,
        margin=dict(t=40, b=30, l=50, r=20), legend=dict(orientation="h", y=1.02, yanchor="bottom"))
    return _apply_dark(fig)
