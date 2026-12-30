"""盯盘程序只读这一份清单。在本机，它从交易记录、信号池和本地行情生成；这些文件它只读不改。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

import pandas as pd

from quant.config import LOCAL_UNIVERSE_NAME, OverlaysCfg, load_settings
from quant.data.cache import BarCache
from quant.data.pipeline import last_close
from quant.data.symbols import SYMBOLS_PATH, load_symbols
from quant.journal import pnl, stops, store

SETTINGS = Path("config") / "settings.yaml"
CACHE = Path("data") / "cache"


@dataclass(frozen=True)
class Holding:
    symbol: str
    name: str
    stop: float | None  # 今天之前买的那几笔的计划止损价，已经折算到 ref_day 那天的价位；没设是 None
    ref_close: float | None  # 本地行情里最近一个有成交的交易日的收盘价
    ref_day: date | None  # 本地行情更新到哪天
    bought_today: bool = False
    all_today: bool = False
    stop_today: float | None = None  # 今天买的那几笔的计划止损价：填的就是今天的价位，今天除权也不用折算


@dataclass(frozen=True)
class Rules:
    """算信号要用的那几样，和“信号跟踪”读的是同一份配置。"""
    start: date
    strategies: dict[str, dict]
    overlays: OverlaysCfg


@dataclass(frozen=True)
class Watchlist:
    holdings: tuple[Holding, ...] = ()
    pool: tuple[str, ...] = ()
    rules: Rules | None = None
    names: dict[str, str] = field(default_factory=dict)
    ledger_error: str = ""
    pool_error: str = ""

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys([*(h.symbol for h in self.holdings), *self.pool]))

    @property
    def stops(self) -> tuple[Holding, ...]:
        return tuple(h for h in self.holdings if h.stop is not None or h.stop_today is not None)


def past_bars(cache: BarCache, symbol: str, today: date) -> pd.DataFrame | None:
    """今天之前的本地行情。盘中跑过“更新”的话，缓存里会有今天没收盘的一行，不能用。"""
    try:
        bars = cache.load(symbol)
    except RuntimeError:
        return None
    if bars is None or bars.empty:
        return None
    return bars[bars.index < pd.Timestamp(today)].sort_index()


def _holding(position: pnl.Position, bars: pd.DataFrame | None, today: date) -> Holding:
    days = [lot.bought >= today for lot in position.lots]
    # 一笔一笔问，取折算后最高的：几笔一起问的话，已经收在下方的那一笔会排在更高的前面。
    checks = [stops.check(replace(position, lots=(lot,)), bars)
              for lot, new in zip(position.lots, days) if not new]
    fresh = [lot.stop_plan for lot, new in zip(position.lots, days) if new and lot.stop_plan is not None]
    last = last_close(bars)
    return Holding(symbol=position.symbol, name=position.name or position.symbol,
                   stop=max((check.stop for check in checks if check is not None), default=None),
                   ref_close=None if math.isnan(last.price) else last.price, ref_day=last.updated,
                   bought_today=any(days), all_today=bool(days) and all(days),
                   stop_today=max(fresh, default=None))


def load(root: Path, today: date) -> Watchlist:
    cache = BarCache(root / CACHE)
    names: dict[str, str] = {}
    try:
        listed = load_symbols(root / SYMBOLS_PATH)
        if listed is not None:
            names = dict(zip(listed[0]["symbol"], listed[0]["name"]))
    except RuntimeError:
        pass

    holdings: tuple[Holding, ...] = ()
    ledger_error = ""
    try:
        positions = pnl.compute_pnl(store.load_trades(root / store.TRADES_PATH)).positions
        holdings = tuple(_holding(p, past_bars(cache, p.symbol, today), today)
                         for p in positions if p.shares > 0)
    except Exception as e:
        ledger_error = f"{type(e).__name__}"
    names |= {h.symbol: h.name for h in holdings if h.name != h.symbol}

    pool: tuple[str, ...] = ()
    rules = None
    pool_error = ""
    try:
        settings = load_settings(root / SETTINGS)
        pool = tuple(settings.universe)
        rules = Rules(settings.start, settings.strategies, settings.overlays)
    except Exception as e:
        pool_error = f"{type(e).__name__}"
    return Watchlist(holdings, pool, rules, names, ledger_error, pool_error)


def signature(root: Path) -> tuple[int, ...]:
    """清单的来源有没有变过。本地行情看整个目录：每存一只票，目录的修改时间都会变。"""
    paths = (root / store.TRADES_PATH, root / SETTINGS, root / "config" / LOCAL_UNIVERSE_NAME,
             root / CACHE)
    return tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in paths)
