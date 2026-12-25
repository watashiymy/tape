from __future__ import annotations

import os
import re
from pathlib import Path

import streamlit as st

import chart_link
import guide
import pool
import ui
from quant.data.pinyin import initials
from quant.report import fmt

KEY = "stock_search"

_BARS = re.compile(r"\d{6}\.parquet")


def render() -> None:
    options = _options()
    if options:
        st.selectbox(guide.SEARCH_LABEL, options, index=None, key=KEY, on_change=_open_chart,
                     placeholder=guide.SEARCH_PLACEHOLDER, icon=":material/search:",
                     label_visibility="collapsed")


def _open_chart() -> None:
    picked = st.session_state[KEY]
    if picked:
        # 清空要写 None：把键删掉的话，浏览器里的框还留着上一只。
        st.session_state[KEY] = None
        st.session_state[chart_link.JUMP_KEY] = {chart_link.SYMBOL_PARAM: picked[:6]}


def _options() -> list[str]:
    try:
        first = pool.current(ui.CONFIG_PATH)
    except pool.CONFIG_ERRORS:
        first = ()
    stamp = tuple(map(_changed_at, (ui.CACHE_DIR, ui.OUTPUT / "scan", ui.SYMBOLS_PATH)))
    return _labels(ui.CACHE_DIR, stamp, first)


def _changed_at(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


@st.cache_resource(show_spinner=False, max_entries=4)
def _labels(cache_dir: Path, stamp: tuple[int, ...], first: tuple[str, ...]) -> list[str]:
    """每只本地有行情的票一行：代码、名称、拼音首字母；信号池里的排在前面。

    下拉框只拿看得见的字去匹配，所以首字母（多音字的几种读法都算）得写在选项里。
    """
    if not cache_dir.is_dir():
        return []
    local = {name[:6] for name in os.listdir(cache_dir) if _BARS.fullmatch(name)}
    names = ui.symbol_names(quiet=True)
    pooled = [s for s in dict.fromkeys(first) if s in local]
    out = []
    for sym in [*pooled, *sorted(local.difference(pooled))]:
        label = fmt.symbol_label(sym, names.get(sym))
        out.append(" ".join(filter(None, (label, *initials(label[7:])))))
    # 补成一样长：下拉框把短的排在前面，不补的话输 6005 第一个不是信号池里的 600519，回车就去错了地方。
    width = max(map(len, out), default=0)
    return [text.ljust(width) for text in out]
