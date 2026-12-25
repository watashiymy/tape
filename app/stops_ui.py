from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

import guide
import journal_ui
import theme
import ui
from quant import market
from quant.data.pipeline import LastClose, last_close
from quant.journal import pnl, stops, store
from quant.market import session
from quant.report import fmt

HOLDINGS_LINK = ("positions", guide.STOP_HOLDINGS_LINK, ":material/account_balance_wallet:")
UPDATE_LINK = ("signals", guide.PRICES_LINK, ":material/update:")


@dataclass(frozen=True)
class Holding:
    symbol: str
    label: str
    quote: LastClose
    stop: stops.StopCheck | None


def holdings(positions: Iterable[pnl.Position]) -> list[Holding]:
    out = []
    for position in positions:
        # 股数要判：pnl 为了挂告警会留一行 0 股的持仓。
        if position.shares <= 0:
            continue
        bars = journal_ui.bars(position.symbol, ui.CACHE_DIR)
        out.append(Holding(position.symbol, journal_ui.holding_label(position), last_close(bars),
                           stops.check(position, bars)))
    return out


def load() -> list[Holding]:
    """账本读不出来时抛 RuntimeError。"""
    return holdings(pnl.compute_pnl(store.load_trades(ui.JOURNAL_PATH)).positions)


def ledger_link(why: str, symbol: str, label: str = guide.JOURNAL_FIX_LINK) -> tuple:
    return "journal", label, ":material/edit_note:", journal_ui.link_params(why, symbol)


def notice_rows(held: Sequence[Holding], *, behind: str, record: bool = False) -> list[ui.NoticeRow]:
    """record：每只跌破的各占一行，各有一个「去记账」，点过去表单里已经填好那一只。"""
    rows = _breach_rows(held, record)
    if html := _behind(held, behind):
        rows.append((html, *UPDATE_LINK))
    return rows


def breach_rows() -> list[ui.NoticeRow]:
    try:
        return _breach_rows(load())
    except RuntimeError:
        return []  # 首页和「持仓与盈亏」页会说账本读不出来


def _breach_rows(held: Sequence[Holding], record: bool = False) -> list[ui.NoticeRow]:
    below = [h for h in held if h.stop and h.stop.days_below]
    if not record:
        html = _notices([_breach_line(h.label, h.stop) for h in below], guide.STOP_BREACH_HELP)
        return [(html, *HOLDINGS_LINK)] if html else []
    return [(theme.notice(_breach_line(h.label, h.stop),
                          help=guide.STOP_BREACH_HELP if h is below[-1] else ""),
             *ledger_link(journal_ui.FROM_STOP, h.symbol)) for h in below]


def _breach_line(label: str, check: stops.StopCheck) -> str:
    stop = journal_ui.exact(check.stop)
    if check.stop != check.planned:
        stop = guide.STOP_ADJUSTED.format(planned=journal_ui.exact(check.planned), stop=stop)
    run = (guide.STOP_FIRST_DAY if check.days_below == 1
           else guide.STOP_DAYS_BELOW.format(n=check.days_below))
    return guide.STOP_BREACH.format(name=journal_ui.joined([label]), day=_day(check.day),
                                    close=journal_ui.exact(check.close), stop=stop, run=run)


def _behind(held: Sequence[Holding], sentence: str) -> str:
    now, calendar = market.now(), ui.market_store().load_calendar()
    late: dict[date, list[str]] = {}
    for h in held:
        updated = h.quote.updated
        if updated and session.bars_behind(updated, now, calendar, market.BREADTH_READY):
            late.setdefault(updated, []).append(h.label)
    lines = []
    for day, labels in sorted(late.items()):
        names = guide.PRICES_ALL if len(labels) == len(held) else journal_ui.joined(labels)
        lines.append(sentence.format(names=names, day=_day(day)))
    if blank := [h.label for h in held if h.stop and h.quote.updated is None]:
        lines.append(guide.STOP_NO_PRICES.format(names=journal_ui.joined(blank)))
    return _notices(lines, guide.PRICES_HELP)


def _notices(lines: Sequence[str], help: str) -> str:
    if not lines:
        return ""
    return "".join(theme.notice(line) for line in lines[:-1]) + theme.notice(lines[-1], help=help)


def _day(day: date) -> str:
    text = fmt.cn_month_day(day)
    return text if day.year == market.now().year else f"{day.year} 年 {text}"
