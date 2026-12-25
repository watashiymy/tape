from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from functools import partial

import pandas as pd
import streamlit as st

import guide
import journal_ui
import theme
import ui
from quant import market
from quant.data.pipeline import LastClose, last_close
from quant.journal import pnl, stop_seen, stops, store
from quant.market import session
from quant.report import fmt

ASK_KEY = "stop_change_ask"  # 正在给哪只票改止损
PAGE_KEY = "stop_change_page"
NEW_STOP_KEY = "stop_change_price"
FORM_KEY, SAVE_KEY = "stop_change_form", "stop_change_save"
TABLE_CLICK_KEY = "stop_change_click"


@dataclass(frozen=True)
class Holding:
    position: pnl.Position
    quote: LastClose
    stop: stops.StopCheck | None
    alert: dict | None = None  # 跌破了要提醒的才有，是点「知道了」时该记下的那份

    @property
    def symbol(self) -> str:
        return self.position.symbol

    @property
    def label(self) -> str:
        return journal_ui.holding_label(self.position)

    @property
    def floating(self) -> float:
        """浮动盈亏，元。没有行情时是 NaN。"""
        return self.quote.price * self.position.shares - self.position.cost

    @property
    def gain(self) -> float:
        """浮动盈亏占成本多少，0.05 = 5%。"""
        return self.floating / self.position.cost if self.position.cost > 0 else math.nan


def holdings(positions: Iterable[pnl.Position]) -> list[Holding]:
    """最该看的排在前面：跌破的、离止损近的，再往后是没填止损价的，亏得多的在前。"""
    seen = stop_seen.load(ui.ROOT / stop_seen.SEEN_PATH)
    out = []
    for position in positions:
        # 要判：pnl 为了挂告警会留一行 0 股的持仓。
        if not position.lots:
            continue
        bars = journal_ui.bars(position.symbol, ui.CACHE_DIR)
        check = stops.check(position, bars)
        alert = stops.situation(position, bars) if check and check.days_below else None
        if alert and stops.unchanged(seen.get(position.symbol), alert):
            alert = None
        out.append(Holding(position, last_close(bars), check, alert))
    return sorted(out, key=_urgency)


def _urgency(h: Holding) -> tuple[int, float]:
    if h.stop and h.stop.room is not None:
        return 0, h.stop.room
    return 1, h.gain if math.isfinite(h.gain) else math.inf


def load() -> list[Holding]:
    """账本读不出来时抛 RuntimeError。"""
    return holdings(pnl.compute_pnl(store.load_trades(ui.JOURNAL_PATH)).positions)


def ledger_link(why: str, symbol: str, label: str = guide.JOURNAL_FIX_LINK) -> tuple:
    return "journal", label, ":material/edit_note:", journal_ui.link_params(why, symbol)


def notice_rows(held: Sequence[Holding], *, behind: str) -> list[ui.NoticeRow]:
    """一页只能调一次，和 breach_rows 也不能都调：「改止损」的小框由它打开，一轮只许开一个。"""
    _settle(held)
    rows = _breach_rows(held)
    if html := _behind(held, behind):
        rows.append((html,))
    return rows


def breach_rows() -> list[ui.NoticeRow]:
    """给没有持仓数据的页面用。一页只能调一次，原因同 notice_rows。"""
    try:
        held = load()
    except RuntimeError:
        return []  # 首页和「持仓与盈亏」页会说账本读不出来
    _settle(held)
    return _breach_rows(held)


def _breach_rows(held: Sequence[Holding]) -> list[ui.NoticeRow]:
    below = [h for h in held if h.alert]
    return [(theme.notice(_breach_line(h.label, h.stop), help=guide.STOP_BREACH_HELP if h is below[-1] else ""),
             *ledger_link(journal_ui.FROM_STOP, h.symbol), partial(_breach_buttons, h)) for h in below]


def _breach_line(label: str, check: stops.StopCheck) -> str:
    stop = journal_ui.exact(check.stop)
    if check.stop != check.planned:
        stop = guide.STOP_ADJUSTED.format(stop=stop)
    run = (guide.STOP_FIRST_DAY if check.days_below == 1
           else guide.STOP_DAYS_BELOW.format(n=check.days_below))
    return guide.STOP_BREACH.format(name=journal_ui.joined([label]), day=_day(check.day),
                                    close=journal_ui.exact(check.close), stop=stop, run=run)


def _breach_buttons(h: Holding) -> None:
    st.button(guide.STOP_SEEN, key=f"stop_seen_{h.symbol}", type="tertiary", icon=":material/check:",
              help=guide.STOP_SEEN_HELP, on_click=_acknowledge, args=(h,))
    st.button(guide.STOP_CHANGE, key=f"stop_change_{h.symbol}", type="tertiary", icon=":material/tune:",
              on_click=_ask, args=(h,))


