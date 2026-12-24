from __future__ import annotations

from collections import Counter

import streamlit as st

import guide
import journal_ui
import pool
import theme
import ui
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
    _ledger_notices(report)
    _dashboard_section(report, trades)
    positions_tab, matches_tab, source_tab = st.tabs(["当前持仓", "平仓明细", "来源对比"])
    with positions_tab:
        _positions_section(report)
    with matches_tab:
        _matches_section(report)
    with source_tab:
        _by_source_section(report)


def _ledger_notices(report: pnl.PnlReport) -> None:
    counts = Counter(i.message for i in report.inconsistencies)
    if not counts:
        return
    lines = [message if n == 1 else guide.JOURNAL_SAME_PROBLEM.format(message=message, n=n)
             for message, n in counts.items()]
    with st.container(border=True):
        _notice_row("".join(theme.notice(line) for line in lines), page="journal",
                    label=guide.JOURNAL_FIX_LINK, icon=":material/edit_note:")


def _pool_notice(report: pnl.PnlReport) -> bool:
    try:
        in_pool = set(pool.current(ui.CONFIG_PATH))
    except pool.CONFIG_ERRORS:
        return False
    # 股数要判：pnl 为了挂告警会留一行 0 股的持仓。
    outside = [f"{p.name}（{p.symbol}）" if p.name else p.symbol
               for p in report.positions if p.shares > 0 and p.symbol not in in_pool]
    if not outside:
        return False
    names = "、".join(outside)
    if not names.endswith("）"):
        names += " "
    _notice_row(theme.notice(guide.JOURNAL_OUTSIDE_POOL.format(names=names),
                             help=guide.JOURNAL_OUTSIDE_POOL_HELP),
                page="universe", label=guide.JOURNAL_OUTSIDE_POOL_LINK, icon=":material/list:")
    return True


def _notice_row(html: str, *, page: str, label: str, icon: str) -> None:
    body, action = st.columns([4, 1], vertical_alignment="center")
    body.html(html)
    with action.container(horizontal=True, horizontal_alignment="right"):
        st.page_link(ui.page_ref(page), label=label, icon=icon)


def _dashboard_section(report: pnl.PnlReport, trades) -> None:
    st.html(theme.section("仪表盘", help=guide.JOURNAL_PNL_HINT, help_wide=True))
    prices = {p.symbol: journal_ui.latest_price(p.symbol, ui.CACHE_DIR)
              for p in report.positions}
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


def _positions_section(report: pnl.PnlReport) -> None:
    if _pool_notice(report):
        ui.toolbar_room()
    ui.data_table(journal_ui.positions_table(report.positions, ui.CACHE_DIR),
                  journal_ui.positions_columns(),
                  "当前没有持仓（还没记过买入，或者都已经卖光了）。")


def _matches_section(report: pnl.PnlReport) -> None:
    ui.data_table(journal_ui.matches_table(report.matches),
                  journal_ui.matches_columns(),
                  "还没有已平仓的交易。", help=guide.TABLE_HINTS["closings"],
                  color_columns=("盈亏",))


def _by_source_section(report: pnl.PnlReport) -> None:
    if report.by_source:
        st.plotly_chart(charts.source_compare_chart(report.by_source,
                                                    journal_ui.SOURCE_LABELS),
                        width="stretch")
    ui.data_table(journal_ui.by_source_table(report.by_source),
                  journal_ui.by_source_columns(),
                  "还没有已平仓的交易，暂时无从对比。", help=guide.TABLE_HINTS["by_source"])
