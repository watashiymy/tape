from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import streamlit as st

import guide
import pool
import theme
import ui
from quant import market
from quant.config import load_settings
from quant.report import fmt
from quant.signal import outcome, scan_meta
from quant.strategy import strategy_label

STRATEGY_KEY = "scorecard_strategy"
FEW_SCAN_DAYS = 60  # 约三个持有期：再少的话，几乎所有信号都落在同一段行情里
FEW_SIGNALS = 100
# 扫描时几千个行情文件是陆续写的：不等它停下来，会在半新半旧的行情上一遍遍重算。
QUIET_S = 10

READY, RUNNING, WAITING, FAILED = "ready", "running", "waiting", "failed"


@dataclass
class _Task:
    key: str
    error: str = ""
    thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def alive(self) -> bool:
        return self.thread is not None and self.thread.is_alive()


@dataclass(frozen=True)
class _View:
    phase: str
    report: outcome.Report | None = None
    error: str = ""

    @property
    def busy(self) -> bool:
        return self.phase in (RUNNING, WAITING)


_TASKS: dict[Path, _Task] = {}
_LOCK = threading.Lock()


def warm() -> None:
    """打开「信号」页就在后台先算上，点到「成绩单」时不用等。"""
    if any(scan_meta.is_day(p) for p in (ui.OUTPUT / "scan").glob("*.csv")):
        try:
            _look(load_settings(ui.CONFIG_PATH).scan.min_avg_amount)
        except pool.CONFIG_ERRORS:
            pass


def section() -> None:
    scan_dir = ui.OUTPUT / "scan"
    if not any(scan_meta.is_day(p) for p in scan_dir.glob("*.csv")):
        st.html(theme.section(guide.SCORE_TITLE))
        st.caption(guide.SCORE_NONE.format(days=outcome.HOLD_DAYS))
        return
    st.html(theme.section(guide.SCORE_TITLE, help_wide=True,
                          help=guide.SCORE_HELP.format(days=outcome.HOLD_DAYS)))
    try:
        floor = load_settings(ui.CONFIG_PATH).scan.min_avg_amount
    except pool.CONFIG_ERRORS as e:
        st.caption(guide.SCORE_NO_CONFIG.format(error=f"{type(e).__name__}: {e}"))
        return
    (_live if _look(floor).busy else _idle)(floor)


@st.fragment(run_every=ui.AUTO_REFRESH_S)
def _live(floor: float) -> None:
    view = _look(floor)
    _draw(view)
    if not view.busy:
        st.rerun()


@st.fragment
def _idle(floor: float) -> None:
    _draw(_look(floor))


def _look(floor: float) -> _View:
    scan_dir, cache_dir, path = ui.OUTPUT / "scan", ui.CACHE_DIR, ui.OUTPUT / "scorecard.json"
    now = outcome.inputs(scan_dir, cache_dir, floor)
    saved_key, report = outcome.load(path) or ("", None)
    if saved_key == now.key:
        return _View(READY, report)
    with _LOCK:
        task = _TASKS.get(path)
        if task is not None and task.alive:
            return _View(RUNNING, report)
        if task is not None and task.key == now.key and task.error:
            return _View(FAILED, report, task.error)
        if 0 <= time.time() - now.changed_at < QUIET_S:
            return _View(WAITING, report)
        _TASKS[path] = _start(now.key, scan_dir, cache_dir, floor, path)
    return _View(RUNNING, report)


def _start(key: str, scan_dir: Path, cache_dir: Path, floor: float, path: Path) -> _Task:
    task = _Task(key)

    def work() -> None:
        try:
            outcome.save(outcome.build(scan_dir, cache_dir, floor), key, path)
        except Exception as e:
            task.error = f"{type(e).__name__}: {e}"

    task.thread = threading.Thread(target=work, name="scorecard", daemon=True)
    task.thread.start()
    return task


