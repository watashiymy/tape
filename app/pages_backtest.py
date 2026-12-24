from __future__ import annotations

import json

import pandas as pd
import streamlit as st

import guide
import theme
import ui
from quant.report import fmt


def page_backtest() -> None:
    ui.page_head("回测报告")
    ui.control_bar("backtest")
    runs = ui.list_runs()
    if not runs:
        st.info(guide.EMPTY_STATES["backtest"])
        return
    with st.expander(f"全部 {len(runs)} 次回测一览", expanded=False):
        ui.data_table(ui.runs_overview(runs), {}, "无", help=guide.TABLE_HINTS["runs"],
                      height=ui.SCAN_TABLE_HEIGHT)
    run = st.selectbox("选择回测", runs, format_func=lambda p: fmt.run_label(p.name))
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
    ui.metric_grid(metrics)
    # 不能换成 st.html：它默认忽略 JavaScript，plotly 报告会是一片空白。
    st.iframe(run / "report.html", height=650)
    st.html(theme.section("交易明细", help=guide.TABLE_HINTS["trades"]))
    ui.data_table(fmt.map_action_labels(trades), fmt.trades_column_config(),
                  "本次回测没有任何成交")
    if skipped is not None:
        st.html(theme.section("被跳过的订单", help=guide.TABLE_HINTS["skipped"]))
        ui.data_table(skipped, fmt.skipped_column_config(), "无被跳过的订单")
