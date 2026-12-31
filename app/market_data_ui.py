from __future__ import annotations

from collections import Counter

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import theme
import ui
from quant.report import fmt, palette
from quant.research.markets import Asset, BAOSTOCK, CSV, KINDS, MARKETS, MarketStore, YAHOO

_EXAMPLES = {"CN": ("600519", "510300"), "HK": ("00700", "02800"), "US": ("AAPL", "SPY"),
             "CRYPTO": ("BTC-USD",)}
_TEMPLATE = "date,open,high,low,close,volume,amount,adj_factor\n"
_DATA_ERRORS = (OSError, ValueError, RuntimeError)


def _add(store: MarketStore, empty: bool) -> None:
    with st.expander("添加标的或补充日线", expanded=empty):
        cols = st.columns([2, 2, 2, 3])
        market = cols[0].selectbox("交易市场", list(MARKETS), format_func=MARKETS.get, key="data_new_market")
        kinds = ["crypto"] if market == "CRYPTO" else ["stock", "etf"]
        kind = cols[1].selectbox("标的类型", kinds, format_func=KINDS.get,
                                 key=f"data_kind_{market}", disabled=len(kinds) == 1)
        code = cols[2].text_input("标的代码", placeholder=_EXAMPLES[market][kind == "etf"],
                                  key=f"data_symbol_{market}_{kind}", max_chars=20)
        source = cols[3].selectbox("数据来源", [CSV, YAHOO], key="data_new_source")
        if source == CSV:
            with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
                st.caption("每份文件对应一只标的。日期按当地交易日填写，加密货币用 UTC。")
                st.download_button("下载 CSV 表头", _TEMPLATE, "tape_daily.csv", mime="text/csv",
                                   icon=":material/download:", key="data_template", on_click="ignore")
            data = st.file_uploader("上传日线", type="csv", key=f"data_csv_{market}_{kind}_{code}",
                                    max_upload_size=10, label_visibility="collapsed")
            st.caption("必填 date（YYYY-MM-DD）、open、high、low、close、volume。"
                       "可选 amount（默认收盘价 × 成交量）、adj_factor（默认 1，也可提供 adj_close）。"
                       "使用 UTF-8 编码和逗号分隔，补录时沿用同一复权基准。重叠日期以新数据为准，零成交量行跳过。")
        else:
            st.caption("从 Yahoo Finance 拉取近十年已收盘日线，后续按需增量更新。"
                       "在线接口可能限流或缺数据。股票和 ETF 只支持市场本币，加密货币以美元计价。")
        with st.container(horizontal=True, horizontal_alignment="right"):
            submit = st.button("导入日线" if source == CSV else "下载并保存",
                               disabled=not code.strip() or (source == CSV and data is None),
                               key="data_submit", type="primary", icon=":material/add:")
        if not submit:
            return
        try:
            asset = Asset(market, code, kind)
            with st.spinner("正在校验并保存日线…"):
                frame = store.import_csv(asset, data.getvalue()) if source == CSV else store.refresh(asset)
        except _DATA_ERRORS as exc:
            st.error(f"未保存。{exc}")
            return
        st.session_state["data_added"] = asset.key
        st.session_state["data_notice"] = (f"已保存 {asset.label}，共 {len(frame):,} 条日线，"
                                           f"截至 {frame.index[-1]:%Y-%m-%d}。")
        st.rerun()


def _select(assets: list[Asset], demo: bool) -> list[Asset]:
    counts = Counter(a.market for a in assets)
    markets = [m for m in MARKETS if counts[m]]
    market_key = f"data_market_{demo}"
    added = st.session_state.pop("data_added", None) if not demo else None
    if added:
        st.session_state[market_key] = Asset.from_key(added).market
    left, right = st.columns([1, 3])
    market = left.selectbox("市场", markets, format_func=lambda m: f"{MARKETS[m]} · {counts[m]:,}",
                            key=market_key)
    options = {a.key: a for a in assets if a.market == market}
    pick_key = f"data_assets_{market}_{demo}"
    if added in options:
        st.session_state[pick_key] = [added]
    keys = right.multiselect("研究标的", list(options), format_func=lambda k: options[k].label,
                             key=pick_key, max_selections=20, placeholder="请选择同市场标的", wrap=False,
                             default=list(options)[:5] if not added else None)
    return [options[key] for key in keys]


def _overview(store: MarketStore, demo: bool, chosen: list[Asset]) -> dict[Asset, pd.DataFrame]:
    loaded = {}
    rows = []
    for asset in chosen:
        try:
            frame = store.load(asset, demo)
            source = store.source(asset, demo)
        except _DATA_ERRORS as exc:
            st.warning(f"{asset.label} 日线不可用。{exc}")
            continue
        loaded[asset] = frame
        daily = frame["adj_close"].pct_change().iloc[-1]
        rows.append({"代码": asset.symbol, "类型": KINDS[asset.kind], "币种": asset.currency,
                     "起始日": frame.index[0].date(), "最新日": frame.index[-1].date(),
                     "日线数": len(frame), "收盘": fmt.fmt_amount(frame.iloc[-1]["close"], decimals=4),
                     "日涨跌": daily, "来源": source})
    if rows:
        st.html(theme.section("行情覆盖", note=f"{len(rows)} 只"))
        ui.data_table(pd.DataFrame(rows), {
            "收盘": st.column_config.TextColumn(alignment="right"),
            "日涨跌": st.column_config.NumberColumn(format="percent"),
        }, "", color_columns=("日涨跌",), height="content")
        if any(r["来源"] == BAOSTOCK for r in rows):
            st.caption("baostock 日线来自现有 A 股缓存，随原有任务更新。添加同代码的研究数据后优先使用研究库，原缓存保持不变。")
    return loaded


