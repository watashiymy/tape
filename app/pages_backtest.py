from __future__ import annotations

from pathlib import Path

import streamlit as st

import backtest_compare
import backtest_form
import backtest_runs
import chart_link
import guide
import theme
import ui
from quant.report import charts, fmt
from quant.report.metrics import yearly_returns


def page_backtest() -> None:
    ui.page_head("回测报告")
    ui.control_bar("backtest")
    backtest_form.render()
    runs = ui.list_runs()
    if not runs:
        st.info(guide.EMPTY_STATES["backtest"])
        return
    loaded = []
    for path in backtest_runs.pick(runs):
        try:
            loaded.append(backtest_runs.load(path))
        except (ValueError, KeyError, OSError):
            st.error(f"这次回测（{fmt.run_label(path.name)}）的结果不完整，多半是中途被打断。"
                     f"重跑一次回测即可；若它一直出现，删掉结果目录 `{path.name}`。")
            return
    if len(loaded) == 2:
        backtest_compare.render(loaded, runs)
    else:
        _report(loaded[0], runs)


def _report(run: backtest_runs.Run, runs: list[Path]) -> None:
    given = backtest_form.same_again(run.path)
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="bottom"):
        st.html(theme.section(fmt.run_strategy(run.path.name), note=fmt.run_time(run.path.name)))
        clicked = backtest_form.again_button(given)
    if clicked:
        ui.start_job("backtest", given)
    has_benchmarks = "benchmarks" in run.metrics
    _setup_lines(run, runs)
    ui.metric_grid(run.metrics)
    if not has_benchmarks:
        st.caption(guide.RUNS_NO_BENCHMARKS + (guide.RUNS_NO_BENCHMARKS_AGAIN if given else ""))
    if run.equity is None:
        # 净值表没有了，只能嵌当时存下的那张图。不能换成 st.html：它默认忽略 JavaScript，图会是一片空白。
        # 较早的回测存下的那张图是 600 高，照新图的高度留就会空出一截。
        st.iframe(run.path / "report.html", height=charts.EQUITY_HEIGHT + 20 if has_benchmarks else 650)
    else:
        st.plotly_chart(charts.equity_chart(run.equity, run.lines), width="stretch",
                        config={"displayModeBar": False, "displaylogo": False})
        st.html(theme.section("分年度收益", help=guide.TABLE_HINTS["yearly"]))
        ui.data_table(fmt.yearly_display(yearly_returns(run.equity, run.hold), run.period),
                      fmt.yearly_column_config(), guide.YEARLY_EMPTY,
                      color_columns=("strategy", "benchmark", "excess"), height="content")
    st.html(theme.section("交易明细", help=guide.TABLE_HINTS["trades"]))
    names = ui.symbol_names()
    shown = fmt.trades_display(run.trips, names)
    ui.data_table(chart_link.table(shown),
                  {**fmt.trades_column_config(),
                   chart_link.COLUMN: chart_link.column(tuple(shown["symbol"]), chart_link.TRADES_CLICK_KEY,
                                                        days=tuple(shown["buy_date"]), run=run.path.name)},
                  "本次回测没有任何成交", color_columns=("pnl", "return"))
    if run.skipped is not None:
        st.html(theme.section("被跳过的订单", help=guide.TABLE_HINTS["skipped"]))
        ui.data_table(fmt.with_names(run.skipped, names), fmt.skipped_column_config(), "无被跳过的订单")


def _setup_lines(run: backtest_runs.Run, runs: list[Path]) -> None:
    lines = ""
    if snap := ui.run_snapshot(run.path):
        groups = fmt.pool_groups(ui.run_snapshot(r) for r in reversed(runs))
        names = ui.symbol_names()
        stocks = "、".join(fmt.symbol_label(s, names.get(s)) for s in ui.run_symbols(run.path))
        lines = (theme.task_meta("", "股票", f"{fmt.run_pool_text(snap, groups)}：{stocks}")
                 + theme.task_meta("", "参数", "；".join((
                     fmt.run_params_text(run.path.name, snap),
                     f"趋势过滤 {fmt.run_overlay_text(snap, 'trend_filter')}",
                     f"ATR 止损 {fmt.run_overlay_text(snap, 'atr_stop')}"))))
    # 较早的回测可能一项都没存，st.html 收到空字符串会报错。
    if lines := lines + theme.task_meta("", "区间", " 至 ".join(run.period)):
        st.html(lines)
