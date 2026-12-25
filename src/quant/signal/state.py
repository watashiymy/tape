from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant.config import OverlaysCfg
from quant.data.pipeline import prepare_bars
from quant.strategy.base import Strategy
from quant.strategy.pipeline import target_positions


@dataclass(frozen=True)
class State:
    strategy: str
    holding: bool
    since: date | None  # 转成现在这个状态的信号日；行情从头到尾都是同一个状态时没有
    as_of: date


def states(bars: pd.DataFrame, strategies: Sequence[Strategy], *,
           overlays: OverlaysCfg) -> tuple[State, ...]:
    """bars 要和「信号跟踪」交给 scan() 的是同一份，从本地文件读的先过一遍 tracked_bars()。
    overlays 不设默认值，理由同 scan()。
    """
    if bars.empty:
        return ()
    return tuple(state_of(strat.name, target_positions(bars, strat, overlays)) for strat in strategies)


def state_of(strategy: str, positions: pd.Series) -> State:
    """positions 是每天收盘后该不该持有（0/1），不能是空的。"""
    days, pos = positions.index, positions.to_numpy()
    flips = days[1:][pos[1:] != pos[:-1]]
    return State(strategy, bool(pos[-1]), flips[-1].date() if len(flips) else None, days[-1].date())


def tracked_bars(raw: pd.DataFrame | None, covered_start: str | None, start: date) -> pd.DataFrame:
    """「信号跟踪」会拿去算信号的那段行情，只用本地已有的；历史没拉全时是空表。

    它遇到没拉全的票会先补齐再算。拿半截历史算不会报错，但从哪天起、有时连持有还是空仓都和信号对不上。
    """
    if raw is None or raw.empty or not covered_start or date.fromisoformat(covered_start) > start:
        return pd.DataFrame()
    bars, _ = prepare_bars(raw)
    return bars[bars.index >= pd.Timestamp(start)]
