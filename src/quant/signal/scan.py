from __future__ import annotations

import pandas as pd

from quant.config import OverlaysCfg
from quant.strategy.base import Strategy
from quant.strategy.pipeline import target_positions


def scan(bars: dict[str, pd.DataFrame], strategies: list[Strategy], *,
         overlays: OverlaysCfg) -> list[dict]:
    """overlays 故意不设默认值：设了的话，漏传就会悄悄按另一套规则算，不报错。"""
    signals: list[dict] = []
    for strat in strategies:
        for sym, df in bars.items():
            pos = target_positions(df, strat, overlays)
            if len(pos) < 2:
                continue
            prev_p, cur = int(pos.iloc[-2]), int(pos.iloc[-1])
            if cur == prev_p:
                continue
            signals.append({
                "date": df.index[-1].strftime("%Y-%m-%d"),
                "symbol": sym,
                "strategy": strat.name,
                "action": "BUY" if cur > prev_p else "SELL",
                "close": float(df["close"].iloc[-1]),
            })
    return signals
