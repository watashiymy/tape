from __future__ import annotations

from datetime import datetime
from pathlib import Path

import streamlit as st

import guide
import theme
import ui
from quant import market
from quant.report import fmt
from quant.runner import autorun, process, view

SWITCH_KEY, ERROR_KEY = "autorun_switch", "autorun_error"
REFRESH_S = "5s"


def card() -> None:
    if not autorun.supported():
        return
    (_live if _in_progress(autorun.load_record(ui.ROOT)) else _still)()


@st.fragment(run_every=REFRESH_S)
def _live() -> None:
    _card()
    if not _in_progress(autorun.load_record(ui.ROOT)):
        st.rerun()


@st.fragment
def _still() -> None:
    _card()


def _in_progress(record: autorun.Record) -> bool:
    return (record.run is not None and record.run.status == process.RUNNING
            and not record.interrupted)


def _switch(root: Path) -> None:
    on = st.session_state[SWITCH_KEY]
    try:
        (autorun.enable if on else autorun.disable)(root)
    except RuntimeError as e:
        text = guide.CONSOLE_AUTO_ON_FAILED if on else guide.CONSOLE_AUTO_OFF_FAILED
        st.session_state[ERROR_KEY] = text.format(error=e)


def _card() -> None:
    root, status = ui.ROOT, autorun.status(ui.ROOT)
    record = autorun.load_record(root)
    # 每次都按定时项的真实情况写回去：没打开成功的话，开关要自己弹回来。
    st.session_state[SWITCH_KEY] = status.on
    with st.container(border=True):
        title, action = st.columns([3, 1], vertical_alignment="center")
        pill = theme.pill("运行中", view.PILL_RUNNING) if _in_progress(record) else ""
        title.html(theme.task_head(guide.CONSOLE_AUTO_TITLE, pill, help=guide.CONSOLE_AUTO_HELP,
                                   help_wide=True))
        with action.container(horizontal=True, horizontal_alignment="right"):
            st.toggle(guide.CONSOLE_AUTO_TITLE, key=SWITCH_KEY, label_visibility="collapsed",
                      on_change=_switch, args=(root,))
        if error := st.session_state.pop(ERROR_KEY, None):
            st.error(error)
        if status.problem:
            st.html(theme.notice(guide.CONSOLE_AUTO_PROBLEMS[status.problem].format(where=status.where)))
        elif not status.on:
            st.html(theme.task_meta("", "", guide.CONSOLE_AUTO_OFF))
        if status.on:
            _schedule(root, record)


def _schedule(root: Path, record: autorun.Record) -> None:
    now, calendar = market.now(), ui.market_store().load_calendar()
    day, known = autorun.next_run(now, calendar)
    text = guide.CONSOLE_AUTO_NEXT if known else guide.CONSOLE_AUTO_NEXT_GUESS
    st.html(theme.task_meta("", guide.CONSOLE_AUTO_NEXT_KEY, text.format(day=fmt.cn_month_day(day)))
            + theme.task_meta("", guide.CONSOLE_AUTO_LAST_KEY, _last(record)))
    missed = autorun.missed_day(now, calendar, autorun.turned_on_at(root), record.checked_at)
    if missed and not all(autorun.has_result(root, name, missed) for name in autorun.JOB_NAMES):
        st.html(theme.notice(guide.CONSOLE_AUTO_MISSED.format(day=fmt.cn_month_day(missed))))
    if record.interrupted:
        st.html(theme.notice(guide.CONSOLE_AUTO_INTERRUPTED))
    elif record.run and record.run.failures:
        st.html("".join(theme.notice(line) for line in autorun.failure_lines(record.run.failures)))


def _last(record: autorun.Record) -> str:
    run = record.run
    if run is None:
        return guide.CONSOLE_AUTO_NEVER
    if run.status == process.RUNNING:
        text = guide.CONSOLE_AUTO_CUT if record.interrupted else guide.CONSOLE_AUTO_RUNNING
        return text.format(start=_moment(run.started_at))
    end = _moment(run.finished_at)
    if run.status != process.SUCCESS:
        text = guide.CONSOLE_AUTO_STOPPED if run.status == process.STOPPED else guide.CONSOLE_AUTO_FAILED
        return text.format(end=end)
    day = datetime.fromisoformat(run.day).date()
    text = (guide.CONSOLE_AUTO_DONE if day == datetime.fromisoformat(run.started_at).date()
            else guide.CONSOLE_AUTO_MADE_UP)
    return text.format(end=end, day=fmt.cn_month_day(day), summary=_summary(run))


def _summary(run: autorun.Run) -> str:
    parts = []
    if run.breached:
        parts.append(guide.CONSOLE_AUTO_BREACHED.format(n=run.breached))
    if signals := autorun.signals_text(run.buys, run.sells):
        parts.append(signals)
    if run.unchecked:
        parts.append(guide.CONSOLE_AUTO_UNCHECKED.format(n=run.unchecked))
    if run.ledger_unreadable:
        parts.append(guide.CONSOLE_AUTO_LEDGER)
    return "，".join(parts) or guide.CONSOLE_AUTO_QUIET


def _moment(stamp: str) -> str:
    at = datetime.fromisoformat(stamp)
    return f"{fmt.cn_month_day(at.date())} {at:%H:%M} "
