from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import streamlit as st

import chart_link
import guide
import journal_ui
import kline_panel
import pool
import scorecard_ui
import stops_ui
import theme
import ui
from quant.journal import schema
from quant.report import fmt
from quant.signal import scan_meta
from quant.strategy import strategy_label

TRACK, SCAN, SCORE, HISTORY = VIEWS = ("track", "scan", "score", "history")
VIEW_PARAM = "view"
ALL = ""

VIEW_KEY = "signals_view"
ASKED_KEY = "signals_asked"
FILTER_KEY = "signals_filter"
PICKED_KEY = "signals_picked"
ORDER_KEY = "signals_order"
CHART_KEY = "signals_chart"
PREV_KEY = "signals_prev"
NEXT_KEY = "signals_next"
ADD_KEY = "signals_add"
RECORD_KEY = "signals_record"
OPEN_KEY = "signals_open"

IN_POOL = "in_pool"
# 清单窄，先看得见的应该是最该看的列；代码右边的报价里有，放最后。
COLUMNS = {
    TRACK: ("name", "action", "close", "strategy", "symbol"),
    SCAN: ("name", "amount_ratio_20d", "pct_chg", "amount", IN_POOL, "symbol"),
    HISTORY: ("date", "name", "action", "close", "strategy", "symbol"),
}
WIDTHS = {"date": fmt.DATE_WIDTH, "name": 74, "action": 50, "strategy": 116, "close": 72, "symbol": 68,
          "amount_ratio_20d": 94, "pct_chg": 76, "amount": 78, IN_POOL: 54}
RESERVE = 80  # 图下面那一排按钮连同上下的空当


@dataclass(frozen=True)
class Board:
    """一份清单。rows 是文件里的原始值，只多一列 strategies：报出这一行的全部策略。"""
    rows: pd.DataFrame = field(default_factory=pd.DataFrame)
    day: str = ""
    help: str = ""
    empty: str = ""
    error: str = ""


def link(view: str) -> dict[str, str]:
    """直接打开某一份清单的链接参数。画出链接时忘掉上次照做过的，再点一次才会重新打开那一份。"""
    st.session_state.pop(ASKED_KEY, None)
    return {VIEW_PARAM: view}


def list_key(view: str) -> str:
    return f"signals_list_{view}"


def shown_key(view: str, symbol: str, strategy: str) -> str:
    """每只票各记各的：共用一个的话，上一只切过策略，下一只默认看哪个就说不准了。"""
    return f"signals_shown_{view}_{symbol}_{strategy}"


def page_signals() -> None:
    ui.page_head("信号")
    ui.notice_card(stops_ui.breach_rows())
    asked = st.query_params.get(VIEW_PARAM)
    # 照做一次就够，但不从网址里清掉：清一次，浏览器就多记一条历史，后退要按两次才动。
    if asked in VIEWS and asked != st.session_state.get(ASKED_KEY):
        st.session_state[ASKED_KEY] = st.session_state[VIEW_KEY] = asked
    scorecard_ui.warm()
    _body(ui.symbol_names())


@st.fragment
def _body(names: dict[str, str]) -> None:
    if chart_link.JUMP_KEY in st.session_state or journal_ui.JUMP_KEY in st.session_state:
        st.rerun()  # 换页由主脚本来做，这里只重跑了这一块，它看不到
    pool.show_flash()
    boards = {TRACK: _track(names), SCAN: _scan()}
    with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
        view = _switch({k: len(b.rows) for k, b in boards.items() if b.day})
        strategy = _filter(boards[SCAN].rows) if view == SCAN else ALL
    if view == SCORE:
        scorecard_ui.section()
        return
    board = boards.get(view) or _history(names)
    if board.error:
        st.error(board.error)
        return
    rows = _ordered(_only(board.rows, strategy), view)
    if rows.empty:
        _nothing(view, board)
        return
    left, right = st.columns([3, 4])
    with left:
        # 只占左边一小半：点过格子之后，表格的工具条会一直亮在右上角，把靠右的字盖住。
        st.html(theme.list_head(board.day, _scope(view), help=board.help))
        at = _list(view, rows)
        with st.container(horizontal=True, horizontal_alignment="center", vertical_alignment="center"):
            _flipper(view, rows, at, names)
    with right:
        _chart(view, rows, at, strategy, names)


