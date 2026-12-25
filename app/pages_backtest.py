from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st

import backtest_form
import chart_link
import guide
import theme
import ui
from quant.report import charts, fmt


def page_backtest() -> None:
    ui.page_head("回测报告")
    ui.control_bar("backtest")
    backtest_form.render()
    runs = ui.list_runs()
    if not runs:
        st.info(guide.EMPTY_STATES["backtest"])
        return
    with st.expander(f"全部 {len(runs)} 次回测一览", expanded=False):
        ui.data_table(ui.runs_overview(runs), {}, "无", help=guide.TABLE_HINTS["runs"],
                      height="content" if len(runs) <= 15 else ui.SCAN_TABLE_HEIGHT)
    titles = ui.run_titles(runs)
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="bottom"):
        run = st.selectbox("选择回测", runs, format_func=titles.__getitem__)
        given = backtest_form.same_again(run)
        clicked = backtest_form.again_button(given)
    if clicked:
        ui.start_job("backtest", given)
    try:
        metrics = json.loads((run / "metrics.json").read_text(encoding="utf-8"))
        trades = pd.read_csv(run / "trades.csv", dtype={"symbol": str})
        skipped_path = run / "skipped.csv"
        skipped = (pd.read_csv(skipped_path, dtype={"symbol": str})
                   if skipped_path.exists() else None)
    except (ValueError, OSError):
        st.error(f"这次回测（{fmt.run_label(run.name)}）的结果不完整，多半是中途被打断。"
                 f"重跑一次回测即可；若它一直出现，删掉结果目录 `{run.name}`。")
        return
    has_benchmarks = "benchmarks" in metrics
    _setup_lines(run, runs, metrics)
    ui.metric_grid(metrics)
    if not has_benchmarks:
        st.caption(guide.RUNS_NO_BENCHMARKS + (guide.RUNS_NO_BENCHMARKS_AGAIN if given else ""))
    # 不能换成 st.html：它默认忽略 JavaScript，plotly 报告会是一片空白。
    # 较早的回测存下的那张图是 600 高，照新图的高度留就会空出一截。
    st.iframe(run / "report.html", height=charts.EQUITY_HEIGHT + 20 if has_benchmarks else 650)
    st.html(theme.section("交易明细", help=guide.TABLE_HINTS["trades"]))
    names = ui.symbol_names()
    shown = fmt.trades_display(trades, names)
    ui.data_table(chart_link.table(shown),
                  {**fmt.trades_column_config(),
                   chart_link.COLUMN: chart_link.column(tuple(shown["symbol"]), chart_link.TRADES_CLICK_KEY,
                                                        days=tuple(shown.get("date", ())), run=run.name)},
                  "本次回测没有任何成交")
    if skipped is not None:
        st.html(theme.section("被跳过的订单", help=guide.TABLE_HINTS["skipped"]))
        ui.data_table(fmt.with_names(skipped, names), fmt.skipped_column_config(), "无被跳过的订单")


def _setup_lines(run: Path, runs: list[Path], metrics: dict) -> None:
    snap = ui.run_snapshot(run)
    if not snap:
        return
    groups = fmt.pool_groups(ui.run_snapshot(r) for r in reversed(runs))
    names = ui.symbol_names()
    stocks = "、".join(fmt.symbol_label(s, names.get(s)) for s in ui.run_symbols(run))
    st.html(theme.subhead(guide.RUNS_SETUP_TITLE, help=guide.RUNS_SETUP_HELP)
            + theme.task_meta("", "股票", f"{fmt.run_pool_text(snap, groups)}：{stocks}")
            + theme.task_meta("", "参数", "；".join((
                fmt.run_params_text(run.name, snap),
                f"趋势过滤 {fmt.run_overlay_text(snap, 'trend_filter')}",
                f"ATR 止损 {fmt.run_overlay_text(snap, 'atr_stop')}")))
            + theme.task_meta("", "区间", " 至 ".join(metrics.get("period") or ())))
