from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

import chart_link
import guide
import journal_ui
import kline_view
import pool
import theme
import ui
from quant.backtest.portfolio import Trade
from quant.config import load_settings
from quant.data.cache import BarCache
from quant.data.pipeline import last_close, prepare_bars
from quant.data.symbols import load_symbols
from quant.journal import pnl, schema, stops, store
from quant.report import charts, fmt, palette
from quant.signal import scan_meta
from quant.strategy import build_strategies, strategy_label

SYMBOL_KEY = "kline_symbol"
ASKED_KEY = "kline_symbol_asked"
FREQ_KEY = "kline_freq"
SPAN_KEY = "kline_span"
PREV_KEY = "kline_prev"
NEXT_KEY = "kline_next"
LATEST_KEY = "kline_latest"
ADD_KEY = "kline_add"
RECORD_KEY = "kline_record"

_CODE = re.compile(r"\d{6}")


def page_kline() -> None:
    ui.page_head("个股K线")
    pool.show_flash()
    symbols = _cached_symbols(ui.CACHE_DIR)
    if not symbols:
        st.info(guide.EMPTY_STATES["kline"])
        return
    names = ui.symbol_names()
    pick, overlay = st.columns([1, 1], vertical_alignment="bottom")
    with pick:
        sym = _pick_symbol(symbols, names)
    if sym is None:
        _explain_nothing_shown(symbols, names)
        return
    with overlay:
        run = _pick_run(sym)
    with _row_ending_right():
        with st.container(horizontal=True):
            freq = _switch("周期", charts.KLINE_FREQS, FREQ_KEY)
            span = _switch("显示最近", charts.KLINE_SPANS, SPAN_KEY)
        with st.container(horizontal=True, width="content"):
            _pool_button(sym)
            st.button(guide.KLINE_RECORD, key=RECORD_KEY, icon=":material/edit_note:",
                      help=guide.KLINE_RECORD_HELP, on_click=journal_ui.request_entry,
                      args=(_prefill(sym, names),))
    try:
        raw = BarCache(ui.CACHE_DIR).load(sym)
    except RuntimeError as e:
        st.error(str(e))
        return
    df = prepare_bars(raw)[0] if raw is not None and len(raw) else None
    if df is None or df.empty:
        st.error(guide.KLINE_NO_BARS.format(name=fmt.symbol_label(sym, names.get(sym))))
        return
    updated = raw.index.max()
    with _row_ending_right():
        st.html(theme.section(fmt.symbol_label(sym, names.get(sym)),
                              theme.pill(guide.KLINE_ASOF.format(day=f"{updated:%Y-%m-%d}"), "idle"),
                              help=guide.KLINE_CHART_HELP, help_wide=True))
        _flipper(sym, symbols, names)
    day = _far_day(df, freq, span)
    if day:
        # 单独占一行，不和翻页按钮挤在一起：窄窗口里会把它们挤到下一行，点掉之后又跳回来。
        note, action = st.columns([4, 1], vertical_alignment="center")
        note.html(theme.notice(guide.KLINE_AROUND.format(day=day)))
        with action.container(horizontal=True, horizontal_alignment="right"):
            st.button(guide.KLINE_LATEST, key=LATEST_KEY, type="tertiary",
                      icon=":material/last_page:", on_click=_forget_day)
    # 回测的四张小卡片排在翻页按钮下面：只有回测过的票才有，排在上面的话翻着翻着按钮会挪位置。
    trades = _run_trades(run, sym) if run else []
    records = _records(sym)
    position = next((p for p in pnl.compute_pnl(records).positions if p.shares > 0), None)
    stop = stops.check(position, raw) if position else None
    if position:
        st.html(theme.fact_row("", _holding_facts(position, stop, last_close(raw).price)))
    fig = charts.kline_chart(df, trades, sym, freq=freq, span=span, lines=_lines(df),
                             signals=_signal_marks(sym), own=_own_trades(records),
                             levels=_holding_levels(position, stop), around=day, volume=True,
                             show_title=False)
    kline_view.render(fig, config=charts.KLINE_CONFIG, bg=palette.SURFACE)