def _switch(counts: dict[str, int]) -> str:
    def label(view: str) -> str:
        return f"{guide.SIGNALS_VIEWS[view]} {counts[view]:,}" if view in counts else guide.SIGNALS_VIEWS[view]

    first = SCAN if counts.get(SCAN) and not counts.get(TRACK) else TRACK
    return st.segmented_control(guide.SIGNALS_VIEW_LABEL, VIEWS, format_func=label, default=first,
                                required=True, key=VIEW_KEY, label_visibility="collapsed",
                                persist_state="session")


def _filter(rows: pd.DataFrame) -> str:
    options = fmt.strategy_order(k for keys in rows.get("strategies", ()) for k in keys)
    if len(options) < 2:
        return ALL
    return st.segmented_control(
        guide.SIGNALS_FILTER_LABEL, [ALL, *options], default=ALL, required=True, key=FILTER_KEY,
        format_func=lambda k: strategy_label(k) if k else guide.SIGNALS_FILTER_ALL,
        label_visibility="collapsed", persist_state="session", on_change=_start_over, args=(SCAN,))


def _signal_files() -> list[Path]:
    # is_day 不能省：手工放进来的备份（如 zzz-latest.csv）按名字排在真日期前面，会被当成最新的一份。
    return sorted((p for p in (ui.OUTPUT / "signals").glob("*.csv") if scan_meta.is_day(p)),
                  key=lambda p: p.stem, reverse=True)


def _read(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"symbol": str})
    if missing := {"date", "symbol", "strategy"} - set(df.columns):
        raise ValueError(f"缺少列 {sorted(missing)}")
    return df


def _track(names: dict[str, str]) -> Board:
    files = _signal_files()
    if not files:
        return Board(empty=guide.EMPTY_STATES["signal"])
    latest = files[0]
    try:
        df = _read(latest)
    except (ValueError, OSError) as e:
        return Board(error=guide.SIGNALS_UNREADABLE.format(file=latest.name, error=type(e).__name__))
    return Board(_signal_rows(df, names), latest.stem, guide.TABLE_HINTS["signal"],
                 guide.SIGNALS_NONE_TRACK.format(day=latest.stem))


def _scan() -> Board:
    latest = ui.latest_scan()
    if latest is None:
        return Board(empty=guide.EMPTY_STATES["scan"])
    try:
        df = _read(latest)
    except (ValueError, OSError) as e:
        return Board(error=guide.SCAN_UNREADABLE.format(file=latest.name, error=type(e).__name__))
    day, rows = f"{scan_meta.scan_day(latest)}", fmt.merge_strategies(df)
    count = guide.SIGNALS_SCAN_COUNT.format(signals=len(df), stocks=len(rows))
    return Board(rows, day, f"{count}\n\n{guide.TABLE_HINTS['scan']}", guide.SIGNALS_NONE_SCAN.format(day=day))


def _history(names: dict[str, str]) -> Board:
    df, skipped = _past(tuple((str(p), p.stat().st_mtime_ns) for p in _signal_files()[1:]))
    for name, error in skipped:
        st.warning(guide.SIGNALS_SKIPPED.format(file=name, error=error))
    days = sorted(set(df["date"].astype(str)))
    span = f"{days[0]} ～ {days[-1]}" if len(days) > 1 else "".join(days)
    return Board(_signal_rows(df, names), span, guide.TABLE_HINTS["signal"], guide.SIGNALS_NONE_HISTORY)


@st.cache_data(show_spinner=False, max_entries=4)
def _past(files: Sequence[tuple[str, int]]) -> tuple[pd.DataFrame, list[tuple[str, str]]]:
    """files 里带着修改时间，哪天的重跑过就会重新读。"""
    frames, skipped = [], []
    for path, _mtime in files:
        try:
            frames.append(_read(Path(path)))
        except (ValueError, OSError) as e:
            skipped.append((Path(path).name, type(e).__name__))
    frames = [f for f in frames if len(f)] or frames[:1]
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "symbol", "strategy"])
    return df, skipped


