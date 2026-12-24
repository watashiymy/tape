from __future__ import annotations

import pandas as pd

from quant.strategy.base import Strategy


class TSMomentum(Strategy):
    name = "tsmom"
    label = "时序动量"
    param_labels = {"lookback": "回看天数"}

    def __init__(self, lookback: int = 250):
        if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 1:
            raise ValueError(f"参数 lookback 必须是不小于 1 的整数，实际为 {lookback!r}")
        self.lookback = lookback

    def generate_positions(self, df: pd.DataFrame) -> pd.Series:
        c = df["adj_close"]
        return (c / c.shift(self.lookback) - 1.0 > 0).astype(int)
