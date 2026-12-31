from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import streamlit as st

import chart_link
import guide
import journal_ui
import pages_signals
import stops_ui
import theme
import ui
from quant import market
from quant.journal import pnl, store
from quant.market import lag
from quant.market.session import Calendar
from quant.signal import latest

NAMES_SHOWN = 3
HOLDINGS_SHOWN = 5
HOLDINGS_COLUMNS = [journal_ui.NAME_COLUMN, journal_ui.PRICE_COLUMN, journal_ui.CHANGE_COLUMN,
                    journal_ui.GAIN_COLUMN, journal_ui.ROOM_COLUMN]


@dataclass(frozen=True)
class Ledger:
    report: pnl.PnlReport
    held: list[stops_ui.Holding]
    empty: bool


@dataclass(frozen=True)
class Row:
    title: str
    facts: Sequence[theme.Fact]
    link: ui.PageLink
    asof: str = ""
    pill: str = ""
    stale: bool = False


def load_ledger() -> Ledger | None:
    try:
        trades = store.load_trades(ui.JOURNAL_PATH)
    except RuntimeError:
        return None
    report = pnl.compute_pnl(trades)
    return Ledger(report, stops_ui.holdings(report.positions), trades.empty)


def holding_notices(ledger: Ledger | None) -> None:
    if ledger is None:
        ui.notice_card([(theme.notice(guide.STOP_LEDGER_UNREADABLE), "positions",
                         guide.STOP_LEDGER_LINK, ":material/account_balance_wallet:")])
        return
    held = [h for h in ledger.held if h.stop]
    ui.notice_card(stops_ui.notice_rows(held, behind=guide.STOP_PRICES_BEHIND))


def section(ledger: Ledger | None, calendar: Calendar | None) -> None:
    signals = latest.signal_file(ui.OUTPUT / "signals")
    scan = ui.latest_scan()
    if signals is None and scan is None and (ledger is None or ledger.empty):
        return
    rows = [_holdings_row(ledger, calendar), _signals_row(signals, ledger, calendar),
            _scan_row(scan, calendar)]
    st.html(theme.section(guide.HOME_MINE_TITLE))
    if ledger is not None and any(h.quote.day for h in ledger.held):
        _holdings_table(ledger.held, stale=rows[0].stale)
    with st.container(gap="xsmall"):
        for row in rows:
            ui.notice_row(theme.fact_row(row.title, row.facts, asof=row.asof, pill_html=row.pill,
                                         stale=row.stale), *row.link)


def _holdings_table(held: Sequence[stops_ui.Holding], *, stale: bool) -> None:
    table = journal_ui.positions_table(held[:HOLDINGS_SHOWN], market.now().date())[HOLDINGS_COLUMNS]
    table = chart_link.table(table, after=HOLDINGS_COLUMNS[-1])
    # 看图那一列给全部持仓，不止列出来的几只：点过去之后“下一只”要翻得到其余的。
    ui.data_table(table, {**journal_ui.positions_columns(),
                          chart_link.COLUMN: chart_link.column([h.symbol for h in held],
                                                               chart_link.POSITIONS_CLICK_KEY)}, "",
                  styler=stops_ui.paint(table, directions=not stale))


def lag_pill(late: lag.Lag, wrap: str = "{lag}") -> str:
    if not (text := ui.lag_text(late)):
        return ""
    text = wrap.format(lag=text)
    return theme.stale_pill(text) if late.old else theme.pill(text, "idle")


def measure(day: date, calendar: Calendar | None) -> lag.Lag:
    return lag.measure(day, market.now(), calendar, market.BREADTH_READY)