def _signal_rows(df: pd.DataFrame, names: dict[str, str]) -> pd.DataFrame:
    """查不到名字的留空，不写“—”：记账表单会把“—”当成股票名填进去。"""
    return df.assign(name=[names.get(s) for s in df["symbol"]], strategies=[[k] for k in df["strategy"]])


def _only(rows: pd.DataFrame, strategy: str) -> pd.DataFrame:
    """strategy 一列换成筛中的那个，图上的线和“记一笔”的来源才跟筛选一致。"""
    if not strategy:
        return rows
    return rows[[strategy in keys for keys in rows["strategies"]]].assign(strategy=strategy)


def _ordered(rows: pd.DataFrame, view: str) -> pd.DataFrame:
    column, down = st.session_state.get(ORDER_KEY, {}).get(view, ("", False))
    if column in rows.columns:
        rows = rows.sort_values(column, ascending=not down, kind="stable")
    return rows.reset_index(drop=True)


def _scope(view: str) -> str:
    return ui.scan_scope_pill(ui.latest_scan()) if view == SCAN else ""


def _nothing(view: str, board: Board) -> None:
    st.write(board.empty)
    if view == TRACK and _signal_files():
        st.page_link(ui.page_ref("universe"), label=guide.SIGNALS_TO_POOL, icon=":material/list:")


def _ids(rows: pd.DataFrame) -> list[tuple]:
    return list(zip(*(rows[c].astype(str) for c in ("date", "symbol", "strategy", "action") if c in rows.columns)))


def _list(view: str, rows: pd.DataFrame) -> int:
    """画清单，返回现在看的是第几行。"""
    ids, key = _ids(rows), list_key(view)
    picked = st.session_state.get(PICKED_KEY, {}).get(view)
    at = ids.index(picked) if picked in ids else 0
    _tick(view, at)
    table, config = _table(view, rows)
    ordered = st.session_state.get(ORDER_KEY, {}).get(view)
    if ordered and ordered[0] in config:
        column, down = ordered
        config[column] = {**config[column], "label": f"{config[column]['label']} {'↓' if down else '↑'}"}
    first_down = {c for c in rows.columns if c == "date" or pd.api.types.is_numeric_dtype(rows[c])}
    st.dataframe(fmt.direction_styler(table, ("action", "pct_chg")), width="stretch", height="stretch",
                 hide_index=True, column_config=config, placeholder=fmt.MISSING, key=key,
                 on_select=lambda: _on_select(view, ids, at, set(rows.columns), first_down),
                 # 带上 single-column：点表头就由这里来排序。让表格自己排的话，“下一只”的次序会和眼前的不一样。
                 selection_mode=["single-row-required", "single-cell", "single-column"])
    return at


def _tick(view: str, at: int) -> None:
    """让表格里打勾的是第 at 行。格子要一起设，表格才会滚到那一行。"""
    key = list_key(view)
    chosen = (st.session_state.get(key) or {}).get("selection") or {"rows": [0], "columns": [], "cells": []}
    cells = chosen["cells"]
    if chosen["rows"] == [at] and not chosen["columns"] and (not cells or cells[0][0] == at):
        return
    column = cells[0][1] if cells else "name"
    if chosen["columns"] and cells and cells[0][0] == at:
        # 连点表头时，发的和上次一样浏览器就不理，那一列会一直选着，再点没有反应。所以换一格。
        column = next(c for c in (*chosen["columns"], *COLUMNS[view]) if c != column)
    st.session_state[key] = {"selection": {"rows": [at], "columns": [], "cells": [(at, column)]}}


def _on_select(view: str, ids: Sequence[tuple], at: int, columns: set[str], first_down: set[str]) -> None:
    """后面几个参数都是画表那一轮的：点击只带行号，文件在这中间换过的话，现取会取到另一只。"""
    chosen = st.session_state[list_key(view)]["selection"]
    if chosen["columns"]:
        if (column := chosen["columns"][0]) in columns:
            _order_by(view, column, column in first_down)
        return
    rows, cells = chosen["rows"], chosen["cells"]
    row = rows[0] if rows and rows[0] != at else cells[0][0] if cells else at
    # 没换行就什么都不动：点“下一只”时这里也会被叫到，改了会把它冲掉。
    if row != at and 0 <= row < len(ids):
        _look_at(view, ids[row])


