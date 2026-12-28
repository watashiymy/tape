from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import date

import pandas as pd
import streamlit as st

import guide
import pool
import stock_search
import theme
import ui
from quant import market
from quant.config import Settings, load_settings
from quant.data.symbols import is_fresh, load_symbols
from quant.runner import process, view
from quant.strategy import build_strategies, strategy_label


def page_universe() -> None:
    ui.page_head("信号池")
    pool.show_flash()
    try:
        settings = load_settings(ui.CONFIG_PATH)
        source = pool.source(ui.CONFIG_PATH)
    except pool.CONFIG_ERRORS as e:
        st.error(f"读不到信号池配置 `{ui.CONFIG_PATH}`（{type(e).__name__}: {e}）。"
                 "请确认 config/settings.yaml 存在、且它或 config/universe.local.yaml "
                 "里的 universe 至少有 1 只标的（上面的原因里写着到底是哪个文件）；"
                 "本页在此期间不做任何修改。")
        return
    settings = _without_broken_strategies(settings)
    rows = pool.stocks(settings, ui.CACHE_DIR)
    note = guide.pool_source_note(source)
    pills = (_states_pill(rows),
             theme.pill(guide.POOL_DEFAULT_PILL, "idle", tooltip=note) if note else "")
    st.html(theme.section("当前信号池", " ".join(filter(None, pills)), note=f"{len(rows)} 只",
                          help=guide.TABLE_HINTS["universe"], help_wide=True))
    _pool_table(rows, settings)
    _add_block(settings.universe)


def _without_broken_strategies(settings: Settings) -> Settings:
    try:
        build_strategies(settings.strategies)
    except pool.CONFIG_ERRORS as e:
        st.warning(guide.POOL_STRATEGIES_BROKEN.format(why=f"{type(e).__name__}: {e}"))
        return replace(settings, strategies={})
    return settings


def _states_pill(rows: Sequence[pool.Stock]) -> str:
    day, old = pool.states_day(rows), pool.lagging(rows)
    if day is None:
        return ""
    if not old:
        return theme.pill(guide.POOL_STATES_ASOF.format(day=day), "idle")
    return theme.pill(guide.POOL_STATES_ASOF_MIXED.format(day=day, n=len(old)), "idle",
                      tooltip=guide.POOL_STATES_OLD_HINT)


def _pool_table(rows: Sequence[pool.Stock], settings: Settings) -> None:
    names = ui.symbol_names()
    table = pool.pool_table(rows, names, settings.strategies, market.now().date())
    # 按钮列和表格要用同一份 rows：点击只带行号，对不上就会移掉另一只，而且不报错。
    ui.data_table(table, _pool_columns(tuple(r.symbol for r in rows), table, settings.strategies),
                  "信号池是空的", styler=pool.paint(table, settings.strategies, pool.lagging(rows)))
    waiting = [names.get(r.symbol) or r.symbol for r in rows if settings.strategies and not r.states]
    if waiting:
        text = guide.POOL_NO_STATES if len(waiting) <= 3 else guide.POOL_NO_STATES_MANY
        st.caption(text.format(who="、".join(waiting[:3]), n=len(waiting)))


def _pool_columns(symbols: tuple[str, ...], table: pd.DataFrame, strategies: Iterable[str]) -> dict:
    return {
        # 放在最前面并且钉住：每个策略占一列，窄窗口里放不下一整行，排在末尾就看不见也点不到。
        pool.ACTION_COLUMN: st.column_config.ButtonColumn(
            pool.ACTION_COLUMN, width=66, pinned=True, on_click=pool.on_remove,
            args=(symbols, ui.CONFIG_PATH), key=pool.REMOVE_CLICK_KEY,
            help="把这只标的移出信号池。至少要留 1 只；移错了在下面搜名字加回来即可。"),
        "代码": st.column_config.TextColumn("代码", width=64),
        "名称": st.column_config.TextColumn("名称", width=72),
        **{label: st.column_config.TextColumn(label, width=pool.state_width(table[label]),
                                              help=guide.POOL_STATE_HELP)
           for label in map(strategy_label, strategies)},
        "最新价": st.column_config.TextColumn(
            "最新价", alignment="right",
            help="最近一个有成交的交易日的收盘价（未复权的原始价），是哪天的看右边一列。"
                 "还没有行情的标的显示 —。"),
        "价格日期": st.column_config.TextColumn(
            "价格日期",
            help="“最新价”是哪天的收盘价。点右上角的“更新”补上。"),
    }


def _add_block(symbols: tuple[str, ...]) -> None:
    st.html(theme.section("添加标的"))
    try:
        local = load_symbols(ui.SYMBOLS_PATH)
    except RuntimeError:  # 文件坏了：页面上方 ui.symbol_names() 已经说过原因，重拉一份就好
        local = None
    if local is None:
        _fetch_row("", guide.POOL_LOAD, ":material/download:", guide.POOL_LOAD_HINT,
                   guide.POOL_FETCH_FAILED)
        return
    listing, as_of = local
    choices = [o for o in _options(listing) if pool.symbol_of(o) not in symbols]
    said = guide.POOL_AS_OF.format(day=as_of, n=len(choices))
    if is_fresh(as_of, date.today()):
        st.caption(said)
    else:
        _fetch_row(said, guide.POOL_REFRESH, ":material/refresh:", guide.POOL_REFRESH_HELP,
                   guide.POOL_REFRESH_FAILED)
    if not choices:
        st.write("候选清单里的标的都已在信号池中。")
        return
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="bottom"):
        picked = st.selectbox(
            guide.SEARCH_LABEL, choices, index=None, key=pool.PICK_KEY,
            placeholder=guide.SEARCH_PLACEHOLDER, help=guide.POOL_PICK_HELP)
        add = st.button("加入信号池", key=pool.ADD_BUTTON_KEY, icon=":material/add:",
                        disabled=picked is None)
    if add:
        _do_add(picked, listing)


@st.cache_data(show_spinner=False, max_entries=2)
def _options(listing: pd.DataFrame) -> list[str]:
    return stock_search.labels(zip(listing["symbol"], listing["name"]))


def _fetch_row(said: str, label: str, icon: str, tip: str, failed: str) -> None:
    try:
        busy = process.any_running(ui.RUNS_DIR)
    except RuntimeError:
        busy = None
    # 数据源同一时间只认一个登录：任务在跑时去拉清单，会把正在跑的那个挤掉。
    disabled, notice = view.start_button_state(busy, "")
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        if said:
            st.caption(said)
        fetch = st.button(label, key=pool.LOAD_BUTTON_KEY, icon=icon, disabled=disabled,
                          help=notice or tip)
    if not fetch:
        return
    try:
        with st.spinner(guide.POOL_FETCHING, show_time=True):
            listing, as_of = pool.fetch_listing(ui.SYMBOLS_PATH)
    except pool.FETCH_ERRORS as e:
        st.html(theme.notice(failed.format(why=f"{type(e).__name__}: {e}")))
        return
    pool.flash("ok", guide.POOL_FETCHED.format(day=as_of, n=len(listing)))
    st.rerun()


def _do_add(option: str, listing) -> None:
    try:
        symbol = pool.symbol_of(option)
        pool.flash("ok", pool.add(symbol, config_path=ui.CONFIG_PATH,
                                  allowed=set(listing["symbol"])))
    except pool.WRITE_ERRORS as e:
        pool.flash("error", f"加入失败：{e}")
    st.rerun()
