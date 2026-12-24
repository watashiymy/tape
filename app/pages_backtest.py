from __future__ import annotations

import json

import pandas as pd
import streamlit as st

import guide
import kline_view
import theme
import ui
from quant.backtest.portfolio import Trade
from quant.data.cache import BarCache
from quant.data.pipeline import prepare_bars
from quant.report import charts, fmt, palette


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


def page_kline() -> None:
    ui.page_head("个股K线")
    ui.control_bar("backtest")
    runs = ui.list_runs()
    if not runs:
        st.info(guide.EMPTY_STATES["backtest"])
        return
    run = st.selectbox("选择回测", runs, format_func=lambda p: fmt.run_label(p.name))
    try:
        trades_df = pd.read_csv(run / "trades.csv", dtype={"symbol": str})
    except (ValueError, OSError):
        st.error(f"这次回测（{fmt.run_label(run.name)}）的成交记录读不出来，多半是中途被打断。"
                 f"重跑一次回测即可；若它一直出现，删掉结果目录 `{run.name}`。")
        return
    symbols = ui.run_symbols(run)
    if not symbols:
        st.warning(f"这次回测（{fmt.run_label(run.name)}）里读不出标的清单，重跑一次回测即可。")
        return
    names = ui.symbol_names()
    pick, period, span_col = st.columns([2.5, 2.05, 2.45], vertical_alignment="bottom")
    with pick:
        sym = st.selectbox("选择标的", symbols,
                           format_func=lambda s: fmt.symbol_label(s, names.get(s)))
    with period:
        freq = st.radio("周期", list(charts.KLINE_FREQS), horizontal=True, key="kline_freq",
                        format_func=lambda k: charts.KLINE_FREQS[k][0])
    with span_col:
        span = st.radio("显示最近", list(charts.KLINE_SPANS), horizontal=True, key="kline_span",
                        format_func=lambda k: charts.KLINE_SPANS[k][0])
    rows = trades_df[trades_df["symbol"].astype(str).str.zfill(6) == sym]
    _symbol_summary(rows)
    raw = BarCache(ui.CACHE_DIR).load(sym)
    if raw is None:
        st.error(f"本地还没有 {sym} 的行情数据；跑一次回测或信号跟踪就有了。")
        return
    df, _ = prepare_bars(raw)
    sym_trades = [
        Trade(r.symbol, r.action, pd.Timestamp(r.date), r.price, r.shares, r.commission)
        for r in rows.itertuples()
    ]
    kline_view.render(charts.kline_chart(df, sym_trades, sym, freq=freq, span=span),
                      config=charts.KLINE_CONFIG, bg=palette.SURFACE)


def _symbol_summary(rows: pd.DataFrame) -> None:
    s = fmt.symbol_trade_summary(rows)
    cards = (("成交笔数", str(s["n_trades"]), None),
             ("买入笔数", str(s["n_buy"]), None),
             ("卖出笔数", str(s["n_sell"]), None),
             ("已平仓盈亏", fmt.fmt_amount(s["pnl"]), fmt.signed_color(s["pnl"])))
    for col, (label, value, color) in zip(st.columns(len(cards)), cards):
        col.html(theme.metric(label, value, color))
