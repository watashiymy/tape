from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

import streamlit as st

import guide
import theme
import ui
from quant import filelock, watch
from quant.market import session
from quant.market.session import TradeDay
from quant.watch import alerts, loop
from quant.watch import state as day_state

FAST_S, SLOW_S = 5, 30
SILENT_AFTER_S = 90
DUE_FROM, DUE_UNTIL = time(9, 0), time(15, 30)
SCROLL_OVER, SCROLL_HEIGHT = 8, 288
FAST, SLOW, STILL = "fast", "slow", "still"


@dataclass(frozen=True)
class Seen:
    pill: tuple[str, str]
    entries: tuple[alerts.Entry, ...]
    hint: str = ""  # 要人去启动、去重启的一句
    urgent: bool = False
    pace: str = STILL


def _due(now: datetime) -> bool:
    """这会儿盯盘程序该不该开着。日历不够用的工作日也算该开着。"""
    if not DUE_FROM <= now.time() < DUE_UNTIL:
        return False
    calendar = ui.market_store().load_calendar()
    return session.trade_day(now.date(), calendar, False, None, now.time()) != TradeDay.NON_TRADING


def look(now: datetime) -> Seen | None:
    """没用过盯盘程序、这会儿也不该开着的时候返回 None：首页不为它占地方。"""
    root = ui.ROOT
    running = filelock.is_taken(day_state.lock_path(root))
    state = day_state.peek(root)
    today = state if state is not None and state.day == now.date().isoformat() else None
    entries = tuple(alerts.read(root, now.date()))
    if running:
        return Seen(_running_pill(today, now), entries, pace=FAST)
    if today is not None and today.phase == loop.HOLIDAY:
        return None
    due = _due(now)
    pace = SLOW if due else STILL
    if today is not None and loop.CLOSED in today.done:
        return Seen((guide.WATCH_DONE, "idle"), entries)
    if today is not None:
        hint = guide.WATCH_RESTART_LATE if now.time() >= session.CLOSE else guide.WATCH_RESTART
        return Seen((guide.WATCH_CUT, "failed"), entries, hint, urgent=True, pace=pace)
    if entries or (state is not None and due):
        return Seen((guide.WATCH_OFF, "idle"), entries, guide.WATCH_START if due else "", pace=pace)
    return None


def _running_pill(today: day_state.DayState | None, now: datetime) -> tuple[str, str]:
    if today is None:
        return guide.WATCH_RUNNING, "running"
    alive = day_state.moment(today.alive)
    if alive is not None and (now - alive).total_seconds() > SILENT_AFTER_S:
        return guide.WATCH_SILENT, "failed"
    if today.lost_since:
        return guide.WATCH_LOST, "failed"
    return today.phase or guide.WATCH_RUNNING, "running"


def newest_first(entries: tuple[alerts.Entry, ...]) -> list[alerts.Entry]:
    """新的在上；同一刻记下的同一类是一条消息拆成的几行，里面的次序不动。"""
    groups: list[list[alerts.Entry]] = []
    for entry in entries:
        if groups and (groups[-1][0].at, groups[-1][0].label) == (entry.at, entry.label):
            groups[-1].append(entry)
        else:
            groups.append([entry])
    return [entry for group in reversed(groups) for entry in group]


def _draw(seen: Seen) -> None:
    note = guide.WATCH_COUNT.format(n=len(seen.entries)) if seen.entries else ""
    st.html(theme.section(guide.WATCH_TITLE, theme.pill(*seen.pill), note=note))
    if seen.hint:
        st.html(theme.notice(seen.hint, plain=not seen.urgent))
    if not seen.entries:
        if not seen.hint:
            st.caption(guide.WATCH_EMPTY)
        return
    height = SCROLL_HEIGHT if len(seen.entries) > SCROLL_OVER else "content"
    with st.container(height=height, gap="xsmall"):
        for entry in newest_first(seen.entries):
            st.html(theme.fact_row(entry.label, [(f"{entry.at:%H:%M:%S}", entry.text, None)]))


def _body(pace: str) -> None:
    seen = look(watch.now())
    if (seen.pace if seen is not None else STILL) != pace:
        st.rerun()
    if seen is not None:
        _draw(seen)


@st.fragment(run_every=f"{FAST_S}s")
def _fast() -> None:
    _body(FAST)


@st.fragment(run_every=f"{SLOW_S}s")
def _slow() -> None:
    _body(SLOW)


def section() -> None:
    seen = look(watch.now())
    if seen is None:
        return
    if seen.pace == FAST:
        _fast()
    elif seen.pace == SLOW:
        _slow()
    else:
        _draw(seen)