def _far_day(df: pd.DataFrame, freq: str, span: str) -> date | None:
    """从某一笔成交点过来时，图要停在哪一天；最近这一段里就看得到的，不用停。"""
    day = schema.parse_date(st.query_params.get(chart_link.DAY_PARAM))
    return None if day is None or charts.in_latest_window(df, day, freq=freq, span=span) else day


def _forget_day() -> None:
    st.query_params.pop(chart_link.DAY_PARAM, None)


def _row_ending_right():
    return st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="bottom")


def _switch(label: str, options: dict[str, tuple], key: str) -> str:
    return st.segmented_control(label, list(options), format_func=lambda k: options[k][0],
                                default=next(iter(options)), required=True, key=key,
                                label_visibility="collapsed", persist_state="session")


def _prefill(sym: str, names: dict[str, str]) -> dict:
    """从信号表点过来的，与那张表里的「记一笔」填得一样。"""
    return dict(chart_link.clicked().prefills.get(sym)
                or {"symbol": sym, "name": names.get(sym, ""), "why": journal_ui.FROM_CHART})


def _pool_button(sym: str) -> None:
    try:
        inside = sym in pool.current(ui.CONFIG_PATH)
    except pool.CONFIG_ERRORS:
        return
    st.button(guide.KLINE_IN_POOL if inside else guide.KLINE_ADD, key=ADD_KEY,
              icon=":material/check:" if inside else ":material/add:", disabled=inside,
              help=guide.POOL_ADD_HELP, on_click=_add_to_pool, args=(sym,))


def _add_to_pool(sym: str) -> None:
    try:
        local = load_symbols(ui.SYMBOLS_PATH)
        if local is None:
            pool.flash("error", guide.POOL_NO_LISTING.format(symbol=sym))
            return
        pool.flash("ok", pool.add(sym, config_path=ui.CONFIG_PATH, allowed=set(local[0]["symbol"])))
    except pool.WRITE_ERRORS as e:
        pool.flash("error", f"加入 {sym} 失败：{e}")


def _flipper(sym: str, symbols: list[str], names: dict[str, str]) -> None:
    title, listed = _flip_list(sym, symbols)
    if not listed:
        return
    at = listed.index(sym)

    def button(label: str, key: str, target: int) -> None:
        there = 0 <= target < len(listed)
        tip = fmt.symbol_label(listed[target], names.get(listed[target])) if there else ""
        st.button(label, key=key, disabled=not there, on_click=_flip_to,
                  args=(listed[target],) if there else (),
                  help=guide.KLINE_FLIP_HELP.format(list=title, name=tip) if there else None)

    with st.container(horizontal=True, width="content", vertical_alignment="center"):
        button(guide.KLINE_PREV, PREV_KEY, at - 1)
        st.html(theme.pager(at + 1, len(listed)), width="content")
        button(guide.KLINE_NEXT, NEXT_KEY, at + 1)


def _flip_list(sym: str, symbols: list[str]) -> tuple[str, list[str]]:
    """从哪张表点过来就翻哪张表，不在那张表里就翻信号池。"""
    lists = [(chart_link.clicked().title, chart_link.clicked().symbols)]
    try:
        lists.append((guide.KLINE_LIST_POOL, pool.current(ui.CONFIG_PATH)))
    except pool.CONFIG_ERRORS:
        pass
    have = set(symbols)
    for title, listed in lists:
        shown = [s for s in listed if s in have]
        if sym in shown and len(shown) > 1:
            return title, shown
    return "", []


def _flip_to(sym: str) -> None:
    st.session_state[SYMBOL_KEY] = sym


def _cached_symbols(cache_dir: Path) -> list[str]:
    """只看文件名，不读内容：目录里有三千来个行情文件。"""
    return sorted(p.stem for p in Path(cache_dir).glob("*.parquet") if _CODE.fullmatch(p.stem))


