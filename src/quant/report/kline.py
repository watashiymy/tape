"""个股K线图的数据：价格、线、标记都在这里算好，app/kline_component/kline.js 只管画。"""
from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from quant.config import OverlaysCfg
from quant.indicators import atr, ma, rolling_high, rolling_low
from quant.report import fmt, palette
from quant.signal.state import state_of
from quant.strategy.base import Strategy
from quant.strategy.donchian import Donchian
from quant.strategy.ma_cross import MaCross
from quant.strategy.pipeline import atr_trailing_stop, target_positions, trend_gate
from quant.strategy.tsmom import TSMomentum

FREQS: dict[str, tuple[str, str | None]] = {
    "D": ("日K", None),
    "W": ("周K", "W-FRI"),
    "M": ("月K", "ME"),
    "Y": ("年K", "YE"),
}
ADJUSTS = {"qfq": "前复权", "raw": "不复权"}

_PRICES = ("open", "high", "low", "close")
_HOW = {"open": "first", "high": "max", "low": "min", "close": "last",
        "volume": "sum", "amount": "sum", "adj_close": "last"}


@dataclass(frozen=True)
class Line:
    """values 是后复权价，画的时候再折到图上的价位。"""
    name: str
    values: pd.Series
    color: str
    width: int = 1
    step: bool = False


@dataclass(frozen=True)
class StrategyView:
    label: str = ""
    lines: Sequence[Line] = ()
    held: pd.Series | None = None


@dataclass(frozen=True)
class Mark:
    day: date | pd.Timestamp
    side: str  # buy / sell
    kind: str  # run 回测 / signal 信号 / own 自己的成交
    text: str


@dataclass(frozen=True)
class Level:
    name: str
    price: float
    color: str
    since: date | None = None  # 从这天画到最右边，不给就从头画


def price_text(price: float) -> str:
    text = f"{price:,.3f}"
    return text[:-1] if text.endswith("0") else text


def deal_text(day: date | str, shares: float, price: float) -> str:
    return f"{pd.Timestamp(day):%Y-%m-%d}　{shares:,.0f} 股 @ {price_text(price)}"


def run_marks(trades: Iterable) -> list[Mark]:
    """一次回测的成交：引擎给的 Trade，或者 trades.csv 的行。较早的回测没有记卖出原因。"""
    out = []
    for t in trades:
        why = fmt.EXIT_LABELS.get(getattr(t, "exit_reason", None))
        text = deal_text(t.date, t.shares, t.price) + (f"　{why}" if why else "")
        out.append(Mark(pd.Timestamp(t.date), t.action, "run", text))
    return out


def strategy_view(df: pd.DataFrame, strategy: Strategy, overlays: OverlaysCfg) -> StrategyView:
    close = df["adj_close"]
    lines: list[Line] = []
    if isinstance(strategy, MaCross):
        lines += [Line(f"{strategy.fast} 日均线", ma(close, strategy.fast), palette.PRIMARY),
                  Line(f"{strategy.slow} 日均线", ma(close, strategy.slow), palette.TEXT)]
    elif isinstance(strategy, Donchian):
        # 与策略一样先 shift(1)：通道不含当天，收盘价越过它才算突破。
        before = close.shift(1)
        lines += [Line(f"进场通道（{strategy.entry_n} 日）", rolling_high(before, strategy.entry_n),
                       palette.PRIMARY, step=True),
                  Line(f"离场通道（{strategy.exit_n} 日）", rolling_low(before, strategy.exit_n),
                       palette.TEXT, step=True)]
    elif isinstance(strategy, TSMomentum):
        lines.append(Line(f"{strategy.lookback} 日前的收盘价", close.shift(strategy.lookback),
                          palette.PRIMARY))
    if overlays.trend_filter.enabled:
        n = overlays.trend_filter.n
        lines.append(Line(f"{n} 日均线", ma(close, n), palette.NEUTRAL, width=2))
    if overlays.atr_stop.enabled:
        lines.append(Line("ATR 止损", _atr_stop(df, strategy, overlays), palette.STOP, step=True))
    return StrategyView(strategy.label, lines, target_positions(df, strategy, overlays).astype(bool))


def _atr_stop(df: pd.DataFrame, strategy: Strategy, overlays: OverlaysCfg) -> pd.Series:
    """策略持有期间每天的止损价，跌破的那天也算在内；空仓的日子是 NaN。"""
    n, k = overlays.atr_stop.n, overlays.atr_stop.k
    base = strategy.generate_positions(df).astype(bool)
    if overlays.trend_filter.enabled:
        base &= trend_gate(df, overlays.trend_filter.n)
    held = atr_trailing_stop(df, base.astype(int), n=n, k=k).astype(bool)
    before = held.shift(1, fill_value=False)
    entered = (held & ~before).cumsum()
    inside = held | (before & base)
    peak = df["adj_close"].where(inside).groupby(entered).cummax()
    return (peak - k * atr(df, n)).where(inside)


