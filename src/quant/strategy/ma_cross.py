from __future__ import annotations

import pandas as pd

from quant.indicators import ma
from quant.strategy.base import Strategy


class MaCross(Strategy):
    name = "ma_cross"
    label = "双均线交叉"
    param_labels = {"fast": "短均线", "slow": "长均线"}

    def __init__(self, fast: int = 20, slow: int = 60):
        for pname, v in (("fast", fast), ("slow", slow)):
            if not isinstance(v, int) or v < 1:
                raise ValueError(f"参数 {pname} 必须是不小于 1 的整数，实际为 {v!r}")
        if fast >= slow:
            raise ValueError(f"参数 fast 必须小于 slow，实际为 fast={fast!r}, slow={slow!r}")
        self.fast, self.slow = fast, slow

    def generate_positions(self, df: pd.DataFrame) -> pd.Series:
        f = ma(df["adj_close"], self.fast)
        s = ma(df["adj_close"], self.slow)
        return (f > s).astype(int)
