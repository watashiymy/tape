from __future__ import annotations

import re
from collections.abc import Sequence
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
from quant.journal import pnl, schema, stops, store
from quant.report import charts, fmt, palette
from quant.signal import scan_meta
from quant.strategy import build_strategies, strategy_label

SYMBOL_KEY = "kline_symbol"
ASKED_KEY = "kline_symbol_asked"
RUN_KEY = "kline_run"

_CODE = re.compile(r"\d{6}")


def page_kline() -> None:
    ui.page_head("个股K线")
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
    with st.container(horizontal=True, gap="medium"):
        freq = st.radio("周期", list(charts.KLINE_FREQS), horizontal=True, key="kline_freq",
                        width="content", format_func=lambda k: charts.KLINE_FREQS[k][0])
        span = st.radio("显示最近", list(charts.KLINE_SPANS), horizontal=True, key="kline_span",
                        width="content", format_func=lambda k: charts.KLINE_SPANS[k][0])
    try:
        raw = BarCache(ui.CACHE_DIR).load(sym)
    except RuntimeError as e:
        st.error(str(e))
        return
    df = prepare_bars(raw)[0] if raw is not None and len(raw) else None
    if df is None or df.empty:
        st.error(guide.KLINE_NO_BARS.format(name=fmt.symbol_label(sym, names.get(sym))))
        return
    trades = _run_trades(run, sym) if run else []
    updated = raw.index.max()
    st.html(theme.section(fmt.symbol_label(sym, names.get(sym)),
                          theme.pill(guide.KLINE_ASOF.format(day=f"{updated:%Y-%m-%d}"), "idle"),
                          help=guide.KLINE_CHART_HELP, help_wide=True))
    records = _records(sym)
    position = next((p for p in pnl.compute_pnl(records).positions if p.shares > 0), None)
    stop = stops.check(position, raw) if position else None
    if position:
        st.html(theme.fact_row("", _holding_facts(position, stop, last_close(raw).price)))
    fig = charts.kline_chart(df, trades, sym, freq=freq, span=span, lines=_lines(df),
                             signals=_signal_marks(sym), own=_own_trades(records),
                             levels=_holding_levels(position, stop), volume=True, show_title=False)
    kline_view.render(fig, config=charts.KLINE_CONFIG, bg=palette.SURFACE)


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
    picked = st.selectbox("叠加回测买卖点", list(runs), index=None, key=RUN_KEY,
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
    for col, (label, value, color) in zip(st.columns(len(cards)), cards):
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
