"""拿收盘价核对计划止损价。盘中碰到、收盘又回来的不算跌破。"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date

import pandas as pd

from quant.data.pipeline import traded
from quant.journal.pnl import OpenLot, Position

_NEEDED = {"close", "adj_factor", "trade_status", "volume"}


@dataclass(frozen=True)
class StopCheck:
    """day 为 None：买入之后还没有收盘价可比，不等于没跌破。"""
    planned: float
    stop: float  # 按除权折算到最新价位，没除过权就等于 planned
    close: float | None = None
    day: date | None = None
    days_below: int = 0  # 到 day 为止，连续几个交易日收在止损价下方
    since: date | None = None  # 这一段跌破是从哪天开始的

    @property
    def room(self) -> float | None:
        """收盘价还要跌多少才到止损价，0.05 = 5%；已经跌破的是负数。"""
        return None if self.close is None else 1 - self.stop / self.close


def check(position: Position, bars: pd.DataFrame | None) -> StopCheck | None:
    """没填计划止损价的返回 None。分几次买、填的不一样时，看最高的那个：价格往下走，最先碰到它。"""
    return max((c for _, c in _checks(position, bars)), key=lambda c: (c.days_below > 0, c.stop), default=None)


def situation(position: Position, bars: pd.DataFrame | None) -> dict[str, dict]:
    """「知道了」记下的就是它。每一笔都要记，没填止损的也要：多出一笔就是又买了。"""
    return {"stops": {lot.trade_id: lot.stop_plan for lot in position.lots},
            "since": {lot.trade_id: c.since.isoformat() for lot, c in _checks(position, bars) if c.since}}


def unchanged(seen: Mapping | None, now: Mapping) -> bool:
    """看过之后情况变没变。只少不多不算变：卖掉几笔、收回去了，都不用再提醒。"""
    try:
        return all(now[part].items() <= seen[part].items() for part in ("stops", "since"))
    except (KeyError, TypeError, AttributeError):
        return False


def replan(position: Position, stop: float | None, bars: pd.DataFrame | None) -> Position:
    """剩下的几笔都改按 stop 止损，None 是不设止损。stop 是现在的价位，记进每一笔的要折回买入那天的价位。"""
    return replace(position, lots=tuple(
        replace(lot, stop_plan=None if stop is None else _plan_for(lot, stop, bars)) for lot in position.lots))


def _checks(position: Position, bars: pd.DataFrame | None) -> list[tuple[OpenLot, StopCheck]]:
    return [(lot, _check_lot(lot, bars)) for lot in position.lots if lot.stop_plan is not None]


def _since_bought(lot: OpenLot, bars: pd.DataFrame | None) -> tuple[pd.DataFrame, float] | None:
    """买入以来有成交的交易日，和买入那天的复权因子。一天都没有的返回 None。"""
    if bars is None or not _NEEDED <= set(bars.columns):
        return None
    df = traded(bars.sort_index()).dropna(subset=["close", "adj_factor"])
    bought = pd.Timestamp(lot.bought)
    held = df[df.index >= bought]
    if held.empty:
        return None
    before = df[df.index <= bought]
    return held, float((before if len(before) else held.head(1))["adj_factor"].iloc[-1])


def _check_lot(lot: OpenLot, bars: pd.DataFrame | None) -> StopCheck:
    found = _since_bought(lot, bars)
    if found is None:
        return StopCheck(planned=lot.stop_plan, stop=lot.stop_plan)
    held, base = found
    # 除权那天价格会跳低，不折算就会把分红、送股报成跌破。
    stops = (lot.stop_plan * base / held["adj_factor"]).round(2).where(
        held["adj_factor"] != base, lot.stop_plan)
    below = held["close"] < stops
    days = int(below[::-1].cumprod().sum())
    return StopCheck(planned=lot.stop_plan, stop=float(stops.iloc[-1]),
                     close=float(held["close"].iloc[-1]), day=held.index[-1].date(),
                     days_below=days, since=held.index[-days].date() if days else None)


def _plan_for(lot: OpenLot, stop: float, bars: pd.DataFrame | None) -> float:
    """位数取刚好够用的：折回来的数会显示在历史记录里，37.58 比 37.583333 好认。"""
    found = _since_bought(lot, bars)
    if found is None:
        return stop
    held, base = found
    exact = stop * float(held["adj_factor"].iloc[-1]) / base
    for digits in range(2, 7):
        plan = round(exact, digits)
        if _check_lot(replace(lot, stop_plan=plan), bars).stop == stop:
            return plan
    return exact
