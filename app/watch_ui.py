from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import streamlit as st

import guide
import theme
import ui
from quant import watch
from quant.market import session
from quant.watch import alerts, hold, keeper, loop
from quant.watch import state as day_state

FAST_S, SLOW_S = 5, 30
SILENT_AFTER_S = 90
SCROLL_OVER, SCROLL_HEIGHT = 8, 288
FAST, SLOW, STILL = "fast", "slow", "still"
STOP, START = "stop", "start"


@dataclass(frozen=True)
class Seen:
    pill: tuple[str, str]
    entries: tuple[alerts.Entry, ...]
    hint: str = ""
    urgent: bool = False
    pace: str = STILL
    action: str = ""  # 标题那一行右端放哪个按钮


def look(now: datetime) -> Seen | None:
    """这会儿不该开着、今天也没留下什么的时候返回 None：首页不为它占地方。"""
    root = ui.ROOT
    state = day_state.peek(root)
    today = state if state is not None and state.day == now.date().isoformat() else None
    entries = tuple(alerts.read(root, now.date()))
    held = hold.on(root, now.date())
    if keeper.running(root):
        pill = _running_pill(today, now)
        if held and pill[0] != guide.WATCH_SILENT:
            pill = guide.WATCH_STOPPING, "idle"
        return Seen(pill, entries, pace=FAST, action="" if held else STOP)
    if today is not None and today.phase == loop.HOLIDAY:
        return None
    if today is not None and loop.CLOSED in today.done:
        return Seen((guide.WATCH_DONE, "idle"), entries)
    due = keeper.due(root, now)
    pace = SLOW if due or _waiting(now) else STILL
    if held:
        if not (due or today is not None or entries):
            return None
        return Seen((guide.WATCH_HELD, "idle"), entries, guide.WATCH_HELD_HINT, pace=pace, action=START)
    auto = due and keeper.alive()
    tried = _failed_starts(root, now)
    if tried is None:
        return Seen((guide.WATCH_STARTING, "running"), entries, pace=FAST)
    if tried >= (keeper.QUICK if auto else 1):
        hint = guide.watch_stuck(tried, keeper.last_words(root, now.date()),
                                 keeper.log_path(root, now.date()).relative_to(root).as_posix(),
                                 round(keeper.SLOW_S / 60) if auto else None)
        # 面板还在隔几分钟试一次的时候给“停止”，好让它今天别再试；面板没在试的时候给“启动”，再试一次。
        return Seen((guide.WATCH_STUCK, "failed"), entries, hint, urgent=True, pace=pace,
                    action=STOP if auto else START)
    if auto:
        return Seen((guide.WATCH_STARTING, "running"), entries, pace=FAST)
    if today is not None:
        hint = guide.WATCH_RESTART_LATE if now.time() >= session.CLOSE else guide.WATCH_RESTART
        return Seen((guide.WATCH_CUT, "failed"), entries, hint, urgent=True, pace=pace, action=START)
    if due and (state is not None or entries):
        return Seen((guide.WATCH_OFF, "idle"), entries, guide.WATCH_START, pace=pace, action=START)
    if entries:
        return Seen((guide.WATCH_OFF, "idle"), entries)
    return None


def _failed_starts(root, now: datetime) -> int | None:
    """今天启动了几次都没跑起来；刚启动、还来不及占上位置的时候返回 None。"""
    failed = keeper.failed_starts(root, now)
    if failed and (now - failed[-1]).total_seconds() < keeper.SETTLE_S:
        return None
    return len(failed)


def _running_pill(today: day_state.DayState | None, now: datetime) -> tuple[str, str]:
    if today is None:
        return guide.WATCH_RUNNING, "running"
    alive = day_state.moment(today.alive)
    if alive is not None and (now - alive).total_seconds() > SILENT_AFTER_S:
        return guide.WATCH_SILENT, "failed"
    if today.lost_since:
        return guide.WATCH_LOST, "failed"
    return today.phase or guide.WATCH_RUNNING, "running"


def _waiting(now: datetime) -> bool:
    """面板等着到 9:00 启动它。这一段里没什么可画也要接着看，到时候这一块得自己变。"""
    return keeper.alive() and now.time() < keeper.DUE_FROM and keeper.open_day(ui.ROOT, now)


def _pace(seen: Seen | None, now: datetime) -> str:
    if seen is not None:
        return seen.pace
    return SLOW if _waiting(now) else STILL


def newest_first(entries: tuple[alerts.Entry, ...]) -> list[alerts.Entry]:
    """新的在上；同一刻记下的同一类是一条消息拆成的几行，里面的次序不动。"""
    groups: list[list[alerts.Entry]] = []
    for entry in entries:
        if groups and (groups[-1][0].at, groups[-1][0].label) == (entry.at, entry.label):
            groups[-1].append(entry)
        else:
            groups.append([entry])
    return [entry for group in reversed(groups) for entry in group]


def _head(seen: Seen) -> None:
    note = guide.WATCH_COUNT.format(n=len(seen.entries)) if seen.entries else ""
    head = theme.section(guide.WATCH_TITLE, theme.pill(*seen.pill), note=note, bare=True)
    with st.container(gap=None):
        with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="bottom"):
            # 标题要放在单独的容器里：直接放的话，窗口一窄，按钮会掉到下一行的左边。
            st.container().html(head)
            if seen.action == STOP:
                if st.button(guide.WATCH_STOP, key=theme.WATCH_STOP_KEY, icon=":material/stop:",
                             help=guide.WATCH_STOP_HELP):
                    keeper.stop(ui.ROOT, watch.now())
                    st.rerun()
            elif seen.action == START:
                if st.button(guide.WATCH_GO, key=theme.WATCH_START_KEY, icon=":material/play_arrow:"):
                    keeper.resume(ui.ROOT, watch.now())
                    st.rerun()
        st.html(theme.section_rule())


def _draw(seen: Seen) -> None:
    _head(seen)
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
    now = watch.now()
    seen = look(now)
    if _pace(seen, now) != pace:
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
    now = watch.now()
    seen = look(now)
    pace = _pace(seen, now)
    if pace == FAST:
        _fast()
    elif pace == SLOW:
        _slow()
    elif seen is not None:
        _draw(seen)
