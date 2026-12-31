"""日线研究工作台。打开时仅读本地文件，不启动下载、撮合或任务。"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

import mine_ui
import theme
import ui
from quant.report import minicharts, palette
from quant.research.markets import Asset, MarketStore
from quant.research.notebook import DATA_ERRORS, Notebook

_RANGES = {"3 个月": 3, "半年": 6, "1 年": 12, "全部": 0}


def _chart(df: pd.DataFrame, months: int) -> go.Figure:
    close = df.adj_close
    shown = df.loc[df.index[-1] - pd.DateOffset(months=months):] if months else df
    dates = shown.index
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=.055,
                        row_heights=[.79, .21])
    fig.add_trace(go.Scatter(x=dates, y=shown.adj_close, name="复权收盘",
                             line=dict(width=2, color=palette.PRIMARY),
                             hovertemplate="%{y:,.4f}"), 1, 1)
    for n, color in [(20, palette.TEXT), (60, palette.STOP)]:
        if len(close) >= n:
            fig.add_trace(go.Scatter(x=dates, y=close.rolling(n).mean().loc[dates], name=f"MA{n}",
                                     line=dict(width=1.2, color=color), hovertemplate="%{y:,.4f}"), 1, 1)
    fig.add_trace(go.Bar(x=dates, y=shown.volume, name="成交量", showlegend=False,
                         marker_color=palette.NEUTRAL, hovertemplate="%{y:,.0f}"), 2, 1)
    fig.update_layout(height=358, hovermode="x unified", margin=dict(l=18, r=62, t=40, b=36),
                      paper_bgcolor=palette.BACKGROUND, plot_bgcolor=palette.BACKGROUND,
                      font=dict(color=palette.TEXT, family=palette.MONO),
                      legend=dict(orientation="h", y=1.03, yanchor="bottom"))
    fig.update_yaxes(gridcolor=palette.HAIRLINE, zeroline=False, side="right", nticks=5, automargin=True)
    fig.update_yaxes(nticks=3, row=2, col=1)
    fig.update_xaxes(showgrid=False, hoverformat="%Y-%m-%d", nticks=5, automargin=True,
                     tickformat="%m-%d" if months in (3, 6) else "%Y-%m")
    return fig


def _card(asset: Asset, df: pd.DataFrame) -> str:
    close = df.adj_close
    move = float(close.iloc[-1] / close.iloc[-2] - 1) if len(close) > 1 else None
    if move is not None and abs(move) < .00005:
        move = 0.
    price = df.close.iloc[-1]
    spark = close.tail(60).tolist()
    return theme.stat_card(
        asset.label, f"{price:,.2f}" if price >= 1 else f"{price:.5g}",
        sub="—" if move is None else f"{move:+.2%}",
        color=(theme.UP if move > 0 else theme.DOWN) if move else theme.MUTED,
        img=minicharts.sparkline(list(enumerate(spark)), spark[0]),
        note=f"{asset.currency}   ·   {df.index[-1]:%Y-%m-%d}")


def _watchlist(book, assets, demo):
    key = f"watch-{demo}"
    by_key = {a.key: a for a in assets}
    saved = [k for k in book.setting(key, []) if k in by_key]
    if not saved:
        # 先给每一类标的留一个位置，避免几千只 A 股缓存淹没别的市场。
        choices = [next((a.key for a in assets if (a.market, a.kind) == group), None)
                   for group in (("CN", "stock"), ("HK", "stock"), ("US", "stock"),
                                 ("US", "etf"), ("CRYPTO", "crypto"), ("CN", "etf"), ("HK", "etf"))]
        saved = list(dict.fromkeys([k for k in choices if k] + list(by_key)))[:5]
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        st.html(theme.section("自选行情", note="日涨跌 · 近 60 根日线"))
        with st.popover("编辑自选", icon=":material/tune:"):
            picked = st.multiselect("按显示顺序选择，最多 6 只", list(by_key), default=saved,
                                    key=f"desk-{demo}", max_selections=6, format_func=lambda k: by_key[k].label)
            if st.button("保存自选", key="desk_save", disabled=not picked):
                book.set_setting(key, picked)
                st.rerun()
        st.page_link(ui.page_ref("data"), label="管理行情", icon=":material/database:")
    return [by_key[k] for k in saved]


def _research(book, demo, focus):
    runs, alerts = book.runs(demo), book.monitors(demo)
    st.html(theme.section("研究进度", note=f"{len(runs)} 次实验 · {len(alerts)} 个模拟组合"))
    active = [t for t in alerts.values() if t.active]
    issues = [t for t in active if t.error or t.breached]
    if issues:
        st.warning(f"{len(issues)} 个模拟组合触发回撤提醒或更新失败")
    if active:
        st.page_link(ui.page_ref("tracking"), label=f"查看跟踪中的 {len(active)} 个组合",
                     icon=":material/radar:")
        titles = {r.id: r.title for r in runs}
        for item in sorted(active, key=lambda t: not (t.error or t.breached))[:3]:
            status = "等待日线"
            if item.metrics:
                status = f"{item.through} · 累计 {item.metrics['total_return']:+.2%}"
            if item.error:
                status += " · 更新失败"
            elif item.breached:
                status += " · 已触发提醒"
            st.html(theme.task_meta("", f"模拟 #{item.run_id} {titles[item.run_id]}", status))
    if not demo and (ui.OUTPUT / "research" / "latest.md").is_file():
        st.download_button("下载盘后简报", (ui.OUTPUT / "research" / "latest.md").read_bytes(),
                           "tape_daily.md", icon=":material/download:", on_click="ignore")
    if runs:
        for run in runs[:3]:
            with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="right"):
                st.html(theme.metric(f"回测 #{run.id}  {run.title[:16]}", f"{run.metrics['total_return']:+.2%}",
                                     subs=(f"回撤 {run.metrics['max_drawdown']:.2%} · 至 {run.plan.end}",)))
                if st.button("报告", icon=":material/description:", key=f"open_{run.id}"):
                    st.session_state["research_selected"] = run.id
                    st.switch_page(ui.page_ref("experiments"))
    else:
        st.write("从一个问题开始")
        st.caption("每月买入过去 60 日涨幅靠前的标的，扣除成本后能否跑赢等权持有？")
        st.page_link(ui.page_ref("factors"), label="检验动量因子", icon=":material/science:")
        st.page_link(ui.page_ref("lab"), label="设置轮动组合", icon=":material/tune:")
        st.caption("回测完成后，实验和行情快照会自动保存。可以复制参数再试，也可以留一段行情做模拟跟踪。")
    if focus and st.button(f"回测 {focus.symbol}", key="desk_backtest", icon=":material/play_arrow:",
                           type="primary", width="stretch"):
        st.session_state["research_focus"] = focus.key
        st.switch_page(ui.page_ref("lab"))


def render(store: MarketStore, demo: bool):
    book = Notebook(ui.ROOT)
    assets = store.assets(demo)
    if not demo:
        ledger = mine_ui.load_ledger()
        mine_ui.holding_notices(ledger)
    if not assets:
        st.info("本地还没有日线。可在数据中心导入 CSV、下载行情，或切换到演示数据。")
        st.page_link(ui.page_ref("data"), label="添加第一只标的", icon=":material/add:")
        mine_ui.section(ledger, ui.market_store().load_calendar())
        if book.runs(demo):
            _research(book, demo, None)
        return
    prices = {}
    for asset in _watchlist(book, assets, demo):
        try:
            prices[asset] = store.load(asset, demo)
        except DATA_ERRORS as exc:
            st.warning(str(exc))
    if prices:
        st.html(theme.card_row([_card(a, df) for a, df in prices.items()]))
    chart, progress = st.columns([2, 1], gap="large")
    focus = None
    with chart:
        if prices:
            with st.container(horizontal=True, vertical_alignment="center"):
                focus = st.selectbox("查看标的", list(prices), format_func=lambda a: a.label,
                                     label_visibility="collapsed", width=195, key=f"focus-{demo}")
                span = st.segmented_control("最近", list(_RANGES), default="1 年", required=True,
                                            label_visibility="collapsed")
            st.plotly_chart(_chart(prices[focus], _RANGES[span]), width="stretch", theme=None,
                            config={"displayModeBar": False, "scrollZoom": False})
            st.caption(f"{store.source(focus, demo)} · {focus.currency} · {focus.zone}"
                       + ("　价格和收益仅用于演示。" if demo else "　各市场按当地交易日显示。"))
    with progress:
        _research(book, demo, focus)
    if not demo:
        mine_ui.section(ledger, ui.market_store().load_calendar())
