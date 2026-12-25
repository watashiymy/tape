from __future__ import annotations

import math
from collections.abc import Sequence

import pandas as pd

from quant.backtest.portfolio import Trade

TRADING_DAYS = 252
# 整整一年的区间，首尾碰上假日时跨度会差几天，到不了 365。
FULL_YEAR_DAYS = 350


def compute_metrics(equity: pd.Series, trades: list[Trade]) -> dict:
    total = float(equity.iloc[-1] / equity.iloc[0] - 1)
    # 按日历天数折算，不用 bar 数 / 252：A 股一年只有约 243 个交易日，那样会系统性高估。
    days = (equity.index[-1] - equity.index[0]).days
    cagr = float((equity.iloc[-1] / equity.iloc[0]) ** (365.25 / days) - 1) if days >= FULL_YEAR_DAYS else None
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


def window(equity: pd.Series, first: str, last: str) -> pd.Series:
    """从 first 的前一个交易日收盘起，到 last 为止；更早没有净值的，从第一行起。"""
    cut = equity[equity.index <= pd.Timestamp(last)]
    before = cut.index[cut.index < pd.Timestamp(first)]
    return cut[cut.index >= before[-1]] if len(before) else cut


def period_metrics(equity: pd.Series, trips: pd.DataFrame) -> dict:
    """与 compute_metrics 同样的八项，只算 equity 这一段；交易的四项按卖出日落在这一段里的算。"""
    first, last = (d.date().isoformat() for d in equity.index[[0, -1]])
    closed = trips.loc[[isinstance(d, str) and first < d <= last for d in trips["sell_date"]]]
    pnls, days = ([None if pd.isna(v) else float(v) for v in closed[name]] for name in ("pnl", "holding_days"))
    return {**compute_metrics(equity, []), **trade_stats(pnls, days)}


def yearly_returns(equity: pd.Series, benchmark: pd.Series | None = None) -> pd.DataFrame:
    """每年从上一年最后一天的值起算，第一年从第一行起算；收益和回撤都是比率，缺的是 NaN。"""
    rows = []
    for year in equity.index.year.unique():
        before = equity[equity.index.year < year].iloc[-1:]
        span = pd.concat([before, equity[equity.index.year == year]])
        # 只有一行的那一年只是起点：选了起始日的回测，净值从前一个交易日的本金算起。
        if len(span) < 2:
            continue
        rows.append({"year": int(year), "strategy": _change(span),
                     "benchmark": math.nan if benchmark is None else _change(same_period(benchmark, span)),
                     "max_drawdown": float((span / span.cummax() - 1).min())})
    return pd.DataFrame(rows, columns=["year", "strategy", "benchmark", "max_drawdown"])


def _change(series: pd.Series) -> float:
    return float(series.iloc[-1] / series.iloc[0] - 1) if len(series) > 1 else math.nan


ROUND_TRIP_COLUMNS = ("symbol", "buy_date", "buy_price", "shares", "sell_date", "sell_price", "pnl",
                      "return", "holding_days", "exit_reason")


def round_trips(trades: pd.DataFrame, open_trades: pd.DataFrame | None = None,
                last_day: str = "") -> pd.DataFrame:
    """把 trades.csv 的买卖两行合成一笔。没卖的 sell_date 是空值，盈亏取自 open_trades，按最后的收盘价算。

    股数是买入时的：除权之后卖出那一行的股数会变，拿它除就算不对成本。
    """
    rows, held = [], {}
    for t in trades.to_dict("records"):
        if t["action"] == "buy":
            held[t["symbol"]] = row = dict.fromkeys(ROUND_TRIP_COLUMNS) | {
                "symbol": t["symbol"], "buy_date": t["date"], "buy_price": t["price"], "shares": t["shares"],
                "cost": t["price"] * t["shares"] + t["commission"]}
            rows.append(row)
        elif (row := held.pop(t["symbol"], None)) is not None:
            row |= {"sell_date": t["date"], "sell_price": t["price"],
                    **{name: t.get(name) for name in ("pnl", "holding_days", "exit_reason")}}
    floating = {} if open_trades is None else dict(zip(open_trades["symbol"], open_trades["pnl"]))
    for symbol, row in held.items():
        row["pnl"] = floating.get(symbol)
        if last_day:
            row["holding_days"] = (pd.Timestamp(last_day) - pd.Timestamp(row["buy_date"])).days
    out = pd.DataFrame(rows, columns=[*ROUND_TRIP_COLUMNS, "cost"])
    for name in ("pnl", "holding_days"):
        out[name] = pd.to_numeric(out[name], errors="coerce")
    out["return"] = out["pnl"] / out.pop("cost")
    return out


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
