from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import streamlit as st

import guide
import theme
from quant import market
from quant.runner import autorun, jobs, process, steps, view

BUSY_S, STILL_S, IDLE_S = 2, 5, 30
# 这一页上有填了一半的表单和确认框，整页重跑会打断它们，只刷新页头。
KEEP_STILL = frozenset({"记账"})
CONSOLE = "任务控制台"
ERROR_KEY = "update_error"
UNKNOWN = "\x00unknown"


@dataclass(frozen=True)
class Look:
    pill: str
    tip: str
    busy: str = ""
    days: tuple[date | None, ...] = ()
    start: str = ""  # “更新”按钮上的字，空的就不画
    stop: str = ""  # “停止”的悬停说明，空的就不画
    trouble: tuple[str, ...] = ()
    on_card: bool = True  # 控制台的卡片上也写着，那一页就不再说一遍


def _runs(root: Path) -> Path:
    return root / "output" / "runs"


def head(root: Path, page: str, lead: str, *, console, manual=None) -> None:
    """console、manual 是“任务控制台”和帮助中心的 Page 对象；manual 不给就不放帮助中心的链接。"""
    look = read(root)
    every = STILL_S if page in KEEP_STILL else BUSY_S if look.busy else IDLE_S
    st.fragment(_head, run_every=every)(root, page, lead, (look.busy, look.days), console, manual)


def _head(root: Path, page: str, lead: str, was: tuple, console, manual) -> None:
    look = read(root)
    if page not in KEEP_STILL and look.busy != UNKNOWN and (look.busy, look.days) != was:
        # 开始、换到下一件、全部结束，都要整页重跑：别的开始按钮要跟着变，页面上的数据要换成新的。
        st.rerun()
    if look.busy:
        st.session_state.pop(ERROR_KEY, None)
    lines = [error] if (error := st.session_state.get(ERROR_KEY)) else []
    tip = look.tip
    if page in KEEP_STILL:
        # 自己冒出来的一行会把正在填的表单往下顶，写进“？”。
        tip = "\n\n".join((*look.trouble, look.tip))
    elif page != CONSOLE or not look.on_card:
        lines += look.trouble
    with st.container(gap=None):
        with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center",
                          gap="xsmall"):
            st.html(theme.page_head(page, help=lead))
            # “停止”在进度的左边，“更新”在日期的右边：点完一个，另一个不会正好冒到光标底下。
            # 不画的那个也占着位置：后面的一挪位，整页重跑时旧的还没撤，会闪出两个“帮助中心”。
            if look.stop:
                st.button(guide.CONSOLE_STOP, key="update_stop", icon=":material/stop:",
                          help=look.stop, on_click=_stop, args=(root,))
            else:
                st.empty()
            st.html(theme.head_status(look.pill, help=tip), width="content")
            if look.start:
                st.button(look.start, key="update_start", icon=":material/sync:", type="primary",
                          on_click=_start, args=(root,))
            else:
                st.empty()
            if manual is not None:
                st.page_link(manual, label=guide.HELP_CENTER_LABEL, icon=":material/help:")
        st.html(theme.head_line())
    if lines:
        text, link = st.columns([3, 1], vertical_alignment="center")
        text.html("".join(theme.notice(line) for line in lines))
        if page != CONSOLE:
            with link.container(horizontal=True, horizontal_alignment="right"):
                st.page_link(console, label=guide.UPDATE_LINK, icon=":material/play_circle:")


def _start(root: Path) -> None:
    _try(guide.UPDATE_NOT_STARTED, autorun.start_now, root)


def _stop(root: Path) -> None:
    _try(guide.UPDATE_NOT_STOPPED, autorun.stop_now, root)


def _try(failed: str, do, root: Path) -> None:
    st.session_state.pop(ERROR_KEY, None)
    try:
        do(root)
    except (RuntimeError, OSError) as e:
        st.session_state[ERROR_KEY] = failed.format(error=e)


