"""依次跑信号跟踪、全市场扫描和收盘数据，已经有结果的跳过。
系统到点启动的那一次，有要留意的事会发一条系统通知；面板上点「更新」带的是 --now，不发通知。
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from quant import market
from quant.data.baostock_provider import BaostockProvider
from quant.market.session import Calendar, last_closed_day
from quant.market.store import MarketStore, calendar_complete, fetch_calendar
from quant.report import fmt
from quant.runner import autorun, failure, jobs, process, view

POLL_S = 0.5
WAIT_MAX_S = 3600.0
# 第一次全量扫描要两小时；一直不结束的话要放手，否则第二天到点时这个脚本还占着，不会再启动。
JOB_MAX_S = 3 * 3600.0

BUSY = "「{label}」一直在运行，等了 {minutes} 分钟还没结束。等它跑完再点「更新」。"
TOO_LONG = "跑了 {hours} 小时还没结束，可能卡住了。去任务控制台看看，需要的话点「停止」。"


class GaveUp(Exception):
    pass


def say(text: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}", flush=True)


def keep_awake() -> None:
    """跑到一半电脑自动睡眠的话，连接会断。合上盖子仍然会睡。"""
    try:
        subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
    except OSError as e:
        say(f"没能阻止自动睡眠：{e}")


def wait_until_idle(runs_dir: Path) -> None:
    deadline = time.monotonic() + WAIT_MAX_S
    told = False
    while busy := process.any_running(runs_dir):
        if time.monotonic() >= deadline:
            raise GaveUp(BUSY.format(label=view.job_label(busy), minutes=round(WAIT_MAX_S / 60)))
        if not told:
            say(f"「{view.job_label(busy)}」正在运行，等它结束")
            told = True
        time.sleep(POLL_S)


def take_turn(runs_dir: Path, *, manual: bool) -> process.Turn | None:
    """同时只能有一串。已经有一串在跑时，手动点的不用再跑，到点的等它跑完。"""
    while (turn := process.take_turn(runs_dir)) is None:
        if manual:
            return None
        time.sleep(POLL_S)
    return turn


def stopped_while_waiting(root: Path, started: datetime) -> bool:
    run = autorun.load_record(root, autorun.MANUAL).run
    return (run is not None and run.status == process.STOPPED
            and datetime.fromisoformat(run.finished_at) >= started.replace(microsecond=0))


def trading_calendar(root: Path, now: datetime) -> Calendar:
    data, today = MarketStore(root / "data" / "market"), now.date()
    calendar = data.load_calendar()
    if not autorun.calendar_is_enough(now, calendar):
        wait_until_idle(root / "output" / "runs")
        say("本地的交易日历没有排到今天，联网查一次")
        with BaostockProvider() as provider:
            days, trading = fetch_calendar(provider, today)
        if not calendar_complete(days, trading, today, today, market.WINDOW_TRADING_DAYS):
            data.save_calendar(days, trading)
        calendar = Calendar(first=min(days), last=max(trading, default=today), trading=trading)
    # 日历常常只排到最后一个交易日，后面到今天为止都是休市。
    return replace(calendar, last=max(calendar.last, today))


@contextmanager
def finish_first() -> Iterator[None]:
    """任务起来了、状态还没写下就被停掉的话，那个任务就没人认得了，所以做完这一段再停。"""
    asked = []
    before = signal.signal(signal.SIGTERM, lambda *_: asked.append(True))
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)
        if asked:
            os.kill(os.getpid(), signal.SIGTERM)


def run_job(root: Path, name: str, day: date, limit: int | None) -> process.RunState | None:
    """返回 None 表示这一天已经有结果，不用跑。"""
    runs_dir = root / "output" / "runs"
    params = {"date": day, "limit": limit if name == "market_scan" else None}
    accepted = {p.name for p in jobs.JOBS[name].params}
    argv = jobs.build_argv(name, {k: v for k, v in params.items() if k in accepted})
    while True:
        wait_until_idle(runs_dir)
        # 要等完再查：刚才在跑的可能就是这个任务。
        if autorun.has_result(root, name, day, limit):
            return None
        try:
            with finish_first():
                process.start(name, argv, runs_dir)
            break
        except RuntimeError:
            if not process.any_running(runs_dir):
                raise
    say(f"开始{jobs.JOBS[name].label}（{day}）")
    deadline = time.monotonic() + JOB_MAX_S
    while (state := process.read_state(name, runs_dir)).status == process.RUNNING:
        if time.monotonic() >= deadline:
            raise GaveUp(TOO_LONG.format(hours=round(JOB_MAX_S / 3600)))
        time.sleep(POLL_S)
    return state


def explain(error: Exception) -> str:
    if isinstance(error, GaveUp):
        return str(error)
    line = f"{type(error).__name__}: {error}"
    return failure.diagnose(f"{failure.TRACEBACK}\n{line}", 1).text


def run(root: Path, *, limit: int | None = None, manual: bool = False,
        now: Callable[[], datetime] = market.now) -> autorun.Run | None:
    """返回 None 表示这次没有要跑的。"""
    started = now()
    turn = take_turn(root / "output" / "runs", manual=manual)
    if turn is None:
        say("已经在更新了，不用再开始")
        return None
    with closing(turn):
        turn.mark(autorun.JOB_NAMES[0], 1, len(autorun.JOB_NAMES))
        return run_all(root, turn, started, limit, manual, now)


def run_all(root: Path, turn: process.Turn, started: datetime, limit: int | None, manual: bool,
            now: Callable[[], datetime]) -> autorun.Run | None:
    kept = autorun.MANUAL if manual else autorun.LAST
    before = autorun.load_record(root, kept).run
    record = autorun.Run(day=started.date().isoformat(), started_at=f"{started:%Y-%m-%dT%H:%M:%S}",
                         status=process.RUNNING, pid=os.getpid())
    failures: list[autorun.Failure] = []

    def done(found: autorun.Found = autorun.Found(), *, stopped: bool = False) -> autorun.Run:
        ended = finish(root, started, record, found, failures, now, kept, stopped=stopped)
        if not manual:
            tell(ended, found, failures)
        return ended

    try:
        calendar = trading_calendar(root, started)
        day = (last_closed_day(started, calendar, market.BREADTH_READY) if manual
               else autorun.due_day(started, calendar))
    except Exception as e:
        traceback.print_exc()
        failures = [autorun.Failure(name, explain(e)) for name in autorun.JOB_NAMES]
        return done()
    todo = autorun.todo(root, day, limit) if day else ()
    if day is None:
        say("今天不是交易日，不用跑")
    elif not todo:
        say(f"{day} 的都有结果了，不用再跑")
    elif not manual and stopped_while_waiting(root, started):
        say("等着的时候，手动点的那一次被停掉了，这次也不跑")
        todo = ()
    if not todo:
        autorun.save_record(root, started, before, kept)
        return None

    record = replace(record, day=day.isoformat())
    autorun.save_record(root, started, record, kept)
    keep_awake()
    stopped = False
    for step, name in enumerate(todo, 1):
        turn.mark(name, step, len(todo))
        label = jobs.JOBS[name].label
        try:
            state = run_job(root, name, day, limit)
        except Exception as e:
            if not isinstance(e, GaveUp):
                traceback.print_exc()
            failures.append(autorun.Failure(name, explain(e)))
            say(f"{label}没跑成：{failures[-1].why}")
            continue
        if state is None:
            say(f"{label}：{day} 已经有结果，跳过")
        elif state.status == process.STOPPED:
            say(f"{label}被手动停止，后面的也不跑了")
            stopped = True
            break
        elif state.status == process.SUCCESS and autorun.has_result(root, name, day, limit):
            say(f"{label}跑完了")
        else:
            why = view.why_failed(state) or failure.NOT_PUBLISHED.format(day=day)
            failures.append(autorun.Failure(name, why))
            say(f"{label}没跑成：{why}")

    found = autorun.Found()
    if not manual and (root / "output" / "signals" / f"{day}.csv").is_file():
        try:
            found = autorun.look(root, day)
        except Exception as e:
            traceback.print_exc()
            failures.append(autorun.Failure("daily_signal", explain(e)))
    return done(found, stopped=stopped)


def finish(root: Path, started: datetime, record: autorun.Run, found: autorun.Found,
           failures: list[autorun.Failure], now: Callable[[], datetime], kept: str, *,
           stopped: bool = False) -> autorun.Run:
    status = process.FAILED if failures else process.STOPPED if stopped else process.SUCCESS
    record = replace(record, status=status, finished_at=f"{now():%Y-%m-%dT%H:%M:%S}",
                     failures=tuple(failures), breached=len(found.breached),
                     unchecked=len(found.unchecked), buys=found.buys, sells=found.sells,
                     ledger_unreadable=found.ledger_unreadable)
    autorun.save_record(root, started, record, kept)
    return record


def tell(record: autorun.Run, found: autorun.Found, failures: list[autorun.Failure]) -> None:
    text = autorun.message(found, failures)
    if not text:
        say("没有要提醒的事")
        return
    say(f"提醒：{text}")
    try:
        autorun.notify(f"TAPE {fmt.cn_month_day(date.fromisoformat(record.day))}收盘", text)
    except (OSError, subprocess.SubprocessError) as e:
        say(f"通知没有发出去：{e}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--now", action="store_true", help="马上补上缺的，不发通知")
    ap.add_argument("--trial", action="store_true",
                    help=f"全市场扫描只扫前 {jobs.TRIAL_LIMIT} 只，用来确认能不能跑通")
    args = ap.parse_args()
    # 任务脚本里的 data/、output/ 都是相对路径，按这里的工作目录算。
    os.chdir(ROOT)
    result = run(ROOT, limit=jobs.TRIAL_LIMIT if args.trial else None, manual=args.now)
    if result is not None and result.status == process.FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
