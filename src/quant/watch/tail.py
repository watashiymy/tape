"""把今天没走完的这根 K 线接在历史后面，交给现成的策略出口去算。

不看策略里面怎么写的：换几个收盘价、几个成交额各算一遍，看结果在哪儿变。新加的策略不用在这里登记。
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant.data.pipeline import last_close, prepare_bars
from quant.market.sources import StockQuote
from quant.strategy.base import Strategy
from quant.strategy.pipeline import target_positions
from quant.watch.watchlist import Rules

BUY, SELL = "BUY", "SELL"
# 14:45 到收盘还会成交全天的一成左右。成交额差得比这多的，收盘前补不上，不报。
REACHABLE = 0.15
FAR_AMOUNT = 1e15
MAIN_BOARD_LIMIT, GROWTH_BOARD_LIMIT = 0.10, 0.20

MET, SHORT = "met", "short"


@dataclass(frozen=True)
class Call:
    symbol: str
    strategy: str
    action: str
    price: float
    threshold: float | None = None  # None：今天收在哪个价都成立
    above: bool = True  # True：收在 threshold 以上（含）成立；False：以下（含）
    far: float | None = None  # 只在一段价位里成立时，另一头的那个价；threshold 是离现价近的那一头
    amount: str = ""  # 空的是这条规则不看成交额
    short_by: float = 0.0  # 成交额还差多少元
    at_limit: bool = False  # 买入时已涨停，或卖出时已跌停

    @property
    def key(self) -> tuple[str, str, str]:
        return self.symbol, self.strategy, self.action

    @property
    def firm(self) -> bool:
        """按现在的价和成交额收盘就成立。不是的话，是价格到了、成交额还差一些。"""
        return self.amount != SHORT


class Today:
    """历史加上今天这一根，可以反复换收盘价和成交额来试。"""

    def __init__(self, bars: pd.DataFrame, factor: float, high: float, low: float) -> None:
        self._bars, self._factor, self._high, self._low = bars, factor, high, low
        self._at = {name: bars.columns.get_loc(name) for name in
                    ("close", "high", "low", "amount", "adj_close", "adj_high", "adj_low")}

    def frame(self, close: float, amount: float) -> pd.DataFrame:
        df = self._bars.copy()
        high, low = max(self._high, close), min(self._low, close)
        for name, value in (("close", close), ("high", high), ("low", low), ("amount", amount),
                            ("adj_close", close * self._factor), ("adj_high", high * self._factor),
                            ("adj_low", low * self._factor)):
            df.iloc[-1, self._at[name]] = value
        return df


def with_today(raw: pd.DataFrame, quote: StockQuote, today: date, start: date) -> Today | None:
    """raw 是今天之前的本地行情，要已经更新到上一个交易日。今天这根只在内存里，不写回本地。"""
    last = last_close(raw)
    if last.day is None or not quote.traded:
        return None
    # 取停牌前最后一个有成交的交易日的因子：停牌期间除权的，停牌那几行的因子已经变了，再乘一遍就折算了两次。
    factor = float(raw["adj_factor"][raw.index <= pd.Timestamp(last.day)].iloc[-1])
    if abs(quote.prev_close - last.price) > 0.005:
        # 今天除权：行情里的昨收是折算过的，复权因子跟着变，复权价才接得上。
        factor *= last.price / quote.prev_close
    row = {"open": quote.open, "high": quote.high, "low": quote.low, "close": quote.price,
           "volume": quote.volume, "amount": quote.amount, "adj_factor": factor,
           "trade_status": 1, "is_st": raw["is_st"].iloc[-1]}
    stamp = pd.DatetimeIndex([pd.Timestamp(today)], name=raw.index.name)
    bars, _ = prepare_bars(pd.concat([raw, pd.DataFrame([row], index=stamp)[list(raw.columns)]]))
    bars = bars[bars.index >= pd.Timestamp(start)]
    if len(bars) < 2 or bars.index[-1] != pd.Timestamp(today):
        return None
    return Today(bars, factor, quote.high, quote.low)


def _fen(price: float) -> int:
    return round(price * 100)


def _limit(symbol: str) -> float:
    """行情没给涨跌停价时按板块估。估窄了，“要收在某个价以上”会被说成“哪个价都成立”，所以宁可宽。"""
    growth = symbol.startswith(("300", "301", "688", "689"))
    return GROWTH_BOARD_LIMIT if growth else MAIN_BOARD_LIMIT


def _band(quote: StockQuote, symbol: str) -> tuple[int, int]:
    """今天能收在哪个范围，单位是分。"""
    low = quote.limit_down or round(quote.prev_close * (1 - _limit(symbol)), 2)
    high = quote.limit_up or round(quote.prev_close * (1 + _limit(symbol)), 2)
    return min(_fen(low), _fen(quote.price)), max(_fen(high), _fen(quote.price))


def _first(yes: int, no: int, holds: Callable[[int], bool]) -> int:
    """holds 在 yes 成立、在 no 不成立，返回两者之间离 no 最近、仍然成立的那个价。"""
    while abs(yes - no) > 1:
        mid = (yes + no) // 2
        if holds(mid):
            yes = mid
        else:
            no = mid
    return yes


def _needed(holds: Callable[[float], bool], amount: float) -> float | None:
    """成交额要到多少才成立。翻了十几倍还不成立的返回 None。"""
    low, high = amount, max(amount, 1e4)
    for _ in range(12):
        low, high = high, high * 2
        if holds(high):
            break
    else:
        return None
    for _ in range(16):
        mid = (low + high) / 2
        if holds(mid):
            high = mid
        else:
            low = mid
    return high


def judge(today: Today, strategy: Strategy, rules: Rules, quote: StockQuote,
          symbol: str) -> Call | None:
    def position(fen: int, amount: float) -> pd.Series:
        return target_positions(today.frame(fen / 100, amount), strategy, rules.overlays)

    price, amount = _fen(quote.price), quote.amount
    low, high = _band(quote, symbol)
    now = position(price, amount)
    before = int(now.iloc[-2])

    def flips(fen: int, amt: float) -> bool:
        return int(position(fen, amt).iloc[-1]) != before

    # 先按真实的价和成交额问：策略里成交额怎么用的都不用猜，“会出信号”和收盘后算的是同一回事。
    if int(now.iloc[-1]) != before:
        state, short_by, assumed = ("" if flips(price, 0.0) else MET), 0.0, amount
    elif flips(price, FAR_AMOUNT):
        needed = _needed(lambda amt: flips(price, amt), amount)
        short_by = math.inf if needed is None else needed - amount
        if short_by > REACHABLE * amount:
            return None
        state, assumed = SHORT, FAR_AMOUNT
    else:
        # 按现价还不成立的不报，离得再近也不报。
        return None

    def holds(fen: int) -> bool:
        return flips(fen, assumed)

    action = SELL if before else BUY
    edges = []
    if low < price and not holds(low):
        edges.append((_first(price, low, holds), True))
    if high > price and not holds(high):
        edges.append((_first(price, high, holds), False))
    edges.sort(key=lambda e: abs(e[0] - price))
    threshold, above = edges[0] if edges else (None, True)
    limit = quote.limit_up if action == BUY else quote.limit_down
    return Call(symbol, strategy.name, action, quote.price,
                None if threshold is None else threshold / 100, above,
                edges[1][0] / 100 if len(edges) > 1 else None, state, short_by,
                at_limit=limit is not None and _fen(limit) == price)


def settled(today: Today, strategy: Strategy, rules: Rules, quote: StockQuote,
            symbol: str) -> Call | None:
    """按现在的价和成交额，今天有没有信号。收盘后拿收盘价来问，就是当天的结果。"""
    pos = target_positions(today.frame(quote.price, quote.amount), strategy, rules.overlays)
    before, now = int(pos.iloc[-2]), int(pos.iloc[-1])
    if now == before:
        return None
    return Call(symbol, strategy.name, BUY if now > before else SELL, quote.price)


def sweep(frames: dict[str, Today], strategies: Sequence[Strategy], rules: Rules,
          quotes: dict[str, StockQuote], ask=judge) -> list[Call]:
    return [call for symbol, today in frames.items() for strategy in strategies
            if (call := ask(today, strategy, rules, quotes[symbol], symbol)) is not None]
