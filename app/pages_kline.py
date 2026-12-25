from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

import pandas as pd
import streamlit as st

import chart_link
import guide
import journal_ui
import kline_panel
import pool
import theme
import ui
from quant.data.pipeline import last_close
from quant.data.symbols import load_symbols
from quant.journal import schema
from quant.report import fmt, kline
from quant.strategy import strategy_label

SYMBOL_KEY = "kline_symbol"
STRATEGY_KEY = "kline_strategy"
FREQ_KEY = "kline_freq"
ADJUST_KEY = "kline_adjust"
PREV_KEY = "kline_prev"
NEXT_KEY = "kline_next"
ADD_KEY = "kline_add"
RECORD_KEY = "kline_record"
RUN_BOX_KEY = "kline_run_box"

_CODE = re.compile(r"\d{6}")


def page_kline() -> None:
    ui.page_head("个股K线")
    pool.show_flash()
    symbols = _cached_symbols(ui.CACHE_DIR)
    if not symbols:
        st.info(guide.EMPTY_STATES["kline"])
        return
    names = ui.symbol_names()
    sym = _symbol(symbols)
    if sym not in symbols:
        st.warning(guide.KLINE_NO_BARS.format(name=fmt.symbol_label(sym, names.get(sym)))
                   if _CODE.fullmatch(sym) else guide.KLINE_BAD_CODE.format(code=sym))
        return
    try:
        stock = kline_panel.load(sym)
    except RuntimeError as e:
        st.error(str(e))
        return
    if stock is None:
        st.error(guide.KLINE_NO_BARS.format(name=fmt.symbol_label(sym, names.get(sym))))
        return

    with _row_ending_right():
        st.html(_quote(stock, names))
        with st.container(horizontal=True, width="content", vertical_alignment="center"):
            _flipper(sym, symbols, names)
            _pool_button(sym)
            st.button(guide.KLINE_RECORD, key=RECORD_KEY, icon=":material/edit_note:",
                      help=guide.KLINE_RECORD_HELP, on_click=journal_ui.request_entry,
                      args=(_prefill(sym, names),))

    rules = kline_panel.rules()
    _follow(stock, rules)
    # 四个直接排在一行里，不要再分组：1024 宽放不下时，正好折成「策略、回测」「周期、复权」两行。
    with st.container(horizontal=True, vertical_alignment="center"):
        strategy = _switch("策略", {k: strategy_label(k) for k in rules}, STRATEGY_KEY) if rules else ""
        run = _pick_run(sym, strategy)
        freq = _switch("周期", {k: name for k, (name, _) in kline.FREQS.items()}, FREQ_KEY)
        adjusted = _switch("复权", kline.ADJUSTS, ADJUST_KEY) != "raw"

    rule = rules.get(strategy)
    trades = None
    if run is not None:
        rule = kline_panel.rule_of_run(run) or rule
        trades = _run_trades(run, sym)
    if stock.position:
        st.html(theme.fact_row("", _holding_facts(stock)))
    if trades is not None:
        st.html(theme.fact_row("", _run_facts(trades)))
    kline_panel.draw(stock, kline_panel.view(stock, rule), strategy=strategy, freq=freq,
                     adjusted=adjusted, run_trades=trades,
                     around=schema.parse_date(st.query_params.get(chart_link.DAY_PARAM)))


def _row_ending_right():
    return st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center")


def _switch(label: str, options: dict[str, str], key: str) -> str:
    return st.segmented_control(label, list(options), format_func=options.__getitem__,
                                default=next(iter(options)), required=True, key=key,
                                label_visibility="collapsed", persist_state="session")


def _cached_symbols(cache_dir: Path) -> list[str]:
    """只看文件名，不读内容：目录里有三千来个行情文件。"""
    return sorted(p.stem for p in Path(cache_dir).glob("*.parquet") if _CODE.fullmatch(p.stem))


def _symbol(symbols: Sequence[str]) -> str:
    """看哪只由网址说了算；网址里没写，就接着看上一次那只。"""
    sym = st.query_params.get(chart_link.SYMBOL_PARAM, "").strip()
    if not sym:
        last = st.session_state.get(SYMBOL_KEY)
        sym = last if last in symbols else _default_symbol(symbols)
        st.query_params[chart_link.SYMBOL_PARAM] = sym
    if sym in symbols:
        st.session_state[SYMBOL_KEY] = sym
    return sym


def _default_symbol(symbols: Sequence[str]) -> str:
    try:
        wanted = pool.current(ui.CONFIG_PATH)
    except pool.CONFIG_ERRORS:
        wanted = ()
    return next((s for s in wanted if s in symbols), symbols[0])


def _quote(stock: kline_panel.Stock, names: dict[str, str]) -> str:
    close = last_close(stock.raw)
    change = stock.bars["adj_close"].pct_change().iloc[-1]
    # 停牌的票，收盘价和涨跌是停牌前那一天的。
    asof = guide.KLINE_ASOF if close.day == close.updated else guide.KLINE_SUSPENDED
    return theme.quote(names.get(stock.symbol) or stock.symbol, stock.symbol,
                       kline.price_text(close.price), fmt.fmt_pct(change), fmt.signed_color(change),
                       theme.pill(asof.format(day=f"{close.updated:%Y-%m-%d}"), "idle"),
                       help=guide.KLINE_CHART_HELP)