def _default_symbol(symbols: Sequence[str]) -> str:
    try:
        wanted = pool.current(ui.CONFIG_PATH)
    except pool.CONFIG_ERRORS:
        wanted = ()
    have = set(symbols)
    return next((s for s in wanted if s in have), symbols[0])


def _pick_symbol(symbols: list[str], names: dict[str, str]) -> str | None:
    asked = st.query_params.get(chart_link.SYMBOL_PARAM, "").strip()
    # 只在网址真的换了一只时才听它的：每轮都听，选择框里刚选的会被旧网址盖回去。
    if SYMBOL_KEY not in st.session_state or (
            asked and asked != st.session_state.get(ASKED_KEY)):
        st.session_state[SYMBOL_KEY] = (asked if asked in set(symbols)
                                        else None if asked else _default_symbol(symbols))
    sym = st.selectbox("股票", symbols, index=None, key=SYMBOL_KEY,
                       format_func=lambda s: fmt.symbol_label(s, names.get(s)),
                       placeholder=guide.KLINE_PICK_PLACEHOLDER, persist_state="session")
    if sym is not None and sym != asked:
        st.query_params[chart_link.SYMBOL_PARAM] = asked = sym
        _forget_day()
    st.session_state[ASKED_KEY] = asked
    return sym


def _explain_nothing_shown(symbols: list[str], names: dict[str, str]) -> None:
    asked = st.session_state[ASKED_KEY]
    if not asked or asked in set(symbols):
        return
    st.warning(guide.KLINE_NO_BARS.format(name=fmt.symbol_label(asked, names.get(asked)))
               if _CODE.fullmatch(asked) else guide.KLINE_BAD_CODE.format(code=asked))


def _pick_run(sym: str) -> Path | None:
    every = ui.list_runs()
    # 标题要拿全部回测一起算：只算用到这只票的，组号会和「回测报告」页对不上。
    titles = {r.name: title for r, title in ui.run_titles(every).items()}
    runs = {r.name: r for r in every if sym in ui.run_symbols(r)}
    picked = st.selectbox("叠加回测买卖点", list(runs), index=None, key=chart_link.RUN_KEY,
                          format_func=titles.__getitem__, disabled=not runs,
                          placeholder=guide.KLINE_RUN_NONE if runs else guide.KLINE_RUN_ABSENT,
                          help=guide.KLINE_RUN_HELP, persist_state="session")
    return runs.get(picked)


def _run_trades(run: Path, sym: str) -> list[Trade]:
    try:
        trades = pd.read_csv(run / "trades.csv", dtype={"symbol": str})
    except (ValueError, OSError):
        st.error(f"这次回测（{fmt.run_label(run.name)}）的成交记录读不出来，多半是中途被打断。"
                 f"重跑一次回测即可；若它一直出现，删掉结果目录 `{run.name}`。")
        return []
    rows = trades[trades["symbol"].astype(str).str.zfill(6) == sym]
    _symbol_summary(rows)
    return [Trade(r.symbol, r.action, pd.Timestamp(r.date), r.price, r.shares, r.commission)
            for r in rows.itertuples()]


def _symbol_summary(rows: pd.DataFrame) -> None:
    s = fmt.symbol_trade_summary(rows)
    cards = (("成交笔数", str(s["n_trades"]), None),
             ("买入笔数", str(s["n_buy"]), None),
             ("卖出笔数", str(s["n_sell"]), None),
             ("已平仓盈亏", fmt.fmt_amount(s["pnl"]), fmt.signed_color(s["pnl"])))
    for col, (label, value, color) in zip(st.columns([2, 2, 2, 3]), cards):  # 盈亏有七八位数
        col.html(theme.metric(label, value, color))


