from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml
from quant import filelock
from quant.config import load_settings, local_universe_path, universe_source
from quant.config_edit import write_local_universe
from quant.data.cache import BarCache
from quant.data.pipeline import LastClose, last_close
from quant.data.symbols import is_fresh, load_symbols
from quant.report import fmt
from quant.universe import add_symbol, remove_symbol, validate_symbol

ACTION_COLUMN = "操作"
ADD_COLUMN = "信号池"
REMOVE_LABEL = "− 移除"
ADD_LABEL = "＋ 加入"
IN_POOL_LABEL = "✓ 已在池中"

REMOVE_CLICK_KEY = "universe_remove_click"
ADD_CLICK_KEY = "scan_add_click"

LOAD_BUTTON_KEY = "universe_load_pool"
RETRY_BUTTON_KEY = "universe_retry_pool"
ADD_BUTTON_KEY = "universe_add"
PICK_KEY = "universe_pick"
LOAD_FLAG = "universe_pool_loaded"

FLASH_KEY = "universe_flash"

POOL_TTL_S = 6 * 3600
POOL_SPINNER = "正在准备全市场标的清单（本地已有近期清单则瞬时，否则联网拉取较慢）…"

CONFIG_ERRORS = (OSError, ValueError, KeyError, TypeError, yaml.YAMLError)
# RuntimeError 表示写完复核没通过、已经回滚。读配置时不接它：那只会是程序错误，不该当成配置问题。
WRITE_ERRORS = (*CONFIG_ERRORS, RuntimeError)
# baostock 抛什么类型没有约定：收窄成具体几种，离线时漏掉的那一种会让整页崩掉。
FETCH_ERRORS = Exception


def current(config_path: str | Path) -> tuple[str, ...]:
    return tuple(load_settings(config_path).universe)


def source(config_path: str | Path) -> Path | None:
    return universe_source(config_path)


def local_path(config_path: str | Path) -> Path:
    return local_universe_path(config_path)


def add(symbol: str, *, config_path: str | Path,
        allowed: Iterable[str]) -> str:
    # 锁必须从读开始：只锁写的话，两个标签页同时加票，后写的会冲掉先加的那只且不报错。
    with filelock.locked(local_universe_path(config_path)):
        existing = current(config_path)
        if symbol in existing:
            return f"{symbol} 已在信号池中（共 {len(existing)} 只）"
        wanted = add_symbol(existing, symbol, allowed)
        write_local_universe(config_path, wanted)
    return f"已加入 {symbol}，信号池现有 {len(wanted)} 只"


def remove(symbol: str, *, config_path: str | Path) -> str:
    with filelock.locked(local_universe_path(config_path)):
        wanted = remove_symbol(current(config_path), symbol)
        write_local_universe(config_path, wanted)
    return f"已移除 {symbol}，信号池现有 {len(wanted)} 只"


@st.cache_data(ttl=POOL_TTL_S, show_spinner=POOL_SPINNER)
def scan_pool(symbols_path: str) -> tuple[pd.DataFrame, str]:
    # 经模块取类：在顶部 from … import BaostockProvider 会把它绑死，测试换不掉，会真去联网登录。
    from quant.data import baostock_provider

    local = load_symbols(symbols_path)
    if local is not None:
        listing, as_of = local
        if is_fresh(as_of, date.today()):
            return listing, as_of.isoformat()

    with baostock_provider.BaostockProvider() as provider:
        today = date.today()
        calendar = provider.get_trade_calendar(today - timedelta(days=21), today)
        if not calendar:
            raise RuntimeError("近三周无交易日？交易日历异常，无法确定清单基准日")
        reasons: list[str] = []
        # 当日清单约 17:30 之后才有，盘中会抛 ValueError，所以再试前一个交易日。
        for as_of in list(reversed(calendar))[:2]:
            try:
                return provider.get_all_symbols(as_of), as_of.isoformat()
            except ValueError as e:
                reasons.append(f"{as_of}: {e}")
        raise RuntimeError("最近两个交易日的全市场清单都拉不到 —— " + "；".join(reasons))


def options(df: pd.DataFrame) -> list[str]:
    return [f"{s} {n}" for s, n in zip(df["symbol"], df["name"])]


def symbol_of(option: str) -> str:
    parts = str(option).split()
    if not parts:
        raise ValueError(f"选项为空，取不出股票代码: {option!r}")
    return validate_symbol(parts[0])


def latest_close(symbol: str, cache_dir: str | Path) -> LastClose:
    try:
        return last_close(BarCache(cache_dir).load(symbol))
    except (RuntimeError, OSError, ValueError):
        return LastClose()


def pool_table(symbols: Sequence[str], names: dict[str, str],
               cache_dir: str | Path) -> pd.DataFrame:
    quotes = [latest_close(s, cache_dir) for s in symbols]
    return pd.DataFrame({
        "代码": list(symbols),
        "名称": [names.get(s) or fmt.MISSING for s in symbols],
        # 给字符串不给浮点数：NumberColumn 会把缺值画成 None 这个词。
        "最新价": [fmt.fmt_amount(q.price, decimals=2) for q in quotes],
        "价格日期": [f"{q.day}" if q.day else fmt.MISSING for q in quotes],
        ACTION_COLUMN: [REMOVE_LABEL] * len(symbols),
    })


def scan_table(df: pd.DataFrame, in_pool: Iterable[str]) -> pd.DataFrame:
    pool = set(in_pool)
    out = df.copy()
    out[ADD_COLUMN] = [IN_POOL_LABEL if str(s) in pool else ADD_LABEL
                       for s in df["symbol"]]
    return out


def flash(level: str, text: str) -> None:
    """留到下一轮再显示：「信号池」页加完票会 st.rerun()，当场画的提示会丢。"""
    st.session_state[FLASH_KEY] = (level, text)


def show_flash() -> None:
    message = st.session_state.get(FLASH_KEY)
    if message is None:
        return
    del st.session_state[FLASH_KEY]
    level, text = message
    if level == "error":
        st.error(text)
    else:
        st.toast(text)


def _clicked_symbol(key: str, symbols: Sequence[str]) -> str | None:
    """symbols 必须是画表那一轮的行序：回调里重新读文件再按行号取，别处刚改过的话会取到另一只。"""
    click = st.session_state.get(key)
    if click is None:
        return None
    row = int(click["row"])
    if not 0 <= row < len(symbols):
        return None
    return str(symbols[row])


def on_remove(symbols: Sequence[str], config_path: str | Path) -> None:
    symbol = _clicked_symbol(REMOVE_CLICK_KEY, symbols)
    if symbol is None:
        return
    try:
        flash("ok", remove(symbol, config_path=config_path))
    except WRITE_ERRORS as e:
        flash("error", f"移除 {symbol} 失败：{e}")


def on_add(symbols: Sequence[str], config_path: str | Path,
           allowed: Iterable[str]) -> None:
    symbol = _clicked_symbol(ADD_CLICK_KEY, symbols)
    if symbol is None:
        return
    try:
        flash("ok", add(symbol, config_path=config_path, allowed=allowed))
    except WRITE_ERRORS as e:
        flash("error", f"加入 {symbol} 失败：{e}")