def _draw(view: _View) -> None:
    if view.report is None:
        if view.phase == FAILED:
            st.caption(guide.SCORE_FAILED.format(error=view.error))
        else:
            st.status(guide.SCORE_RUNNING if view.phase == RUNNING else guide.SCORE_WAITING,
                      state="running")
        return
    if view.phase == FAILED:
        st.caption(guide.SCORE_FAILED.format(error=view.error))
    elif view.busy:
        st.caption(guide.SCORE_RUNNING_AGAIN if view.phase == RUNNING
                   else guide.SCORE_WAITING_AGAIN)
    _report(view.report)


def _report(report: outcome.Report) -> None:
    if report.unreadable:
        st.caption(guide.SCORE_UNREADABLE.format(names="、".join(report.unreadable)))
    overall = report.scores[outcome.ALL]
    if not overall.total:
        st.caption(guide.SCORE_NONE.format(days=outcome.HOLD_DAYS))
        return
    if overall.missing == overall.total:
        st.caption(guide.SCORE_NO_PRICES)
        return
    if not overall.counted:
        st.caption(guide.SCORE_NOT_YET + _left_out(overall, report.priced_to))
        return
    score = report.scores[_pick(report)]
    if not score.counted:
        st.caption(guide.SCORE_NOT_YET + _left_out(score, report.priced_to))
        return
    _numbers(score)
    st.html(theme.notice(_verdict(score), plain=True))
    st.caption(_left_out(score, report.priced_to))


def _pick(report: outcome.Report) -> str:
    options = list(report.scores)
    if len(options) <= 2:  # 只有一个策略报过信号时，它就是全部
        return outcome.ALL
    if st.session_state.get(STRATEGY_KEY) not in options:
        st.session_state.pop(STRATEGY_KEY, None)
    return st.radio(guide.SCORE_STRATEGY_LABEL, options, horizontal=True,
                    format_func=lambda k: guide.SCORE_ALL if k == outcome.ALL else strategy_label(k),
                    label_visibility="collapsed", key=STRATEGY_KEY, persist_state="session")


def _numbers(score: outcome.Score) -> None:
    beat = fmt.MISSING if score.beat_rate is None else f"{score.beat_rate:.0%}"
    cells = ((fmt.fmt_pct(score.mean_return), fmt.signed_color(score.mean_return)),
             (fmt.fmt_pct(score.mean_market), fmt.signed_color(score.mean_market)),
             (beat, None), (f"{score.counted:,}", None))
    for col, label, (value, color) in zip(st.columns(len(cells)), guide.SCORE_LABELS, cells):
        col.html(theme.metric(label, value, color))


def _verdict(score: outcome.Score) -> str:
    few = score.scan_days < FEW_SCAN_DAYS or score.counted < FEW_SIGNALS
    first, last = _day(score.first_day), _day(score.last_day)
    sample = (guide.SCORE_FEW if few else guide.SCORE_ENOUGH).format(
        n=score.scan_days, span=first if first == last else f"{first}～{last}")
    if score.mean_market is None:
        return sample
    gap = round((score.mean_return - score.mean_market) * 100, 2)
    lead = guide.SCORE_LEVEL if gap == 0 else (guide.SCORE_ABOVE if gap > 0 else guide.SCORE_BELOW)
    return lead.format(gap=f"{abs(gap):.2f}") + sample


def _left_out(score: outcome.Score, priced_to: str | None) -> str:
    counts = {name: getattr(score, name) for name in guide.SCORE_REASONS}
    reasons = "，".join(text.format(n=counts[name], days=outcome.HOLD_DAYS)
                       for name, text in guide.SCORE_REASONS.items() if counts[name])
    out = guide.SCORE_LEFT_OUT.format(n=sum(counts.values()), reasons=reasons) if reasons else ""
    return out + (guide.SCORE_PRICED_TO.format(day=_day(priced_to)) if priced_to else "")


def _day(text: str) -> str:
    day = date.fromisoformat(text)
    label = fmt.cn_month_day(day)
    return label if day.year == market.now().year else f"{day.year} 年 {label}"