def _follow(stock: kline_panel.Stock, rules: dict[str, kline_panel.Rule]) -> None:
    """换了一只票、或者从别的表点过来，就换到该看的那个策略；之后使用者自己切的不去动它。"""
    if st.session_state.get(chart_link.FOLLOWED_KEY) == stock.symbol:
        return
    st.session_state[chart_link.FOLLOWED_KEY] = stock.symbol
    click = chart_link.clicked()
    bought = stock.records[stock.records["kind"] == "buy"]["source"].tolist() if stock.position else []
    asked = (kline_panel.strategy_of_run(click.run) if stock.symbol in click.symbols else "",
             (click.prefills.get(stock.symbol) or {}).get("source"), *bought[-1:])
    if (found := next((k for k in asked if k in rules), None)) is not None:
        st.session_state[STRATEGY_KEY] = found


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

    def button(label: str, key: str, target: int, shortcut: str) -> None:
        there = 0 <= target < len(listed)
        tip = fmt.symbol_label(listed[target], names.get(listed[target])) if there else ""
        st.button(label, key=key, disabled=not there, on_click=_show, shortcut=shortcut,
                  args=(listed[target],) if there else (),
                  help=guide.KLINE_FLIP_HELP.format(list=title, name=tip) if there else None)

    button(guide.KLINE_PREV, PREV_KEY, at - 1, "Left")
    st.html(theme.pager(at + 1, len(listed)), width="content")
    button(guide.KLINE_NEXT, NEXT_KEY, at + 1, "Right")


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


def _show(sym: str) -> None:
    st.query_params[chart_link.SYMBOL_PARAM] = sym
    st.query_params.pop(chart_link.DAY_PARAM, None)


def _pick_run(sym: str, strategy: str) -> Path | None:
    every = ui.list_runs()
    # 标题要拿全部回测一起算：只算列出来的，组号会和「回测报告」页对不上。
    titles = {r.name: title for r, title in ui.run_titles(every).items()}
    runs = {r.name: r for r in every if sym in ui.run_symbols(r)
            and strategy in ("", kline_panel.strategy_of_run(r.name))}
    picked = st.session_state.get(chart_link.RUN_KEY)
    if picked not in runs:
        picked = st.session_state[chart_link.RUN_KEY] = ""

    def title(name: str) -> str:
        return titles[name].removeprefix(f"{strategy_label(strategy)} ") if name else guide.KLINE_RUN_NONE

    label = guide.KLINE_RUN_ON.format(when=_run_when(picked)) if picked else guide.KLINE_RUN
    with st.popover(label, key=RUN_BOX_KEY, disabled=not runs, help=None if runs else guide.KLINE_RUN_ABSENT):
        # 列多了就在框里滚，不让它把整张图盖住：选的时候要看得见图在变。
        with st.container(height=240 if len(runs) > 9 else "content", border=False):
            picked = st.radio(guide.KLINE_RUN, ["", *runs], format_func=title, key=chart_link.RUN_KEY,
                              label_visibility="collapsed", persist_state="session")
    return runs.get(picked)


def _run_when(name: str) -> str:
    stamp = ui.RUN_STAMP.search(name)
    return fmt.run_stamp_label(stamp.group(1)) if stamp else name


def _run_trades(run: Path, sym: str) -> pd.DataFrame | None:
    try:
        trades = pd.read_csv(run / "trades.csv", dtype={"symbol": str})
    except (ValueError, OSError):
        st.error(f"这次回测（{fmt.run_label(run.name)}）的成交记录读不出来，多半是中途被打断。"
                 f"重跑一次回测即可；若它一直出现，删掉结果目录 `{run.name}`。")
        return None
    return trades[trades["symbol"].astype(str).str.zfill(6) == sym]


def _run_facts(rows: pd.DataFrame) -> list[theme.Fact]:
    s = fmt.symbol_trade_summary(rows)
    return [(guide.KLINE_RUN_TRADES, guide.KLINE_RUN_COUNTS.format(buy=s["n_buy"], sell=s["n_sell"]), None),
            (guide.KLINE_RUN_PNL, fmt.fmt_amount(s["pnl"]), fmt.signed_color(s["pnl"]))]


def _holding_facts(stock: kline_panel.Stock) -> list[theme.Fact]:
    position, stop = stock.position, stock.stop
    floating = last_close(stock.raw).price * position.shares - position.cost
    return [
        (guide.KLINE_HOLDING,
         guide.KLINE_HOLDING_SHARES.format(n=journal_ui.exact(position.shares, least=0)), None),
        (guide.KLINE_HOLDING_COST, kline.price_text(position.unit_cost), None),
        (guide.KLINE_HOLDING_STOP,
         kline.price_text(stop.stop) if stop else journal_ui.STOP_UNSET, None),
        (guide.KLINE_HOLDING_FLOATING,
         f"{fmt.fmt_amount(floating, decimals=2)}（{fmt.fmt_pct(floating / position.cost)}）",
         fmt.signed_color(floating)),
    ]
