from __future__ import annotations

import math

import pandas as pd

from quant.config import OverlaysCfg
from quant.indicators import atr, ma
from quant.strategy.base import Strategy

# 写进回测的 trades.csv，改了的话旧结果里的原因就认不出来；显示名在 fmt.EXIT_LABELS。
EXIT_SIGNAL, EXIT_TREND, EXIT_ATR = "signal", "trend_filter", "atr_stop"


def target_positions(df: pd.DataFrame, strategy: Strategy,
                     overlays: OverlaysCfg) -> pd.Series:
    """目标仓位的唯一出口：各入口不能直接调 generate_positions，否则叠加层会漏掉而不报错。
    overlays 故意不给默认值，漏传要当场报错。
    """
    return _layers(df, strategy, overlays)[-1][1]


def exit_reasons(df: pd.DataFrame, strategy: Strategy, overlays: OverlaysCfg) -> pd.Series:
    """仓位由 1 变 0 的那天写下是哪一层先空仓的（EXIT_*），别的日子是空值。"""
    layers = _layers(df, strategy, overlays)
    pos = layers[-1][1]
    left = (pos.shift(1) == 1) & (pos == 0)
    out = pd.Series(None, index=df.index, dtype=object)
    for reason, layer in reversed(layers):
        out[left & (layer == 0)] = reason
    return out


def _layers(df: pd.DataFrame, strategy: Strategy,
            overlays: OverlaysCfg) -> list[tuple[str, pd.Series]]:
    pos = strategy.generate_positions(df)
    layers = [(EXIT_SIGNAL, pos)]
    # 先趋势过滤再止损：反过来的话，止损会先替本来就不该持有的下跌触发，
    # 之后基础信号一直是 1 的策略再也进不了场。
    if overlays.trend_filter.enabled:
        pos = (pos.astype(bool) & trend_gate(df, overlays.trend_filter.n)).astype(int) \
            .rename(pos.name)
        layers.append((EXIT_TREND, pos))
    if overlays.atr_stop.enabled:
        pos = atr_trailing_stop(df, pos, n=overlays.atr_stop.n, k=overlays.atr_stop.k)
        layers.append((EXIT_ATR, pos))
    return layers


def trend_gate(df: pd.DataFrame, n: int) -> pd.Series:
    close = df["adj_close"]
    line = ma(close, n)
    # 显式判断 notna：靠 NaN 比较为 False 的话，条件一旦改写成否定形式，暖机期就会全部放行。
    return (line.notna() & (close > line)).rename("trend_gate")


def atr_trailing_stop(df: pd.DataFrame, base: pd.Series, *, n: int, k: float) -> pd.Series:
    """收盘价跌破「入场以来最高价 − k×ATR」就离场，之后保持空仓，直到基础信号重新从 0 变 1。"""
    band = k * atr(df, n)
    held = False
    blocked = False
    peak = 0.0
    out: list[int] = []
    # 先取成列表：逐行用 .iloc 取数慢几十倍，「信号池」页要一次算上百只票。
    for wanted, c, b in zip(base.tolist(), df["adj_close"].tolist(), band.tolist(), strict=True):
        if wanted == 0:
            held, blocked = False, False
        elif not blocked:
            peak = c if not held else max(peak, c)  # 每次入场重新算，不沿用上一轮的高点
            held = True
            if not math.isnan(b) and c < peak - b:
                held, blocked = False, True
        out.append(int(held))
    return pd.Series(out, index=df.index, dtype=int, name=base.name)