def _acknowledge(h: Holding) -> None:
    try:
        stop_seen.remember(h.symbol, h.alert, ui.ROOT / stop_seen.SEEN_PATH)
    except OSError as e:
        journal_ui.flash("error", guide.STOP_SEEN_FAILED.format(why=f"{type(e).__name__}: {e}"))
        return
    journal_ui.flash("ok", guide.STOP_SEEN_DONE.format(name=h.label))


def paint(table: pd.DataFrame, *, directions: bool = True):
    """跌破了的「离止损%」用警告色。directions=False 时盈亏、涨跌不标红绿。"""
    styler = fmt.direction_styler(table, journal_ui.DIRECTION_COLUMNS if directions else ())
    return styler.map(lambda room: f"color: {theme.WARN};" if room < 0 else "", subset=[journal_ui.ROOM_COLUMN])


def stop_column(held: Sequence[Holding]):
    """held 必须与这一轮画出来的表逐行对应：点击只带行号。"""
    return st.column_config.ButtonColumn(
        journal_ui.STOP_COLUMN, help=guide.STOP_COLUMN_HELP,
        on_click=_on_table_click, args=(tuple(held),), key=TABLE_CLICK_KEY)


def _on_table_click(held: Sequence[Holding]) -> None:
    click = st.session_state.get(TABLE_CLICK_KEY)
    if click is not None and 0 <= int(click["row"]) < len(held):
        _ask(held[int(click["row"])])


def _ask(h: Holding) -> None:
    st.session_state[ASK_KEY] = h.symbol
    st.session_state[NEW_STOP_KEY] = h.stop.stop if h.stop else None


def _forget() -> None:
    for key in (ASK_KEY, NEW_STOP_KEY):
        st.session_state.pop(key, None)


def forget_elsewhere(page: str) -> None:
    """每一轮画页面之前调：换过页就撤掉没答完的小框，不然它会在别的页弹出来。"""
    if st.session_state.get(PAGE_KEY) != page:
        _forget()
        st.session_state[PAGE_KEY] = page


def _settle(held: Sequence[Holding]) -> None:
    journal_ui.show_flash()
    asked = st.session_state.get(ASK_KEY)
    holding = next((h for h in held if h.symbol == asked), None)
    # 有一轮没画出小框（账本那一轮读不出来），输入框的值就没有了：不看它的话，小框过后会自己弹出来。
    if holding is None or NEW_STOP_KEY not in st.session_state:
        _forget()
        return
    title = guide.STOP_CHANGE_TITLE.format(name=holding.label)
    st.dialog(title, on_dismiss=_forget)(_change_form)(holding)


def _change_form(h: Holding) -> None:
    price = (guide.STOP_CHANGE_NO_PRICE if h.quote.day is None else
             guide.STOP_CHANGE_CLOSE.format(close=journal_ui.exact(h.quote.price), day=_day(h.quote.day)))
    now = journal_ui.exact(h.stop.stop) if h.stop else journal_ui.STOP_UNSET
    st.html(theme.fact_row("", [(journal_ui.PRICE_COLUMN, price, None), (guide.STOP_CHANGE_NOW, now, None)]))
    lots = len(h.position.lots)
    with st.form(FORM_KEY, border=False):
        typed = st.number_input(
            guide.STOP_CHANGE_NEW if lots == 1 else guide.STOP_CHANGE_NEW_LOTS.format(n=lots),
            value=None, min_value=0.0, step=0.01, format="%.2f", key=NEW_STOP_KEY,
            placeholder=guide.STOP_CHANGE_EMPTY, help=guide.STOP_CHANGE_HELP)
        refused = st.container()
        with st.container(horizontal=True, horizontal_alignment="right"):
            saved = st.form_submit_button(guide.STOP_CHANGE_SAVE, key=SAVE_KEY, type="primary",
                                          icon=":material/save:")
    if not saved:
        return
    if journal_ui.change_stop(h.symbol, typed, path=ui.JOURNAL_PATH, cache_dir=ui.CACHE_DIR):
        _forget()
        st.rerun()
    with refused:
        journal_ui.show_flash()


def _behind(held: Sequence[Holding], sentence: str) -> str:
    now, calendar = market.now(), ui.market_store().load_calendar()
    late: dict[date, list[str]] = {}
    for h in held:
        updated = h.quote.updated
        if updated and session.bars_behind(updated, now, calendar, market.BREADTH_READY):
            late.setdefault(updated, []).append(h.label)
    lines = []
    for day, labels in sorted(late.items()):
        names = guide.PRICES_ALL if len(labels) == len(held) else journal_ui.joined(labels)
        lines.append(sentence.format(names=names, day=_day(day)))
    if blank := [h.label for h in held if h.stop and h.quote.updated is None]:
        lines.append(guide.STOP_NO_PRICES.format(names=journal_ui.joined(blank)))
    if not lines:
        return ""
    lines[-1] += guide.PRICES_UPDATE
    return "".join(theme.notice(line) for line in lines[:-1]) + theme.notice(lines[-1], help=guide.PRICES_HELP)


def _day(day: date) -> str:
    text = fmt.cn_month_day(day)
    return text if day.year == market.now().year else f"{day.year} 年 {text}"