def _records(sym: str) -> pd.DataFrame:
    try:
        trades = store.load_trades(ui.JOURNAL_PATH)
    except RuntimeError:
        return pd.DataFrame(columns=schema.COLUMNS)  # 首页和「持仓与盈亏」页会说账本读不出来
    return trades[trades["symbol"].astype(str).str.strip() == sym]


def _own_trades(records: pd.DataFrame) -> list[Trade]:
    out = []
    for row in records.to_dict("records"):
        day = schema.parse_date(row["date"])
        shares, price = schema.to_number(row["shares"]), schema.to_number(row["price"])
        if row["kind"] in journal_ui.TRADE_KINDS and day and (shares or 0) > 0 and (price or 0) > 0:
            out.append(Trade(row["symbol"], row["kind"], pd.Timestamp(day), price, shares, 0.0))
    return out


def _holding_facts(position: pnl.Position, stop: stops.StopCheck | None,
                   price: float) -> list[theme.Fact]:
    floating = price * position.shares - position.cost
    return [
        (guide.KLINE_HOLDING,
         guide.KLINE_HOLDING_SHARES.format(n=journal_ui.exact(position.shares, least=0)), None),
        (guide.KLINE_HOLDING_COST, charts.price_text(position.unit_cost), None),
        (guide.KLINE_HOLDING_STOP,
         charts.price_text(stop.stop) if stop else journal_ui.STOP_UNSET, None),
        (guide.KLINE_HOLDING_FLOATING,
         f"{fmt.fmt_amount(floating, decimals=2)}（{fmt.fmt_pct(floating / position.cost)}）",
         fmt.signed_color(floating)),
    ]


def _holding_levels(position: pnl.Position | None,
                    stop: stops.StopCheck | None) -> list[charts.PriceLevel]:
    levels = []
    if position:
        levels.append(charts.PriceLevel(guide.KLINE_COST_LINE, position.unit_cost, palette.PRIMARY))
    if stop:
        levels.append(charts.PriceLevel(guide.KLINE_STOP_LINE, stop.stop, palette.TEXT))
    return levels


def _lines(df: pd.DataFrame) -> list[charts.PriceLine]:
    try:
        strategies = build_strategies(load_settings(ui.CONFIG_PATH).strategies)
    except pool.CONFIG_ERRORS as e:
        st.warning(f"读不到策略参数（{type(e).__name__}: {e}），均线和通道暂时不画。")
        return []
    return charts.strategy_lines(df, strategies)


def _signal_marks(sym: str) -> list[charts.SignalMark]:
    marks = []
    for folder, source in (("scan", "全市场扫描"), ("signals", "信号跟踪")):
        files = tuple((str(p), p.stat().st_mtime_ns)
                      for p in sorted((ui.OUTPUT / folder).glob("*.csv"))
                      if scan_meta.is_day(p.stem[:10]))
        reported = _reported(files)
        rows = reported[reported["symbol"] == sym]
        for (day, action), group in rows.groupby(["date", "action"]):
            labels = "、".join(strategy_label(k) for k in fmt.strategy_order(group["strategy"]))
            marks.append(charts.SignalMark(day, action, f"{labels}（{source}）"))
    return marks


@st.cache_data(show_spinner=False, max_entries=8)
def _reported(files: tuple[tuple[str, int], ...]) -> pd.DataFrame:
    """files 里带着修改时间，重跑过扫描就会重新读。"""
    columns = ["date", "symbol", "strategy", "action"]
    frames = []
    for path, _mtime in files:
        try:
            df = pd.read_csv(path, dtype=str)
        except (ValueError, OSError):
            continue
        if {"date", "symbol", "strategy"} <= set(df.columns):
            # 扫描只报买入，文件里没有方向这一列。
            frames.append(df.assign(action=df.get("action", "BUY"))[columns])
    if not frames:
        return pd.DataFrame(columns=columns)
    out = pd.concat(frames, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"], errors="coerce")
    out["action"] = out["action"].str.lower()
    return out.dropna(subset=["date", "strategy"])