def _order_by(view: str, column: str, down_first: bool) -> None:
    """头一次点，数字和日期从大到小、文字从前到后；再点一次倒过来，第三次回到原来的次序。"""
    orders = st.session_state.setdefault(ORDER_KEY, {})
    if (now := orders.get(view)) is None or now[0] != column:
        orders[view] = (column, down_first)
    elif now[1] == down_first:
        orders[view] = (column, not down_first)
    else:
        del orders[view]
    _start_over(view)


def _look_at(view: str, row_id: tuple) -> None:
    st.session_state.setdefault(PICKED_KEY, {})[view] = row_id


def _start_over(view: str) -> None:
    st.session_state.get(PICKED_KEY, {}).pop(view, None)


def _table(view: str, rows: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    if view == SCAN:
        table, config = fmt.scan_display(rows), fmt.scan_column_config()
        try:
            mine = set(pool.current(ui.CONFIG_PATH))
        except pool.CONFIG_ERRORS as e:
            st.caption(guide.SIGNALS_NO_POOL.format(error=f"{type(e).__name__}: {e}"))
        else:
            table[IN_POOL] = ["✓" if s in mine else "" for s in table["symbol"]]
            config[IN_POOL] = st.column_config.TextColumn("在池里", help=guide.SIGNALS_IN_POOL_HELP)
    else:
        table, config = fmt.for_display(rows), fmt.signal_column_config()
    shown = [c for c in COLUMNS[view] if c in table.columns]
    return table[shown], {c: {**config[c], "width": WIDTHS[c]} for c in shown}


def _flipper(view: str, rows: pd.DataFrame, at: int, names: dict[str, str]) -> None:
    ids, symbols = _ids(rows), rows["symbol"].tolist()
    kline_panel.flipper(at, len(rows), keys=(PREV_KEY, NEXT_KEY), go=lambda k: _look_at(view, ids[k]),
                        tip=lambda k: fmt.symbol_label(symbols[k], names.get(symbols[k])))


def _chart(view: str, rows: pd.DataFrame, at: int, strategy: str, names: dict[str, str]) -> None:
    row = rows.iloc[at]
    symbol = str(row["symbol"])
    try:
        stock, problem = kline_panel.load(symbol), ""
    except RuntimeError as e:
        stock, problem = None, str(e)
    st.html(kline_panel.quote(stock, names, help_align="end") if stock
            else theme.quote(names.get(symbol) or symbol, symbol))
    rules = kline_panel.rules()
    reported = [k for k in row["strategies"] if k in rules]
    shown = str(row["strategy"])
    if reported:
        shown = st.segmented_control(
            guide.SIGNALS_SHOWN_LABEL, reported, format_func=strategy_label, required=True,
            default=shown if shown in reported else reported[0], key=shown_key(view, symbol, strategy),
            label_visibility="collapsed")
    if stock is None:
        st.info(problem or guide.KLINE_NO_BARS.format(name=fmt.symbol_label(symbol, names.get(symbol))))
    else:
        kline_panel.draw(stock, kline_panel.view(stock, rules.get(shown)), strategy=shown,
                         around=schema.parse_date(row["date"]), reserve=RESERVE, key=CHART_KEY,
                         flip=(PREV_KEY, NEXT_KEY))
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        kline_panel.pool_button(symbol, ADD_KEY, scanned=view == SCAN)
        # 在图上切到了哪个策略，记账的来源、大图看的就是哪个。
        rows = rows.assign(strategy=[shown if i == at else k for i, k in enumerate(rows["strategy"])])
        prefills = journal_ui.prefills(rows, names)
        st.button(guide.KLINE_RECORD, key=RECORD_KEY, icon=":material/edit_note:",
                  help=guide.KLINE_RECORD_HELP, on_click=journal_ui.request_entry, args=(prefills[at],))
        st.button(guide.SIGNALS_OPEN, key=OPEN_KEY, icon=":material/open_in_full:",
                  help=guide.SIGNALS_OPEN_HELP, on_click=chart_link.open_chart,
                  args=(guide.SIGNALS_VIEWS[view], rows["symbol"].tolist(), at),
                  kwargs={"prefills": prefills, "days": rows["date"].astype(str).tolist()})
