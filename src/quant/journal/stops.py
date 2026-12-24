"""拿收盘价核对计划止损价。盘中碰到、收盘又回来的不算跌破。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant.data.pipeline import traded
from quant.journal.pnl import Position, StopPlan

_NEEDED = {"close", "adj_factor", "trade_status", "volume"}


@dataclass(frozen=True)
class StopCheck:
    """day 为 None：买入之后还没有收盘价可比，不等于没跌破。"""
    planned: float
    stop: float  # 按除权折算到最新价位，没除过权就等于 planned
    close: float | None = None
    day: date | None = None
    days_below: int = 0  # 到 day 为止，连续几个交易日收在止损价下方


def check(position: Position, bars: pd.DataFrame | None) -> StopCheck | None:
    """没填计划止损价的返回 None。分几次买、填的不一样时，看最高的那个：价格往下走，最先碰到它。"""
    if not position.stop_plans:
        return None
    checks = [_check_plan(plan, bars) for plan in position.stop_plans]
    return max(checks, key=lambda c: (c.days_below > 0, c.stop))


def _check_plan(plan: StopPlan, bars: pd.DataFrame | None) -> StopCheck:
    unknown = StopCheck(planned=plan.price, stop=plan.price)
    if bars is None or not _NEEDED <= set(bars.columns):
        return unknown
    df = traded(bars.sort_index()).dropna(subset=["close", "adj_factor"])
    bought = pd.Timestamp(plan.bought)
    held = df[df.index >= bought]
    if held.empty:
        return unknown
    before = df[df.index <= bought]
    base = float((before if len(before) else held.head(1))["adj_factor"].iloc[-1])
    # 除权那天价格会跳低，不折算就会把分红、送股报成跌破。
    stops = (plan.price * base / held["adj_factor"]).round(2).where(
        held["adj_factor"] != base, plan.price)
    below = held["close"] < stops
    return StopCheck(planned=plan.price, stop=float(stops.iloc[-1]),
                     close=float(held["close"].iloc[-1]), day=held.index[-1].date(),
                     days_below=int(below[::-1].cumprod().sum()))
