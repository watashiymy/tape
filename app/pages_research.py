"""多市场研究页面共用同一数据来源开关，A 股工具仍用原有收盘更新栏。"""
from __future__ import annotations

import streamlit as st

import theme
import ui
from quant.research.markets import MarketStore
from quant.research.notebook import DATA_ERRORS, Notebook

LOCAL, DEMO = "本地行情", "演示 · 合成日线"


def _mode_changed(book: Notebook) -> None:
    demo = st.session_state["research_source"] == DEMO
    book.set_setting("demo", demo)
    for k in ("research_rotation", "research_focus", "research_copy", "research_selected"):
        st.session_state.pop(k, None)


def _page(title, render):
    store, book = MarketStore(ui.ROOT), Notebook(ui.ROOT)
    try:
        demo = book.setting("demo")
        if demo is None:
            demo = not store.assets(False)
        with st.container(gap=None):
            with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="right"):
                st.html(theme.page_head(title))
                mode = st.segmented_control("行情来源", [LOCAL, DEMO], default=DEMO if demo else LOCAL,
                                            selection_mode="single", required=True, key="research_source",
                                            label_visibility="collapsed", on_change=_mode_changed, args=(book,))
                st.page_link(ui.page_ref("guide"), label="帮助中心", icon=":material/help:")
            st.html(theme.head_line())
        render(store, mode == DEMO)
    except DATA_ERRORS as exc:
        st.error(f"无法完成这次操作。{exc}")


def page_desk():
    import desk_ui
    _page("研究工作台", desk_ui.render)


def page_data():
    import market_data_ui
    _page("数据中心", market_data_ui.render)


def page_factors():
    import factor_ui
    _page("因子研究", factor_ui.render)


def page_lab():
    import lab_ui
    _page("组合回测", lab_ui.render)


def page_experiments():
    import experiments_ui
    _page("实验记录", experiments_ui.render)


def page_tracking():
    import experiments_ui
    _page("模拟跟踪", experiments_ui.tracking)
