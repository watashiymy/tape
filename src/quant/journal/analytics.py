from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from datetime import date

import pandas as pd

from quant.journal import pnl, schema


# 平仓不满这么多笔时不写胜率与盈亏比：20 笔时，多赢一笔胜率就变 5 个百分点，再少就看不出什么了。
MIN_CLOSED_FOR_RATES = 20


def too_few_closed(summary: Mapping) -> bool:
    """一笔平仓都没有时返回 False：那是没有数，不是数太少。"""
    return 0 < int(summary.get("n_trades") or 0) < MIN_CLOSED_FOR_RATES


def wins_and_losses(summary: Mapping) -> tuple[int, int]:
    """平手算在负里，与 trade_stats 的胜率同一个口径。"""
    closed = int(summary.get("n_trades") or 0)
    wins = round((summary.get("win_rate") or 0.0) * closed)
    return wins, closed - wins


def cumulative_realized(trades: pd.DataFrame) -> list[tuple[date, float]]:
    by_day: dict[date, float] = {}

    for closing in pnl.compute_pnl(trades).closings:
        if closing.pnl is None:
            continue
        by_day[closing.date] = by_day.get(closing.date, 0.0) + closing.pnl

    for day, amount in _dividends(trades):
        by_day[day] = by_day.get(day, 0.0) + amount

    points: list[tuple[date, float]] = []
    total = 0.0
    for day in sorted(by_day):
        total = round(total + by_day[day], 2)
        points.append((day, total))
    return points


def _dividends(trades: pd.DataFrame) -> Iterable[tuple[date, float]]:
    """跳过哪些行、净额怎么算，要与 pnl._apply_dividend 一致，否则曲线终点和「总已实现」对不上。"""
    if trades.empty:
        return
    for row in trades.to_dict("records"):
        if str(row.get("kind") or "").strip() != "dividend":
            continue
        if not str(row.get("symbol") or "").strip():
            continue
        day = schema.parse_date(row.get(schema.DATE_COLUMN))
        amount = schema.to_number(row.get("amount"))
        if day is None or amount is None:
            continue
        fee = schema.to_number(row.get("fee")) or 0.0
        tax = schema.to_number(row.get("tax")) or 0.0
        yield day, round(amount - fee - tax, 2)


def position_weights(positions: Iterable[pnl.Position],
                     prices: Mapping[str, float]) -> list[dict]:
    """没有市价的按成本顶上并标 by_cost，不能漏掉：漏一只，其余标的的占比全都虚高。"""
    rows: list[dict] = []
    for position in positions:
        if position.shares <= 0:
            continue
        price = prices.get(position.symbol)
        priced = price is not None and math.isfinite(price) and price > 0
        rows.append({
            "symbol": position.symbol,
            "name": position.name,
            "value": round(price * position.shares, 2) if priced
                     else round(position.cost, 2),
            "by_cost": not priced,
        })

    total = sum(r["value"] for r in rows)
    if total <= 0:
        return []
    for row in rows:
        row["weight"] = row["value"] / total
    rows.sort(key=lambda r: (-r["value"], r["symbol"]))
    return [{k: r[k] for k in ("symbol", "name", "value", "weight", "by_cost")}
            for r in rows]


def fold_weights(rows: list[dict], keep: int) -> list[dict]:
    """others 是这一块并了几只，0 表示就是单独一只。rows 要已经按市值降序排好。"""
    # 只多出一只时不并：「其他 1 只」不如直接画它自己。
    if len(rows) <= keep + 1:
        return [dict(row, others=0) for row in rows]
    tail = rows[keep:]
    merged = {"symbol": "", "name": "",
              "value": round(sum(r["value"] for r in tail), 2),
              "weight": sum(r["weight"] for r in tail),
              "by_cost": any(r["by_cost"] for r in tail),
              "others": len(tail)}
    return [dict(row, others=0) for row in rows[:keep]] + [merged]
