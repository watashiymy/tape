from __future__ import annotations

import pandas as pd

from quant.indicators import ma, rolling_high, rolling_low
from quant.strategy.base import Strategy


class Donchian(Strategy):
    name = "donchian"
    label = "唐奇安通道突破"
    param_labels = {"entry_n": "突破天数", "exit_n": "离场天数",
                    "amount_n": "均额天数", "amount_ratio": "放量倍数"}

    def __init__(self, entry_n: int = 20, exit_n: int = 10,
                 amount_n: int = 20, amount_ratio: float = 1.5):
        for pname, v in (("entry_n", entry_n), ("exit_n", exit_n), ("amount_n", amount_n)):
            if not isinstance(v, int) or v < 1:
                raise ValueError(f"参数 {pname} 必须是不小于 1 的整数，实际为 {v!r}")
        if not isinstance(amount_ratio, (int, float)) or amount_ratio <= 0:
            raise ValueError(f"参数 amount_ratio 必须大于 0，实际为 {amount_ratio!r}")
        self.entry_n, self.exit_n = entry_n, exit_n
        self.amount_n, self.amount_ratio = amount_n, amount_ratio

    def generate_positions(self, df: pd.DataFrame) -> pd.Series:
        c, amt = df["adj_close"], df["amount"]
        # 先 shift(1) 再滚动：窗口含当日的话，收盘价永远不会高于 N 日最高价。
        upper = rolling_high(c.shift(1), self.entry_n)
        lower = rolling_low(c.shift(1), self.exit_n)
        amt_ok = amt > self.amount_ratio * ma(amt.shift(1), self.amount_n)
        entry = (c > upper) & amt_ok
        exit_ = c < lower

        pos: list[int] = []
        holding = False
        # 先取成列表：逐行用 .iloc 取数慢几十倍，「信号池」页要一次算上百只票。
        for enters, exits in zip(entry.tolist(), exit_.tolist()):
            if holding and exits:
                holding = False
            elif not holding and enters:
                holding = True
            pos.append(int(holding))
        return pd.Series(pos, index=df.index, dtype=int)