def read(root: Path) -> Look:
    runs = _runs(root)
    try:
        chain = process.running_chain(runs)
        busy = process.any_running(runs) or ""
        doing, ratio, eta = _doing(busy, runs)
    except RuntimeError:
        return Look(theme.pill(view.UNKNOWN_TEXT, view.PILL_IDLE), guide.UPDATE_HELP_UNKNOWN, UNKNOWN)
    at = autorun.standing(root, market.now())
    days = tuple(at.days.values())
    if busy and chain is not None:
        stop = (guide.UPDATE_STOP_CHAIN + guide.stop_help(busy) if busy == chain.job
                else guide.UPDATE_STOP_WAITING.format(job=view.job_label(busy)))
        return Look(theme.progress_pill(_step(chain, busy, doing, ratio), ratio),
                    f"{_lines(at, busy, eta)}\n\n{guide.UPDATE_HELP_RUNNING}", busy, days, stop=stop)
    day = _day(at.day)
    if busy:
        wait = guide.UPDATE_HELP_QUEUE.format(job=view.job_label(busy)) if at.todo else ""
        return Look(theme.progress_pill(_alone(doing, ratio), ratio),
                    "\n\n".join(filter(None, (_lines(at, busy, eta), wait, guide.UPDATE_HELP_RUNNING))), busy, days,
                    start=guide.UPDATE_START if at.todo else "")
    if not at.todo:
        return Look(theme.pill(guide.UPDATE_FRESH.format(day=day), view.PILL_SUCCESS),
                    f"{_lines(at)}\n\n{guide.UPDATE_HELP_FRESH}", days=days)
    trouble, on_card = _trouble(root, at)
    return Look(theme.stale_pill(_behind(at)), f"{_lines(at)}\n\n{guide.UPDATE_HELP_LATE}",
                days=days, start=guide.UPDATE_START_TIME.format(time=steps.update_time(at)),
                trouble=trouble, on_card=on_card)


def _doing(name: str, runs: Path) -> tuple[str, float | None, str]:
    """正在跑的那一件：名字、进度、还要多久。"""
    label = view.job_label(name)
    state = process.read_state(name, runs) if name in jobs.JOBS else None
    if state is None or state.status != process.RUNNING:
        return label, None, ""
    prog = jobs.JOBS[name].parser(process.read_log(state))
    eta = "" if view.no_progress_note(state) else view.human_eta(prog.eta_s)
    return label, view.progress_ratio(prog), eta


def _alone(doing: str, ratio: float | None) -> str:
    return f"{doing} 运行中" if ratio is None else f"{doing} {ratio:.0%}"


def _step(chain: process.Chain, busy: str, doing: str, ratio: float | None) -> str:
    if not chain.total:
        return guide.UPDATE_BEGINNING
    if busy != chain.job:
        return guide.UPDATE_WAITING.format(job=doing)
    if chain.total == 1:
        return _alone(doing, ratio)
    now = doing if ratio is None else f"{doing} {ratio:.0%}"
    return guide.UPDATE_STEP.format(step=chain.step, total=chain.total, doing=now)


def _day(day: date) -> str:
    return f"{day:%m-%d}" if day.year == market.now().year else str(day)


def _behind(at: autorun.Standing) -> str:
    never = [guide.UPDATE_NAMES[name] for name, day in at.days.items() if day is None]
    if len(never) == len(at.days):
        return guide.UPDATE_NEVER
    if never:
        return guide.UPDATE_NEVER_SOME.format(names="、".join(never))
    if at.added and len(at.todo) == 1:
        return guide.UPDATE_ADDED.format(n=at.added)
    # 只有一件没到的，点它的名；说成全部数据只到那天，会和页面上别的日期对不上。
    name = guide.UPDATE_NAMES[at.todo[0]] if len(at.todo) == 1 else guide.UPDATE_ALL
    oldest = min(at.days[name] for name in at.todo)
    if oldest >= at.day:
        return guide.UPDATE_SHORT.format(name=name, n=at.missing)
    return guide.UPDATE_ASOF.format(name=name, day=_day(oldest))


def _lines(at: autorun.Standing, busy: str = "", eta: str = "") -> str:
    out = []
    for name, day in at.days.items():
        if name == busy:
            said = guide.UPDATE_NOW + (guide.UPDATE_ETA.format(eta=eta) if eta else "")
        else:
            said = guide.UPDATE_NO_RESULT if day is None else guide.UPDATE_UPTO.format(day=_day(day))
            if name == "market_breadth" and day is not None and at.missing:
                said += guide.UPDATE_LEFT.format(n=at.missing)
            if name == "daily_signal" and at.added:
                said += guide.UPDATE_LINE_ADDED.format(n=at.added)
        out.append(guide.UPDATE_LINE.format(job=view.job_label(name), said=said))
    return "\n".join(out)


def _trouble(root: Path, at: autorun.Standing) -> tuple[tuple[str, ...], bool]:
    """最近一次没跑成的，补上了、或者又过了一个交易日就不再提。第二项：控制台的卡片上是不是也写着。"""
    record = autorun.latest_record(root)
    if record.run is None or date.fromisoformat(record.run.day) < at.day:
        return (), True
    if record.interrupted:
        return (guide.UPDATE_CUT,), not record.manual
    return tuple(autorun.failure_lines([f for f in record.run.failures if f.job in at.todo])), True
