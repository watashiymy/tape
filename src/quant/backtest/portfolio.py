from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


@dataclass
class Trade:
    symbol: str
    action: str
    date: pd.Timestamp
    price: float  # 含滑点
    shares: float
    commission: float
    stamp: float = 0.0
    pnl: float | None = None
    holding_days: int | None = None  # 自然日


@dataclass
class Slot:
    symbol: str
    cash: float
    budget: float = 0.0
    shares: float = 0.0
    entry_date: pd.Timestamp | None = None
    cost_basis: float = 0.0  # 含佣金
    last_close: float | None = None
    last_factor: float | None = None


@dataclass
class BacktestResult:
    equity: pd.Series
    trades: list[Trade]
    skipped: list[tuple] = field(default_factory=list)  # (date, symbol, 原因)
