from __future__ import annotations

from datetime import date, datetime, time

from quant.market.session import CLOSE, CLOSE_CUTOFF
from quant.market.sources import DailyBar
from quant.report.fmt import cn_month_day

CONSISTENCY_TOLERANCE_WAN = 1.0  # 行情里的成交额截断成整数，K 线里的带两位小数，不能直接比相等


def previous_day(sh: list[DailyBar], sz: list[DailyBar], trade_date: date) -> DailyBar | None:
    prev_sh = [b for b in sh if b.day < trade_date]
    prev_sz = [b for b in sz if b.day < trade_date]
    if not prev_sh or not prev_sz or prev_sh[-1].day != prev_sz[-1].day:
        return None
    return DailyBar(prev_sh[-1].day, prev_sh[-1].amount_wan + prev_sz[-1].amount_wan)


def consistent(sh: list[DailyBar], sz: list[DailyBar], trade_date: date,
               quote_sh_wan: float, quote_sz_wan: float) -> bool | None:
    """trade_date 那根 K 线还没有时返回 None，表示没法检查。"""
    bar_sh = next((b for b in sh if b.day == trade_date), None)
    bar_sz = next((b for b in sz if b.day == trade_date), None)
    if bar_sh is None or bar_sz is None:
        return None
    return (abs(bar_sh.amount_wan - quote_sh_wan) < CONSISTENCY_TOLERANCE_WAN
            and abs(bar_sz.amount_wan - quote_sz_wan) < CONSISTENCY_TOLERANCE_WAN)


def settled(now: datetime, trade_date: date, today: date) -> bool:
    if trade_date < today:
        return True
    return now.time() >= CLOSE_CUTOFF


def _wan_yi(amount_wan: float) -> str:
    return f"{amount_wan / 1e8:.2f} 万亿"


def line(now: datetime, today: date, trade_date: date, current_wan: float, current_ts: time | None,
         prev: DailyBar | None, pct_ok: bool | None) -> str:
    intraday = trade_date == today and now.time() < CLOSE
    if intraday:
        head = f"两市成交额 {_wan_yi(current_wan)}"
        if current_ts is not None:
            head += f"（截至 {current_ts:%H:%M}）"
    else:
        head = f"两市成交额 {cn_month_day(trade_date)}全天 {_wan_yi(current_wan)}"
    if prev is None:
        return head
    text = f"{head} · {cn_month_day(prev.day)}全天 {_wan_yi(prev.amount_wan)}"
    # 盘中不给百分比：半天的成交额和全天比没有意义。
    if not intraday and pct_ok is True and prev.amount_wan > 0:
        pct = (current_wan / prev.amount_wan - 1) * 100
        text += f" · {pct:+.1f}%"
    return text
