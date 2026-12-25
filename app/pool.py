from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml
from quant import filelock
from quant.config import OverlaysCfg, Settings, load_settings, local_universe_path, universe_source
from quant.config_edit import write_local_universe
from quant.data.cache import BarCache
from quant.data.pipeline import LastClose, last_close
from quant.data.symbols import save_symbols
from quant.report import fmt, palette
from quant.signal.state import State, states, tracked_bars
from quant.strategy import build_strategies, strategy_label
from quant.universe import add_symbol, remove_symbol, validate_symbol

ACTION_COLUMN = "操作"
REMOVE_LABEL = "− 移除"
HOLDING, FLAT = "持有", "空仓"

REMOVE_CLICK_KEY = "universe_remove_click"

LOAD_BUTTON_KEY = "universe_load_pool"
ADD_BUTTON_KEY = "universe_add"
PICK_KEY = "universe_pick"

FLASH_KEY = "universe_flash"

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


def fetch_listing(symbols_path: str | Path) -> tuple[pd.DataFrame, date]:
    """联网拉一份可选标的的清单，存到本地。"""
    # 经模块取类：在顶部 from … import BaostockProvider 会把它绑死，测试换不掉，会真去联网登录。
    from quant.data import baostock_provider

    with baostock_provider.BaostockProvider() as provider:
        today = date.today()
        calendar = provider.get_trade_calendar(today - timedelta(days=21), today)
        if not calendar:
            raise RuntimeError("近三周没有交易日，交易日历不对")
        reasons: list[str] = []
        # 当日清单约 17:30 之后才有，盘中会抛 ValueError，所以再试前一个交易日。
        for as_of in list(reversed(calendar))[:2]:
            try:
                listing = provider.get_all_symbols(as_of)
            except ValueError as e:
                reasons.append(f"{as_of}: {e}")
                continue
            save_symbols(listing, as_of, symbols_path)
            return listing, as_of
    raise RuntimeError("最近两个交易日的清单都拉不到：" + "；".join(reasons))


def options(df: pd.DataFrame) -> list[str]:
    return [f"{s} {n}" for s, n in zip(df["symbol"], df["name"])]


def symbol_of(option: str) -> str:
    parts = str(option).split()
    if not parts:
        raise ValueError(f"选项为空，取不出股票代码: {option!r}")
    return validate_symbol(parts[0])


@dataclass(frozen=True)
class Stock:
    symbol: str
    close: LastClose = LastClose()
    states: tuple[State, ...] = ()  # 空的：本地没有行情，或者历史还没拉全


def stocks(settings: Settings, cache_dir: str | Path) -> list[Stock]:
    """信号池里每只票的最新价和各策略的状态，次序就是信号池的次序。"""
    cache = BarCache(cache_dir)
    return [Stock(s, *_read(str(cache_dir), s, cache.stamp(s),
                            settings.strategies, settings.overlays, settings.start))
            for s in settings.universe]


@st.cache_data(show_spinner=False, max_entries=1000)
def _read(cache_dir: str, symbol: str, stamp: tuple[int, ...], strategies: dict[str, dict],
          overlays: OverlaysCfg, start: date) -> tuple[LastClose, tuple[State, ...]]:
    """stamp 只为进缓存的键。结果取决于什么，就得列成参数：漏掉一样，那样东西变了页面还显示旧的。"""
    cache = BarCache(cache_dir)
    try:
        raw = cache.load(symbol)
        covered = cache.load_meta(symbol).get("covered_start")
    except (RuntimeError, OSError, ValueError):
        return LastClose(), ()
    return last_close(raw), states(tracked_bars(raw, covered, start), build_strategies(strategies),
                                   overlays=overlays)


def states_day(rows: Iterable[Stock]) -> date | None:
    """状态算到哪天。看行情更新到哪天，不看最后成交日：停牌的票状态没变，不算旧。"""
    return max((r.close.updated for r in rows if r.states), default=None)


def lagging(rows: Sequence[Stock]) -> list[int]:
    """行情比 states_day() 旧的是哪几行。"""
    day = states_day(rows)
    return [i for i, r in enumerate(rows) if day and r.close.updated and r.close.updated < day]


def state_text(state: State, today: date) -> str:
    if not state.holding:
        return FLAT
    if state.since is None:
        return HOLDING
    since = f"{state.since}" if state.since.year != today.year else f"{state.since:%m-%d}"
    return f"{HOLDING} · {since} 起"


def state_width(texts: Iterable[str]) -> int:
    """策略列的宽度，像素。不能交给表格自己量：一列里只有一两格写着「持有 · …」时，
    它按多数的短格子定宽，那一两格的日期会被截掉。
    """
    return 162 if any(len(t) > len(f"{HOLDING} · 12-03 起") for t in texts) else 122


def pool_table(rows: Sequence[Stock], names: dict[str, str], strategies: Iterable[str],
               today: date) -> pd.DataFrame:
    said = [{s.strategy: state_text(s, today) for s in r.states} for r in rows]
    return pd.DataFrame({
        ACTION_COLUMN: [REMOVE_LABEL] * len(rows),
        "代码": [r.symbol for r in rows],
        "名称": [names.get(r.symbol) or fmt.MISSING for r in rows],
        **{strategy_label(key): [s.get(key, fmt.MISSING) for s in said] for key in strategies},
        # 给字符串不给浮点数：NumberColumn 会把缺值画成 None 这个词。
        "最新价": [fmt.fmt_amount(r.close.price, decimals=2) for r in rows],
        "价格日期": [f"{r.close.day}" if r.close.day else fmt.MISSING for r in rows],
    })


def paint(table: pd.DataFrame, strategies: Iterable[str],
          old: Collection[int]) -> "pd.io.formats.style.Styler":
    """持有用主色，空仓用灰，不用涨跌的红和绿；old 里的那几行除了按钮都是灰的。"""
    gray = f"color: {palette.NEUTRAL};"
    css = pd.DataFrame("", index=table.index, columns=table.columns)
    for label in map(strategy_label, strategies):
        css[label] = [f"color: {palette.PRIMARY};" if text.startswith(HOLDING) else gray
                      for text in table[label]]
    css.loc[css.index[list(old)], css.columns != ACTION_COLUMN] = gray
    return table.style.apply(lambda _: css, axis=None)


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
