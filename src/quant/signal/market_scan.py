from __future__ import annotations

from datetime import date

import pandas as pd

from quant.config import OverlaysCfg
from quant.strategy.base import Strategy
from quant.strategy.pipeline import target_positions

MIN_BARS = 130  # 指标暖机要的根数，按双均线定：MA60 × 2 + 10
AMOUNT_WINDOW = 20


def _bars_needed(overlays: OverlaysCfg) -> int:
    trend = overlays.trend_filter
    # 多要 1 根：昨天的均线也得算得出来，否则早就在涨的票会被当成今天新出的信号。
    return max(MIN_BARS, trend.n + 1) if trend.enabled else MIN_BARS


def classify_and_scan(bars: pd.DataFrame, strategies: list[Strategy], expected: date,
                      min_avg_amount: float, *,
                      overlays: OverlaysCfg) -> tuple[list[dict], str | None]:
    """bars.attrs 里要带 symbol 和 name，没带的话结果里就是空串。
    overlays 故意不设默认值：设了的话，漏传就会悄悄按另一套规则算，不报错。
    """
    df = bars[bars.index.date <= expected]
    if df.empty or df.index.max().date() < expected:
        return [], "stale"
    if len(df) < _bars_needed(overlays):
        return [], "insufficient_history"
    if int(df["is_st"].iloc[-1]) == 1:
        return [], "is_st"
    avg_amount = float(df["amount"].iloc[-AMOUNT_WINDOW:].mean())
    if avg_amount < min_avg_amount:
        return [], "low_liquidity"

    # 用后复权价：最后两根跨除权日时，原始价的跳空不是真的涨跌。
    adj_close = df["adj_close"]
    pct_chg = (adj_close.iloc[-1] / adj_close.iloc[-2] - 1.0) * 100.0
    last_amount = float(df["amount"].iloc[-1])
    signals: list[dict] = []
    for strat in strategies:
        pos = target_positions(df, strat, overlays)
        if int(pos.iloc[-1]) == 1 and int(pos.iloc[-2]) == 0:
            signals.append({
                "date": df.index[-1].strftime("%Y-%m-%d"),
                "symbol": bars.attrs.get("symbol", ""),
                "name": bars.attrs.get("name", ""),
                "strategy": strat.name,
                "close": float(df["close"].iloc[-1]),
                "pct_chg": float(pct_chg),
                "amount": last_amount,
                "amount_ratio_20d": last_amount / avg_amount,
            })
    return signals, None


def sort_signals(signals: list[dict]) -> list[dict]:
    return sorted(signals, key=lambda s: (-s["amount"], s["symbol"], s["strategy"]))