def _candle(frame: pd.DataFrame) -> go.Figure:
    up = frame["close"] >= frame["open"]
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.04,
                        row_heights=[0.78, 0.22])
    fig.add_trace(go.Candlestick(
        x=frame.index, open=frame["open"], high=frame["high"], low=frame["low"], close=frame["close"],
        increasing_line_color=palette.UP, decreasing_line_color=palette.DOWN,
        increasing_fillcolor=palette.UP, decreasing_fillcolor=palette.DOWN, name="日线"), row=1, col=1)
    fig.add_trace(go.Bar(x=frame.index, y=frame["volume"], name="成交量",
                         marker_color=[palette.UP if x else palette.DOWN for x in up]), row=2, col=1)
    fig.update_layout(height=365, margin=dict(t=14, l=18, r=62, b=36), hovermode="x unified",
                      paper_bgcolor=palette.BACKGROUND, plot_bgcolor=palette.BACKGROUND, showlegend=False,
                      font=dict(color=palette.TEXT, family=palette.MONO))
    fig.update_xaxes(rangeslider_visible=False, showgrid=False, hoverformat="%Y-%m-%d",
                     tickformat="%Y-%m-%d", nticks=4, automargin=True)
    fig.update_yaxes(side="right", gridcolor=palette.HAIRLINE, zeroline=False, automargin=True)
    fig.update_yaxes(nticks=3, row=2, col=1)
    return fig


def _detail(store: MarketStore, demo: bool, loaded: dict[Asset, pd.DataFrame]) -> None:
    cols = st.columns([3, 3, 2])
    asset = cols[0].selectbox("查看日线", list(loaded), format_func=lambda a: a.label,
                              key=f"data_view_{demo}")
    span = cols[1].segmented_control("区间", ["3 个月", "1 年", "全部"], default="3 个月",
                                     required=True, key="data_range")
    price = cols[2].selectbox("价格", ["原始行情", "前复权"], key="data_prices")
    raw = loaded[asset]
    start = raw.index[-1] - pd.DateOffset(months={"3 个月": 3, "1 年": 12, "全部": 0}[span])
    display = raw.copy() if span == "全部" else raw.loc[start:].copy()
    if price == "前复权":
        for field in ("open", "high", "low", "close"):
            display[field] = display[f"adj_{field}"] / raw.iloc[-1]["adj_factor"]
    st.plotly_chart(_candle(display), width="stretch", theme=None, config={"displayModeBar": False})
    source = store.source(asset, demo)
    if source == YAHOO:
        st.caption("原始行情沿用 Yahoo Finance 的拆股调整口径。成交额按收盘价 × 成交量估算。")
    elif source == CSV and (raw["adj_factor"] == 1).all():
        st.caption("本标的复权因子均为 1。若期间有分红拆股，请补充复权数据后再研究。")
    with st.expander(f"逐日记录 · {asset.zone} · {asset.currency}"):
        names = {"open": "开盘", "high": "最高", "low": "最低", "close": "收盘",
                 "volume": "成交量", "amount": "成交额", "adj_factor": "复权因子"}
        table = display[list(names)].iloc[::-1].rename(columns=names)
        table.insert(0, "日期", table.index.date)
        ui.data_table(table, {}, "", height=360)
    with st.container(horizontal=True, horizontal_alignment="right"):
        if source == YAHOO and st.button("更新此标的", key="data_refresh", icon=":material/refresh:"):
            try:
                with st.spinner("正在增量更新…"):
                    latest = store.refresh(asset)
                st.session_state["data_notice"] = f"{asset.label} 已更新至 {latest.index[-1]:%Y-%m-%d}。"
                st.rerun()
            except _DATA_ERRORS as exc:
                st.error(f"更新失败，原数据已保留。{exc}")
        export = raw.assign(symbol=asset.symbol, currency=asset.currency)
        if demo:
            export["synthetic"] = True
        file_name = ("demo_" if demo else "") + asset.key.replace(":", "_") + ".csv"
        st.download_button("导出全部日线", export.to_csv().encode("utf-8-sig"), file_name, mime="text/csv",
                           icon=":material/download:", key="data_download", on_click="ignore")


def render(store: MarketStore, demo: bool) -> None:
    assets = store.assets(demo)
    if demo:
        st.caption("以下为合成行情，股票和 ETF 按工作日生成。切换到“本地行情”可导入 CSV 或在线下载日线。")
    else:
        if notice := st.session_state.pop("data_notice", None):
            st.html(theme.notice(notice, plain=True))
        _add(store, not assets)
    if not assets:
        return
    chosen = _select(assets, demo)
    loaded = _overview(store, demo, chosen)
    if not loaded:
        return
    with st.container(horizontal=True, horizontal_alignment="right"):
        if st.button("研究所选标的", icon=":material/arrow_forward:", key="data_research",
                     type="primary", disabled=len(chosen) != len(loaded)):
            st.session_state["research_focus"] = [a.key for a in loaded]
            st.switch_page(ui.page_ref("lab"))
    _detail(store, demo, loaded)
