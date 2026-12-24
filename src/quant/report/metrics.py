from __future__ import annotations

import math
from collections.abc import Sequence

import pandas as pd

from quant.backtest.portfolio import Trade

TRADING_DAYS = 252


def compute_metrics(equity: pd.Series, trades: list[Trade]) -> dict:
    total = float(equity.iloc[-1] / equity.iloc[0] - 1)
    # 按日历天数折算，不用 bar 数 / 252：A 股一年只有约 243 个交易日，那样会系统性高估。
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    cagr = float((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1) if years > 0 else 0.0
    daily = equity.pct_change().dropna()
    std = float(daily.std())
    sharpe = float(daily.mean() / std * math.sqrt(TRADING_DAYS)) if std > 0 else 0.0
    peak = equity.cummax()
    max_dd = float(((equity - peak) / peak).min())

    return {
        "total_return": total,
        "cagr": cagr,
        "max_drawdown": max_dd,
        "sharpe": sharpe,
        **trade_stats([t.pnl for t in trades], [t.holding_days for t in trades]),
    }


CURVE_METRICS = ("total_return", "cagr", "max_drawdown", "sharpe")


def same_period(series: pd.Series, equity: pd.Series) -> pd.Series:
    s = series.dropna()
    return s[(s.index >= equity.index[0]) & (s.index <= equity.index[-1])]


def benchmark_metrics(series: pd.Series, equity: pd.Series) -> dict | None:
    s = same_period(series, equity)
    if len(s) < 2:
        return None
    full = compute_metrics(s, [])
    return {k: full[k] for k in CURVE_METRICS}


def trade_stats(pnls: Sequence[float | None],
                holding_days: Sequence[float | None]) -> dict:
    """回测报告与交易日志共用。None 表示算不出盈亏，不计入笔数；正好打平的算没赢。"""
    if len(pnls) != len(holding_days):
        raise ValueError(f"pnls 与 holding_days 长度不一致：{len(pnls)} vs {len(holding_days)}")

    closed = [(p, h) for p, h in zip(pnls, holding_days) if p is not None]
    wins = [p for p, _ in closed if p > 0]
    loss_sum = abs(sum(p for p, _ in closed if p <= 0))
    hold = [h for _, h in closed if h is not None]

    return {
        "n_trades": len(closed),
        "win_rate": len(wins) / len(closed) if closed else None,
        "profit_factor": (sum(wins) / loss_sum) if loss_sum > 0 else None,
        "avg_holding_days": (sum(hold) / len(hold)) if hold else None,
    }
