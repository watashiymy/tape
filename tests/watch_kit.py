"""盯盘程序的测试共用的假数据：虚构的持仓、几根编出来的 K 线、假的行情来源和可以拨的钟。"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from quant.config import load_settings
from quant.data.cache import BarCache
from quant.journal import schema, store
from quant.market.session import Calendar
from quant.market.sources import StockQuote
from quant.watch import feed
from quant.watch.feed import Feed, Tick
from tests.conftest import make_bars

TODAY, PREV = date(2026, 12, 30), date(2026, 12, 29)
WEEKDAYS = frozenset(d.date() for d in pd.bdate_range("2026-01-01", "2026-12-31"))
CALENDAR = Calendar(first=date(2026, 1, 1), last=date(2026, 12, 31), trading=WEEKDAYS)
NAMES = {"000333": "美的集团", "600519": "贵州茅台", "600036": "招商银行", "000651": "格力电器"}
UNSET = datetime(2026, 12, 30, 10, 0)

SETTINGS = """\
universe: [{pool}]
benchmark: "000300"
backtest: {{start: "2026-01-01", capital: 1000000}}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax: [{{rate: 0.0005}}]
  slippage: 0.001
strategies:
  ma_cross: {{fast: 2, slow: 4}}
"""


def make_root(tmp_path: Path, pool=("000333",)) -> Path:
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "settings.yaml").write_text(
        SETTINGS.format(pool=", ".join(f'"{s}"' for s in pool)), encoding="utf-8")
    return tmp_path


def bars(closes, *, end: date = PREV, factors=None) -> pd.DataFrame:
    days = pd.bdate_range(end=end, periods=len(closes))
    return make_bars([{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1000,
                       "amount": 1e8, "adj_factor": 1.0 if factors is None else factors[i]}
                      for i, (d, c) in enumerate(zip(days, closes))])


def save_bars(root: Path, symbol: str, frame: pd.DataFrame, covered: str = "2026-01-01") -> None:
    cache = BarCache(root / "data" / "cache")
    cache.save(symbol, frame)
    cache.save_meta(symbol, {"covered_start": covered})


def buy(root: Path, symbol: str, price: float, *, stop: float | None = None,
        day: date = date(2026, 12, 1), shares: float = 100) -> None:
    costs = load_settings(root / "config" / "settings.yaml").costs
    row = schema.apply_defaults({"date": day.isoformat(), "symbol": symbol, "name": NAMES[symbol],
                                 "kind": "buy", "shares": shares, "price": price,
                                 "source": "discretionary", "stop_plan": stop}, costs=costs)
    store.append_trade({k: v for k, v in row.items() if k != "trade_id"}, root / store.TRADES_PATH)


def quote(symbol: str, price: float, prev: float, *, low: float | None = None, at: str = "",
          halted: bool = False, opened: bool = True, amount: float = 1e8,
          source: str = feed.TENCENT) -> StockQuote:
    opn = prev if opened else 0.0
    ts = datetime.fromisoformat(f"2026-12-30T{at}") if at else UNSET
    return StockQuote(symbol=symbol, name=NAMES.get(symbol, symbol), price=price, prev_close=prev,
                      open=opn, high=max(price, opn), low=min(price, opn or price) if low is None else low,
                      volume=1e6, amount=amount, ts=ts, halted=halted,
                      limit_up=round(prev * 1.1, 2) if source == feed.TENCENT else None,
                      limit_down=round(prev * 0.9, 2) if source == feed.TENCENT else None,
                      source=source)


class Clock:
    def __init__(self, at: str = "09:00:00", day: date = TODAY) -> None:
        self.now = datetime.combine(day, time.fromisoformat(at))

    def __call__(self) -> datetime:
        return self.now

    def set(self, at: str) -> None:
        self.now = datetime.combine(self.now.date(), time.fromisoformat(at))

    def tick(self, seconds: float = 3.0) -> None:
        self.now += timedelta(seconds=seconds)


class FakeFetcher:
    """两家默认给同样的行情，各自的时刻比取数时刻晚 2 秒。测试改 quotes、down、frozen 来造各种情况。

    没写时刻的那几只，行情时间跟着这一家的时刻走。
    """

    def __init__(self) -> None:
        self.quotes: dict[str, StockQuote] = {}
        self.only: dict[str, dict[str, StockQuote]] = {}  # 某一家和另一家不一样的那几只
        self.down: dict[str, str] = {}  # 取不到的来源和原因
        self.frozen: dict[str, datetime] = {}  # 行情停在某一刻的来源
        self.asked: list[tuple[str, ...]] = []

    def fetch(self, symbols, clock) -> Tick:
        self.asked.append(tuple(symbols))
        at = clock()
        feeds = {}
        for source in feed.SOURCES:
            if source in self.down:
                continue
            beat = self.frozen.get(source, at - timedelta(seconds=2))
            got = {s: replace(q, ts=beat) if q.ts == UNSET else q
                   for s, q in (self.quotes | self.only.get(source, {})).items() if s in symbols}
            feeds[source] = Feed(got, {}, beat)
        return Tick(at, feeds, dict(self.down))

    def close(self) -> None:
        pass
