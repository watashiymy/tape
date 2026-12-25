"""一张 K 线图要用的东西都在这里备齐，「个股K线」和「信号」两页共用。"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

import guide
import journal_ui
import kline_view
import pool
import theme
import ui
from quant.config import OverlaysCfg, load_overlays, load_settings
from quant.data.cache import BarCache
from quant.data.pipeline import last_close, prepare_bars
from quant.data.symbols import load_symbols
from quant.journal import pnl, schema, stops, store
from quant.report import fmt, kline, palette
from quant.signal import scan_meta
from quant.strategy import REGISTRY, build_strategies, strategy_label
from quant.strategy.base import Strategy

RESERVE = 24


@dataclass(frozen=True)
class Stock:
    symbol: str
    raw: pd.DataFrame
    bars: pd.DataFrame
    records: pd.DataFrame
    position: pnl.Position | None
    stop: stops.StopCheck | None


@dataclass(frozen=True)
class Rule:
    strategy: Strategy
    overlays: OverlaysCfg


def load(symbol: str) -> Stock | None:
    """本地没有行情的返回 None；行情文件读不出来时抛 RuntimeError。"""
    raw = BarCache(ui.CACHE_DIR).load(symbol)
    bars = prepare_bars(raw)[0] if raw is not None and len(raw) else None
    if bars is None or bars.empty:
        return None
    records = _records(symbol)
    position = next((p for p in pnl.compute_pnl(records).positions if p.shares > 0), None)
    return Stock(symbol, raw, bars, records, position,
                 stops.check(position, raw) if position else None)


def rules() -> dict[str, Rule]:
    try:
        settings = load_settings(ui.CONFIG_PATH)
        return {s.name: Rule(s, settings.overlays) for s in build_strategies(settings.strategies)}
    except pool.CONFIG_ERRORS as e:
        st.warning(guide.KLINE_NO_RULES.format(error=f"{type(e).__name__}: {e}"))
        return {}


def strategy_of_run(name: str) -> str:
    stamp = ui.RUN_STAMP.search(name)
    return name[:stamp.start()] if stamp else ""


def rule_of_run(run: Path) -> Rule | None:
    """那次回测当时的参数。现在的设置改过之后，拿现在的线去对旧的买卖点会对不上。"""
    key, snapshot = strategy_of_run(run.name), ui.run_snapshot(run)
    try:
        return Rule(REGISTRY[key](**snapshot["strategies"][key]),
                    load_overlays(snapshot.get("overlays")))
    except (KeyError, TypeError, ValueError):
        return None


def view(stock: Stock, rule: Rule | None) -> kline.StrategyView:
    if rule is None:
        return kline.StrategyView()
    return kline.strategy_view(stock.bars, rule.strategy, rule.overlays)


def draw(stock: Stock, view: kline.StrategyView, *, strategy: str = "", freq: str = "D",
         adjusted: bool = True, run_trades: pd.DataFrame | None = None, around: date | None = None,
         reserve: int = RESERVE, key: str = "kline", flip: Sequence[str] = ()) -> None:
    """strategy：只标这个策略报的信号，空着就全标。reserve、flip 见 kline_view.render。"""
    marks = [*_run_marks(run_trades), *_signal_marks(stock.symbol, strategy),
             *_own_marks(stock.records)]
    kline_view.render(kline.spec(stock.bars, key=stock.symbol, freq=freq, adjusted=adjusted,
                                 view=view, marks=marks, levels=_levels(stock), around=around),
                      reserve=reserve, key=key, flip=flip)


def quote(stock: Stock, names: dict[str, str]) -> str:
    close = last_close(stock.raw)
    change = stock.bars["adj_close"].pct_change().iloc[-1]
    # 停牌的票，收盘价和涨跌是停牌前那一天的。
    asof = guide.KLINE_ASOF if close.day == close.updated else guide.KLINE_SUSPENDED
    return theme.quote(names.get(stock.symbol) or stock.symbol, stock.symbol,
                       kline.price_text(close.price), fmt.fmt_pct(change), fmt.signed_color(change),
                       theme.pill(asof.format(day=f"{close.updated:%Y-%m-%d}"), "idle"),
                       help=guide.KLINE_CHART_HELP)


def flipper(at: int, total: int, *, keys: tuple[str, str], tip: Callable[[int], str],
            go: Callable[[int], None]) -> None:
    """上一只、第几只、下一只。tip、go 都收要去的是第几个。"""
    def button(label: str, key: str, target: int, shortcut: str) -> None:
        there = 0 <= target < total
        st.button(label, key=key, disabled=not there, shortcut=shortcut, on_click=go,
                  args=(target,), help=tip(target) if there else None)

    button(guide.KLINE_PREV, keys[0], at - 1, "Left")
    st.html(theme.pager(at + 1, total), width="content")
    button(guide.KLINE_NEXT, keys[1], at + 1, "Right")


def pool_button(symbol: str, key: str, *, scanned: bool = False) -> None:
    """scanned：全市场扫描报出来的票本来就出自可选的范围，不用再拿清单核对。"""
    try:
        inside = symbol in pool.current(ui.CONFIG_PATH)
    except pool.CONFIG_ERRORS:
        return
    st.button(guide.KLINE_IN_POOL if inside else guide.KLINE_ADD, key=key,
              icon=":material/check:" if inside else ":material/add:", disabled=inside,
              help=guide.POOL_ADD_HELP, on_click=_add_to_pool, args=(symbol, scanned))


def _add_to_pool(symbol: str, scanned: bool) -> None:
    try:
        allowed = {symbol}
        if not scanned:
            local = load_symbols(ui.SYMBOLS_PATH)
            if local is None:
                pool.flash("error", guide.POOL_NO_LISTING.format(symbol=symbol))
                return
            allowed = set(local[0]["symbol"])
        pool.flash("ok", pool.add(symbol, config_path=ui.CONFIG_PATH, allowed=allowed))
    except pool.WRITE_ERRORS as e:
        pool.flash("error", f"加入 {symbol} 失败：{e}")


def _records(symbol: str) -> pd.DataFrame:
    try:
        trades = store.load_trades(ui.JOURNAL_PATH)
    except RuntimeError:
        return pd.DataFrame(columns=schema.COLUMNS)  # 首页和「持仓与盈亏」页会说账本读不出来
    return trades[trades["symbol"].astype(str).str.strip() == symbol]


def _own_marks(records: pd.DataFrame) -> list[kline.Mark]:
    out = []
    for row in records.to_dict("records"):
        day = schema.parse_date(row["date"])
        shares, price = schema.to_number(row["shares"]), schema.to_number(row["price"])
        if row["kind"] in journal_ui.TRADE_KINDS and day and (shares or 0) > 0 and (price or 0) > 0:
            out.append(kline.Mark(day, row["kind"], "own", kline.deal_text(day, shares, price)))
    return out


def _run_marks(rows: pd.DataFrame | None) -> list[kline.Mark]:
    if rows is None:
        return []
    return [kline.Mark(pd.Timestamp(r.date), r.action, "run", kline.deal_text(r.date, r.shares, r.price))
            for r in rows.itertuples()]


def _levels(stock: Stock) -> list[kline.Level]:
    """现在的成本和止损只从买入那天画起：画到更早的行情上，会被看成当时的价位。"""
    levels = []
    if stock.position:
        levels.append(kline.Level(guide.KLINE_COST_LINE, stock.position.unit_cost, palette.PRIMARY,
                                  stock.position.since))
    if stock.stop:
        levels.append(kline.Level(guide.KLINE_STOP_LINE, stock.stop.stop, palette.STOP,
                                  stock.position.since))
    return levels


def _signal_marks(symbol: str, strategy: str) -> list[kline.Mark]:
    marks = []
    for folder, source in (("scan", "全市场扫描"), ("signals", "信号跟踪")):
        files = tuple((str(p), p.stat().st_mtime_ns)
                      for p in sorted((ui.OUTPUT / folder).glob("*.csv"))
                      if scan_meta.is_day(p.stem[:10]))
        reported = _reported(files)
        rows = reported[reported["symbol"] == symbol]
        if strategy:
            rows = rows[rows["strategy"] == strategy]
        for (day, action), group in rows.groupby(["date", "action"]):
            names = "、".join(strategy_label(k) for k in fmt.strategy_order(group["strategy"]))
            marks.append(kline.Mark(day, action, "signal", f"{day:%Y-%m-%d}　{names}（{source}）"))
    return marks


@st.cache_data(show_spinner=False, max_entries=8)
def _reported(files: Sequence[tuple[str, int]]) -> pd.DataFrame:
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
