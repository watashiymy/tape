from __future__ import annotations

from pathlib import Path

import streamlit as st

import guide
import theme
import ui
from backtest_runs import Run
from quant.report import charts, fmt
from quant.report.metrics import period_metrics, window, yearly_returns

MARKS = ("甲", "乙")
_MAX_NAMES = 8


def render(pair: list[Run], runs: list[Path]) -> None:
    if any(run.equity is None for run in pair):
        st.html(theme.section(guide.COMPARE_TITLE))
        st.info(guide.COMPARE_NO_EQUITY)
        return
    first, last = max(run.period[0] for run in pair), min(run.period[1] for run in pair)
    together = first < last
    help = guide.COMPARE_HELP + (f"\n\n{guide.COMPARE_GAP_HELP}" if together else "")
    st.html(theme.section(guide.COMPARE_TITLE, help=help, help_wide=True))
    curves = [window(run.equity, first, last) if together else run.equity for run in pair]
    st.html(_who(pair, runs) + _stocks(pair) + _span(pair, first, last))
    st.html(_metrics_table([period_metrics(curve, run.trips) for curve, run in zip(curves, pair)], together))
    names = [f"{mark} {fmt.run_strategy(run.path.name)}" for mark, run in zip(MARKS, pair)]
    st.plotly_chart(charts.compare_chart(list(zip(names, curves))), width="stretch",
                    config={"displayModeBar": False, "displaylogo": False})
    if together:
        _yearly(curves, (first, last))


def _who(pair: list[Run], runs: list[Path]) -> str:
    groups = fmt.pool_groups(ui.run_snapshot(run) for run in reversed(runs))
    parts = [fmt.run_title_parts(run.path.name, ui.run_snapshot(run.path), groups) for run in pair]
    same = [a == b for a, b in zip(*parts)]
    return "".join(theme.pair_line(mark, color, [p for p in zip(side, same) if p[0] != fmt.MISSING])
                   for mark, color, side in zip(MARKS, charts.COMPARE_COLORS, parts))


def _stocks(pair: list[Run]) -> str:
    a, b = (set(ui.run_symbols(run.path)) for run in pair)
    if not a or not b:
        return theme.notice(guide.COMPARE_STOCKS_UNKNOWN)
    if a == b:
        return theme.task_meta("", "股票", guide.COMPARE_STOCKS_SAME.format(n=len(a)))
    names = ui.symbol_names()

    def listed(symbols: set[str]) -> str:
        shown = [fmt.symbol_label(s, names.get(s)) for s in sorted(symbols)[:_MAX_NAMES]]
        return "、".join(shown) + (f" 等 {len(symbols)} 只" if len(symbols) > _MAX_NAMES else "")

    only = [guide.COMPARE_ONLY.format(mark=mark, names=listed(extra))
            for mark, extra in zip(MARKS, (a - b, b - a)) if extra]
    return theme.notice(guide.COMPARE_STOCKS_DIFFER + "；".join(only) + "。")


def _span(pair: list[Run], first: str, last: str) -> str:
    own = [" 至 ".join(run.period) for run in pair]
    if own[0] == own[1]:
        return theme.task_meta("", "区间", own[0])
    if first < last:
        return theme.notice(guide.COMPARE_SPAN_DIFFER.format(first=first, last=last), plain=True)
    return theme.notice(guide.COMPARE_SPAN_APART.format(a=own[0], b=own[1]))


def _metrics_table(sides: list[dict], together: bool) -> str:
    # 两段没有重合时不列差：长短和行情都不一样，减出来的数没有意义。
    columns = 3 if together else 2
    rows = []
    for key, label in fmt.METRIC_LABELS.items():
        a, b = (side.get(key) for side in sides)
        cells = [(fmt.fmt_metric(key, a), None), (fmt.fmt_metric(key, b), None), fmt.metric_gap(key, a, b)]
        short = key == "cagr" and None in (a, b)
        rows.append((label, guide.RUNS_NO_CAGR if short else guide.METRIC_HELP.get(key, ""), cells[:columns]))
    return theme.compare_table((*MARKS, guide.COMPARE_GAP)[:columns], rows)


def _yearly(curves: list, period: tuple[str, str]) -> None:
    a, b = (yearly_returns(curve)[["year", "strategy"]] for curve in curves)
    table = a.merge(b, on="year", how="outer", suffixes=("_a", "_b"))
    st.html(theme.section("分年度收益"))
    ui.data_table(fmt.yearly_display(table, period, ("gap", "strategy_b", "strategy_a")),
                  fmt.yearly_column_config({"strategy_a": MARKS[0], "strategy_b": MARKS[1],
                                            "gap": guide.COMPARE_GAP}),
                  guide.YEARLY_EMPTY, color_columns=("strategy_a", "strategy_b", "gap"), height="content")
