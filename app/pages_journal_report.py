from __future__ import annotations

from collections import Counter

import streamlit as st

import chart_link
import guide
import journal_ui
import pool
import stops_ui
import theme
import ui
from quant import market
from quant.journal import analytics, pnl, store
from quant.report import charts, minicharts


def page_journal_report() -> None:
    ui.page_head("持仓与盈亏")
    try:
        trades = store.load_trades(ui.JOURNAL_PATH)
    except RuntimeError as e:
        st.error(str(e))
        return

    report = pnl.compute_pnl(trades)
    held = stops_ui.holdings(report.positions)
    ui.notice_card([*stops_ui.notice_rows(held, behind=guide.JOURNAL_PRICES_BEHIND),
                    *_ledger_problems(report)])
    _positions_section(held)
    _dashboard_section(report, trades, held)
    matches_tab, source_tab = st.tabs(["平仓明细", "来源对比"])
    with matches_tab:
        _matches_section(report)
    with source_tab:
        _by_source_section(report)


def _ledger_problems(report: pnl.PnlReport) -> list[ui.NoticeRow]:
    found: dict[tuple[str, bool], Counter] = {}
    for issue in report.inconsistencies:
        missed_buy = issue.code in (pnl.OVERSELL, pnl.ADJUST_WITHOUT_POSITION)
        found.setdefault((issue.symbol, missed_buy), Counter())[issue.message] += 1
    rows = []
    for (symbol, missed_buy), counts in found.items():
        lines = [message if n == 1 else guide.JOURNAL_SAME_PROBLEM.format(message=message, n=n)
                 for message, n in counts.items()]
        why, label = ((journal_ui.MISSED_BUY, guide.JOURNAL_MISSED_LINK) if missed_buy
                      else (journal_ui.LOOK_UP, guide.JOURNAL_LOOK_UP_LINK))
        rows.append(("".join(theme.notice(line) for line in lines),
                     *stops_ui.ledger_link(why, symbol, label)))
    return rows


def _pool_notice(held: list[stops_ui.Holding]) -> bool:
    try:
        in_pool = set(pool.current(ui.CONFIG_PATH))
    except pool.CONFIG_ERRORS:
        return False
    outside = [h.label for h in held if h.symbol not in in_pool]
    if not outside:
        return False
    ui.notice_row(theme.notice(guide.JOURNAL_OUTSIDE_POOL.format(names=journal_ui.joined(outside)),
                               help=guide.JOURNAL_OUTSIDE_POOL_HELP),
                  page="universe", label=guide.JOURNAL_OUTSIDE_POOL_LINK, icon=":material/list:")
    return True


def _price_day_pill(held: list[stops_ui.Holding]) -> str:
    days = {h.quote.day for h in held if h.quote.day}
    if not days:
        return ""
    text = guide.JOURNAL_PRICES_ASOF if len(days) == 1 else guide.JOURNAL_PRICES_ASOF_MIXED
    return theme.pill(text.format(day=max(days)), "idle")


def _dashboard_section(report: pnl.PnlReport, trades, held: list[stops_ui.Holding]) -> None:
    st.html(theme.section("仪表盘", help=guide.JOURNAL_PNL_HINT, help_wide=True))
    prices = {h.symbol: h.quote.price for h in held}
    metrics, unpriced = journal_ui.dashboard_metrics(report.summary,
                                                     report.positions, prices)
    for start in (0, 3):
        for col, (label, text, color) in zip(st.columns(3), metrics[start:start + 3]):
            col.html(theme.metric(label, text, color))
    if unpriced:
        st.caption(guide.JOURNAL_UNPRICED.format(n=unpriced))

    points = analytics.cumulative_realized(trades)
    rows = analytics.position_weights(report.positions, prices)
    if points:
        st.plotly_chart(charts.journal_cum_pnl_chart(points), width="stretch")
    if rows:
        _weights_block(rows)
    if not points:
        st.caption(guide.JOURNAL_NO_CURVE)


def _weights_block(rows: list[dict]) -> None:
    forms = guide.JOURNAL_WEIGHTS_FORMS
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        st.html(theme.subhead(guide.JOURNAL_WEIGHTS_TITLE, help=guide.JOURNAL_WEIGHTS_HELP))
        form = st.radio(guide.JOURNAL_WEIGHTS_FORM_LABEL, list(forms), format_func=forms.get,
                        horizontal=True, label_visibility="collapsed", width="content",
                        key=journal_ui.WEIGHTS_FORM_KEY, persist_state="session")
    if form == "donut":
        ramp = theme.PRIMARY_RAMP
        slices = analytics.fold_weights(rows, journal_ui.WEIGHTS_DONUT_KEEP)
        steps = journal_ui.weight_steps(slices, len(ramp))
        uri = minicharts.donut([(s["weight"], theme.MUTED if step is None else ramp[step])
                                for s, step in zip(slices, steps)])
        st.html(theme.weight_donut(uri, [(step, *_weight_texts(s)) for s, step in zip(slices, steps)]))
    else:
        lines = []
        for row in rows:
            name, pct, value, flag = _weight_texts(row)
            lines.append((name, row["weight"], pct, value, flag))
        st.html(theme.weight_bars(lines))


def _weight_texts(row: dict) -> tuple[str, str, str, str]:
    if row.get("others"):
        name = guide.JOURNAL_WEIGHTS_OTHERS.format(n=row["others"])
    else:
        name = f"{row['symbol']} {row['name']}".strip()
    flag = guide.JOURNAL_WEIGHTS_BY_COST if row["by_cost"] else ""
    return name, f"{row['weight']:.1%}", f"{row['value']:,.0f} 元", flag


def _positions_section(held: list[stops_ui.Holding]) -> None:
    st.html(theme.section("当前持仓", _price_day_pill(held)))
    if _pool_notice(held):
        ui.toolbar_room()
    table = chart_link.table(journal_ui.positions_table(held, market.now().date()), after=journal_ui.DAYS_COLUMN)
    ui.data_table(table,
                  {**journal_ui.positions_columns(table),
                   journal_ui.STOP_COLUMN: stops_ui.stop_column(held),
                   chart_link.COLUMN: chart_link.column([h.symbol for h in held],
                                                        chart_link.POSITIONS_CLICK_KEY)},
                  "当前没有持仓（还没记过买入，或者都已经卖光了）。", styler=stops_ui.paint(table))


def _matches_section(report: pnl.PnlReport) -> None:
    table = journal_ui.matches_table(report.matches)
    ui.data_table(table, journal_ui.matches_columns(table),
                  "还没有已平仓的交易。", help=guide.TABLE_HINTS["closings"],
                  color_columns=("盈亏",))


def _by_source_section(report: pnl.PnlReport) -> None:
    if report.by_source:
        notes = {source: journal_ui.source_win_note(s) for source, s in report.by_source.items()}
        st.plotly_chart(charts.source_compare_chart(report.by_source, journal_ui.SOURCE_LABELS, notes),
                        width="stretch")
    ui.data_table(journal_ui.by_source_table(report.by_source),
                  journal_ui.by_source_columns(),
                  "还没有已平仓的交易，暂时无从对比。", help=guide.TABLE_HINTS["by_source"])