def resample(df: pd.DataFrame, freq: str) -> pd.DataFrame:
    if freq not in FREQS:
        raise ValueError(f"未知的 K 线周期 {freq!r}，只能是 {list(FREQS)}")
    rule = FREQS[freq][1]
    if rule is None or df.empty:
        return df
    bars = df.resample(rule).agg({c: _HOW[c] for c in df.columns})
    last_day = df.index.to_series().resample(rule).last()
    keep = bars["close"].notna()
    bars = bars[keep]
    # 日期换成该周期最后一个交易日：resample 给的是周五或月末，不一定是交易日。
    bars.index = pd.DatetimeIndex(last_day[keep].to_numpy(), name=df.index.name)
    return bars


def _scale(df: pd.DataFrame, adjusted: bool) -> pd.Series | float:
    """后复权价乘上它，就是图上的价位。前复权以最后一天为准，所以最后一根的价格就是真实价格。"""
    return 1.0 / (df["adj_factor"].iloc[-1] if adjusted else df["adj_factor"])


def _numbers(values: Iterable[float], digits: int | None = None) -> list[float | None]:
    return [None if v != v else round(float(v), digits) for v in values]


def _spans(flags: Sequence[bool]) -> list[list[int]]:
    out: list[list[int]] = []
    for i, on in enumerate(flags):
        if on and out and out[-1][1] == i - 1:
            out[-1][1] = i
        elif on:
            out.append([i, i])
    return out


def spec(df: pd.DataFrame, *, key: str, freq: str = "D", adjusted: bool = True,
         view: StrategyView = StrategyView(), marks: Sequence[Mark] = (),
         levels: Sequence[Level] = (), around: date | None = None) -> dict:
    """df 是 prepare_bars 的结果。key 不变时，页面重跑会保留使用者看到的位置。"""
    scale = _scale(df, adjusted) if len(df) else 1.0
    prices = pd.DataFrame({c: df[f"adj_{c}"] * scale for c in _PRICES})
    bars = resample(prices.assign(volume=df["volume"], amount=df["amount"],
                                  adj_close=df["adj_close"]), freq)
    index = bars.index

    def at(day) -> int | None:
        day = pd.Timestamp(day)
        if not len(index) or not df.index[0] <= day <= df.index[-1]:
            return None
        return int(index.searchsorted(day))

    def start(day) -> int:
        return 0 if day is None else min(int(index.searchsorted(pd.Timestamp(day))), len(index) - 1)

    grouped: dict[tuple[int, str, str], list[str]] = {}
    for mark in marks:
        if (i := at(mark.day)) is not None:
            grouped.setdefault((i, mark.side, mark.kind), []).append(mark.text)
    held = [] if view.held is None else view.held.reindex(index).eq(True).tolist()
    return {
        "id": f"{key}:{freq}" + (f":{around}" if around else ""),
        "freq": freq,
        "t": [f"{d:%Y-%m-%d}" for d in index],
        **{c[0]: _numbers(bars[c], 3) for c in _PRICES},
        # 涨跌始终按复权价算：不复权的图上，除权那天两根 K 线之间的跳空不是亏损。
        "p": _numbers(bars["adj_close"].pct_change(), 5),
        "v": _numbers(bars["volume"]),
        "a": _numbers(bars["amount"]),
        # 周 K、月 K 上取该周期最后一天的值，画的仍是「N 日」线，不是 N 周线。
        "lines": [{"name": x.name, "color": x.color, "width": x.width, "step": x.step,
                   "v": _numbers((x.values * scale).reindex(index), 3)} for x in view.lines],
        "held": _spans(held),
        "state": _state_text(view),
        "marks": [{"i": i, "side": side, "kind": kind, "text": lines}
                  for (i, side, kind), lines in sorted(grouped.items())],
        "levels": [{"name": x.name, "price": round(float(x.price), 3), "color": x.color,
                    "from": start(x.since)} for x in levels],
        "around": None if around is None else at(around),
    }


def _state_text(view: StrategyView) -> str:
    if view.held is None or view.held.empty:
        return ""
    now = state_of(view.label, view.held)
    since = f"，{now.since:%Y-%m-%d} 起" if now.since else ""
    return f"{view.label}{'持有' if now.holding else '空仓'}{since}"


def theme() -> dict:
    return {"bg": palette.BACKGROUND, "surface": palette.SURFACE, "text": palette.TEXT,
            "muted": palette.NEUTRAL, "line": palette.HAIRLINE, "grid": palette.MUTED_DIM,
            "up": palette.UP, "down": palette.DOWN, "accent": palette.PRIMARY,
            "font": palette.MONO}


LIBRARY = "lightweight-charts.standalone.production.js"


def page(spec: dict, title: str, assets: Path) -> str:
    """单独一个网页文件，断网也能打开。"""
    html = (assets / "index.html").read_text(encoding="utf-8")
    args = json.dumps({"spec": spec, "theme": theme(), "title": title},
                      ensure_ascii=False).replace("</", "<\\/")
    for name, before in ((LIBRARY, ""), ("kline.js", f"window.KLINE_ARGS = {args};\n")):
        tag = f'<script src="{name}"></script>'
        if tag not in html:
            raise ValueError(f"index.html 里没有 {tag}")
        html = html.replace(tag, f"<script>{before}{(assets / name).read_text(encoding='utf-8')}</script>")
    return html