def _holdings_row(ledger: Ledger | None, calendar: Calendar | None) -> Row:
    title = guide.HOME_MINE_HOLDINGS
    to_report = ("positions", guide.HOME_MINE_HOLDINGS_LINK, ":material/account_balance_wallet:")
    if ledger is None:
        return Row(title, [("", guide.HOME_MINE_LEDGER_UNREADABLE, None)],
                   ("positions", guide.STOP_LEDGER_LINK, ":material/account_balance_wallet:"))
    if ledger.empty:
        return Row(title, [("", guide.HOME_MINE_NO_TRADES, None)],
                   ("journal", guide.HOME_MINE_RECORD_LINK, ":material/edit_note:"))
    held = ledger.held
    if not held:
        return Row(title, [("", guide.HOME_MINE_NO_HOLDINGS, None)], to_report)

    count = guide.HOME_MINE_COUNT if len(held) <= HOLDINGS_SHOWN else guide.HOME_MINE_COUNT_CUT
    count = ("", count.format(n=len(held), shown=HOLDINGS_SHOWN), None)
    metrics, unpriced = journal_ui.dashboard_metrics(
        ledger.report.summary, ledger.report.positions, {h.symbol: h.quote.price for h in held})
    if unpriced == len(held):
        return Row(title, [count, ("", guide.HOME_MINE_NO_PRICES, None)], to_report)
    shown = {label: (text, color) for label, text, color in metrics}
    facts = [count] + [(name, *shown[label]) for name, label in guide.HOME_MINE_METRICS]
    if unpriced:
        facts.append(("", guide.HOME_MINE_UNPRICED.format(n=unpriced), None))

    days = {h.quote.day for h in held if h.quote.day}
    asof = guide.JOURNAL_PRICES_ASOF if len(days) == 1 else guide.JOURNAL_PRICES_ASOF_MIXED
    pill, stale = _prices_lag([measure(h.quote.updated, calendar) for h in held if h.quote.updated])
    return Row(title, facts, to_report, asof.format(day=max(days)), pill, stale)


def _prices_lag(lags: Sequence[lag.Lag]) -> tuple[str, bool]:
    late = [x for x in lags if x.old]
    if not late:
        return lag_pill(max(lags, key=lambda x: x.days)), False
    worst = max(late, key=lambda x: x.days)
    wrap = "{lag}" if len({x.days for x in late}) == 1 else guide.HOME_LAG_MOST
    if len(late) < len(lags):
        wrap = guide.HOME_LAG_SOME.format(n=len(late), lag=wrap)
    return lag_pill(worst, wrap), len(late) == len(lags)


def _signals_row(path, ledger: Ledger | None, calendar: Calendar | None) -> Row:
    title = guide.HOME_MINE_SIGNALS
    if path is None:
        return Row(title, [("", guide.HOME_MINE_NO_RESULT, None)],
                   ("console", guide.HOME_MINE_RUN_LINK, ":material/play_circle:"))
    link = ("signals", guide.HOME_MINE_SIGNALS_LINK, ":material/notifications:",
            pages_signals.link(pages_signals.TRACK))
    try:
        found = latest.read_signals(path)
    except latest.Unreadable:
        return Row(title, [("", guide.HOME_MINE_UNREADABLE, None)], link, asof=path.stem)
    if not found.buys and not found.sells:
        facts = [("", guide.HOME_MINE_NO_SIGNALS, None)]
    else:
        names = ui.symbol_names()
        if ledger is not None:
            names = {p.symbol: p.name for p in ledger.report.positions if p.name} | names
        facts = [(label.format(n=len(symbols)), _names(symbols, names), None)
                 for label, symbols in ((guide.HOME_MINE_BUYS, found.buys),
                                        (guide.HOME_MINE_SELLS, found.sells)) if symbols]
    late = measure(found.day, calendar)
    return Row(title, facts, link, f"{found.day}", lag_pill(late), late.old)


def _names(symbols: Sequence[str], names: dict[str, str]) -> str:
    text = "、".join(str(names.get(s) or s) for s in symbols[:NAMES_SHOWN])
    return text if len(symbols) <= NAMES_SHOWN else guide.HOME_MINE_AND_MORE.format(names=text)


def _scan_row(path, calendar: Calendar | None) -> Row:
    title = guide.HOME_MINE_SCAN
    if path is None:
        return Row(title, [("", guide.HOME_MINE_NO_RESULT, None)],
                   ("console", guide.HOME_MINE_RUN_LINK, ":material/play_circle:"))
    link = ("signals", guide.HOME_MINE_SCAN_LINK, ":material/radar:", pages_signals.link(pages_signals.SCAN))
    try:
        found = latest.read_scan(path)
    except latest.Unreadable:
        return Row(title, [("", guide.HOME_MINE_UNREADABLE, None)], link, asof=path.stem[:10])
    late = measure(found.day, calendar)
    count = (guide.HOME_MINE_FOUND.format(n=len(found.symbols)) if found.symbols
             else guide.HOME_MINE_NO_SIGNALS)
    return Row(title, [("", count, None), (found.scope, "", None)], link, f"{found.day}",
               lag_pill(late), late.old)
