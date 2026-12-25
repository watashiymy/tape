"""「看图」：从别的页跳到「个股K线」并选好那只票。约定是网址参数 symbol = 6 位代码，
再带上 day = 日期时，图停在那一天前后。

表格里用 table() 加 column()；页面上的链接用
st.page_link(ui.page_ref("kline"), query_params={chart_link.SYMBOL_PARAM: 代码})。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import pandas as pd
import streamlit as st

SYMBOL_PARAM, DAY_PARAM = "symbol", "day"
RUN_KEY = "kline_run"
FOLLOWED_KEY = "kline_followed"

COLUMN = "K线"
LABEL = "看图"
HELP = "打开「个股K线」看这只票。"

POSITIONS_CLICK_KEY = "positions_chart_click"
TRADES_CLICK_KEY = "trades_chart_click"
JUMP_KEY = "chart_jump"
LIST_KEY = "chart_list"
LIST_NAMES = {POSITIONS_CLICK_KEY: "当前持仓", TRADES_CLICK_KEY: "回测成交"}


@dataclass(frozen=True)
class Clicked:
    """最近一次「看图」是从哪张表点的。prefills 是那张表里每只票的「记一笔」要预填什么；
    run 是从哪一次回测的成交明细点过来的。
    """
    title: str = ""
    symbols: tuple[str, ...] = ()
    prefills: Mapping[str, Mapping] = field(default_factory=dict)
    run: str = ""


def table(df: pd.DataFrame, after: str = "") -> pd.DataFrame:
    out = df.copy()
    after = after or ("name" if "name" in out.columns else "symbol")
    out.insert(out.columns.get_loc(after) + 1, COLUMN, [LABEL] * len(out))
    return out


def column(symbols: Sequence[str], click_key: str, prefills: Sequence[Mapping] = (), *,
           days: Sequence[str] = (), run: str = ""):
    """symbols、prefills、days 必须与这一轮画出来的表逐行对应：点击只带行号，对不上就会打开另一只票。

    run 是一次回测的目录名，过去之后图上叠的就是它的买卖点。
    """
    return st.column_config.ButtonColumn(
        COLUMN, on_click=_on_click,
        args=(tuple(str(s) for s in symbols), click_key, tuple(prefills), tuple(str(d) for d in days), run),
        key=click_key, help=HELP, width=66)


def _on_click(symbols: Sequence[str], click_key: str, prefills: Sequence[Mapping],
              days: Sequence[str] = (), run: str = "") -> None:
    click = st.session_state.get(click_key)
    if click is None:
        return
    row = int(click["row"])
    if 0 <= row < len(symbols):
        open_chart(LIST_NAMES[click_key], symbols, row, prefills=prefills, days=days, run=run)


def open_chart(title: str, symbols: Sequence[str], row: int, *, prefills: Sequence[Mapping] = (),
               days: Sequence[str] = (), run: str = "") -> None:
    """去「个股K线」看第 row 只，在那里接着翻的也是 symbols。参数的含义同 column()。"""
    st.session_state[JUMP_KEY] = {SYMBOL_PARAM: symbols[row]} | ({DAY_PARAM: days[row]} if days else {})
    if run:
        st.session_state[RUN_KEY] = run
    # 同一只票有几行时，点的那一行说了算，别的票取第一行。
    by_symbol = {str(p["symbol"]): p for p in (*reversed(prefills), *prefills[row:row + 1])}
    st.session_state[LIST_KEY] = Clicked(title, tuple(dict.fromkeys(symbols)), by_symbol, run)
    st.session_state.pop(FOLLOWED_KEY, None)


def clicked() -> Clicked:
    return st.session_state.get(LIST_KEY) or Clicked()


def jump_if_requested(page) -> None:
    asked = st.session_state.pop(JUMP_KEY, None)
    if asked is not None:
        st.switch_page(page, query_params=asked)
