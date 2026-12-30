"""盘中拿现价比计划止损价。碰到叫“触及”，收盘还在下方才是“跌破”，两件事分开报。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time

from quant.market.sources import StockQuote
from quant.watch import words
from quant.watch.watchlist import Holding

OPEN = time(9, 30)


@dataclass(frozen=True)
class Level:
    stop: float  # 今天要比的止损价
    was: float | None = None  # 今天除权、按比例折算过的话，折算前是多少
    unchecked: bool = False  # 本地行情没更新到上一个交易日，没法核对今天除没除权
    today: bool = False  # 今天买的那几笔的止损价


def levels(holding: Holding, quote: StockQuote, prev_day: date | None) -> list[Level]:
    """一只持仓今天要比的价位。通常一个；今天加仓、止损价填得比之前的高，才有两个。"""
    fresh = holding.ref_day is not None and prev_day is not None and holding.ref_day >= prev_day
    out = []
    if holding.stop is not None:
        earlier = Level(holding.stop, unchecked=not fresh)
        if fresh and holding.ref_close and abs(quote.prev_close - holding.ref_close) > 0.005:
            # 除权日的昨收是折算过的，止损价不跟着折算，分红送股会被报成触及。
            earlier = Level(round(holding.stop * quote.prev_close / holding.ref_close, 2), holding.stop)
        out.append(earlier)
    # 今天买的那几笔，止损价填的就是今天的价位，不折算。比之前的高才单独盯：只盯它的话，
    # 之前买的那部分（今天能卖）碰到自己的止损价时就不报了。
    if holding.stop_today is not None and (not out or holding.stop_today > out[0].stop):
        out.append(Level(holding.stop_today, today=True))
    return out


def key(symbol: str, today: bool) -> str:
    """同一只票的两个价位各记各的，各报一次。"""
    return f"touch:{symbol}:today" if today else f"touch:{symbol}"


def hit(quote: StockQuote, at: Level) -> bool:
    # 今天才买的那几笔只比现价：当天的最低价可能是买入之前的。
    seen = quote.price if at.today else min(quote.price, quote.low)
    return quote.traded and seen <= at.stop + 1e-9


def below(quote: StockQuote, stop: float) -> bool:
    """收盘价拿来问，就是现成的止损规则认的“跌破”。"""
    return quote.traded and quote.price < stop - 1e-9


def describe(holding: Holding, at: Level, quote: StockQuote, *, other: StockQuote | None,
             alone: str = "") -> str:
    """alone 是只取到一家时那一家的名字；other 是对不上的另一家的行情。"""
    stop = words.price(at.stop)
    head = f"{holding.name} {holding.symbol} "
    if quote.price <= at.stop + 1e-9:
        seen = "开盘价" if quote.ts.time() < OPEN else "现价"
        gap = "正好碰到" if abs(quote.price - at.stop) < 0.005 else f"低 {words.pct(1 - quote.price / at.stop)}"
        head += (f"{seen} {words.price(quote.price)}，计划止损价 {stop}，{gap}；"
                 f"今天最低 {words.price(quote.low)}，")
    else:
        head += (f"今天最低 {words.price(quote.low)}，碰过计划止损价 {stop}；"
                 f"现价 {words.price(quote.price)} 已经回到上方，")
    parts = [head + f"行情时间 {quote.ts:%H:%M:%S}。", f"收盘仍低于 {stop} 才算跌破。"]
    if quote.limit_down is not None and quote.price <= quote.limit_down + 1e-9:
        parts.append("已跌停，可能卖不出。")
    if holding.all_today:
        parts.append("今天买入，明天才能卖。")
    elif at.today:
        parts.append("这是今天买入那部分的止损价，这部分明天才能卖。")
    elif holding.bought_today:
        parts.append("其中今天买入的部分明天才能卖。")
    if at.was is not None:
        parts.append(f"今天除权，止损价按比例折算过，原来是 {words.price(at.was)}。")
    elif at.unchecked:
        parts.append("本地行情没更新到上一个交易日，没法核对今天有没有除权。")
    if alone:
        parts.append(f"只取到{alone}一家的行情，没能和第二家核对。")
    elif other is not None:
        seen = f"现价 {words.price(other.price)}" if at.today else f"今天最低 {words.price(other.low)}"
        parts.append(f"两家行情对不上：另一家{seen}。")
    return "".join(parts)


def close_line(holding: Holding, at: Level, quote: StockQuote, sent: bool) -> str | None:
    """跌破的、盘中碰过又收回的各一句；其余的不单独说。sent 是盘中报没报过。"""
    name = f"{holding.name} {holding.symbol}"
    whose = "今天买入那部分的" if at.today and not holding.all_today else ""
    stop = f"{whose}计划止损价 {words.price(at.stop)}"
    close = words.price(quote.price)
    if below(quote, at.stop):
        return f"止损：{name} 收 {close}，跌破{stop}。"
    if sent:
        return f"止损：{name} 盘中碰过{stop}，收 {close}，没有跌破。"
    if hit(quote, at) and not at.today:
        # 行情断着、程序没在跑的那段时间里碰过的，盘中没报过；收盘行情里的最低价看得出来。
        return (f"止损：{name} 今天最低 {words.price(quote.low)}，碰过{stop}，盘中没报；"
                f"收 {close}，没有跌破。")
    return None
