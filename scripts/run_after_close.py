"""收盘后自动跑：依次跑信号跟踪和全市场扫描，有要留意的事才发一条系统通知。"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from quant import market
from quant.data.baostock_provider import BaostockProvider
from quant.market.session import Calendar
from quant.market.store import MarketStore, fetch_calendar
from quant.report import fmt
from quant.runner import autorun, failure, jobs, process, view

POLL_S = 2.0
BUSY_POLL_S = 30.0
WAIT_MAX_S = 3600.0
# 第一次全量扫描要两小时；一直不结束的话要放手，否则第二天到点时这个脚本还占着，不会再启动。
JOB_MAX_S = 3 * 3600.0

BUSY = "「{label}」一直在运行，等了 {minutes} 分钟还没结束。等它跑完再手动开始。"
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
        time.sleep(BUSY_POLL_S)


def trading_calendar(root: Path, now: datetime) -> Calendar:
    calendar = MarketStore(root / "data" / "market").load_calendar()
    if autorun.calendar_is_enough(now, calendar):
        return calendar
    wait_until_idle(root / "output" / "runs")
    say("本地的交易日历没有排到今天，联网查一次")
    with BaostockProvider() as provider:
        days, trading = fetch_calendar(provider, now.date())
    return Calendar(first=min(days), last=max(now.date(), *trading), trading=trading)


def run_job(root: Path, name: str, day: date, limit: int | None) -> process.RunState | None:
    """返回 None 表示这一天已经有结果，不用跑。"""
    runs_dir = root / "output" / "runs"
    params = {"date": day}
    if name == "market_scan" and limit:
        params["limit"] = limit
    while True:
        wait_until_idle(runs_dir)
        # 要等完再查：刚才在跑的可能就是这个任务。
        if autorun.has_result(root, name, day, limit):
            return None
        try:
            process.start(name, jobs.build_argv(name, params), runs_dir)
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


def run(root: Path, *, limit: int | None = None,
        now: Callable[[], datetime] = market.now) -> autorun.Run | None:
    """返回 None 表示这次没有要跑的。"""
    started = now()
    before = autorun.load_record(root).run
    record = autorun.Run(day=started.date().isoformat(), started_at=f"{started:%Y-%m-%dT%H:%M:%S}",
                         status=process.RUNNING, pid=os.getpid())
    failures: list[autorun.Failure] = []
    try:
        day = autorun.due_day(started, trading_calendar(root, started))
    except Exception as e:
        traceback.print_exc()
        failures = [autorun.Failure(name, explain(e)) for name in autorun.JOB_NAMES]
        return finish(root, started, record, autorun.Found(), failures, now)
    if day is None:
        say("今天不是交易日，不用跑")
    elif all(autorun.has_result(root, name, day, limit) for name in autorun.JOB_NAMES):
        say(f"{day} 的两个任务都有结果了，不用再跑")
        day = None
    if day is None:
        autorun.save_record(root, started, before)
        return None

    record = replace(record, day=day.isoformat())
    autorun.save_record(root, started, record)
    keep_awake()
    stopped = False
    for name in autorun.JOB_NAMES:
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
        elif state.status == process.SUCCESS:
            say(f"{label}跑完了")
        elif state.status == process.STOPPED:
            say(f"{label}被手动停止，后面的也不跑了")
            stopped = True
            break
        else:
            failures.append(autorun.Failure(name, view.why_failed(state)))
            say(f"{label}没跑成：{failures[-1].why}")

    found = autorun.Found()
    if autorun.has_result(root, "daily_signal", day):
        try:
            found = autorun.look(root, day)
        except Exception as e:
            traceback.print_exc()
            failures.append(autorun.Failure("daily_signal", explain(e)))
    return finish(root, started, record, found, failures, now, stopped=stopped)


def finish(root: Path, started: datetime, record: autorun.Run, found: autorun.Found,
           failures: list[autorun.Failure], now: Callable[[], datetime], *,
           stopped: bool = False) -> autorun.Run:
    status = process.FAILED if failures else process.STOPPED if stopped else process.SUCCESS
    record = replace(record, status=status, finished_at=f"{now():%Y-%m-%dT%H:%M:%S}",
                     failures=tuple(failures), breached=len(found.breached),
                     unchecked=len(found.unchecked), buys=found.buys, sells=found.sells,
                     ledger_unreadable=found.ledger_unreadable)
    autorun.save_record(root, started, record)
    text = autorun.message(found, failures)
    if not text:
        say("没有要提醒的事")
        return record
    say(f"提醒：{text}")
    try:
        autorun.notify(f"TAPE {fmt.cn_month_day(date.fromisoformat(record.day))}收盘", text)
    except (OSError, subprocess.SubprocessError) as e:
        say(f"通知没有发出去：{e}")
    return record


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--trial", action="store_true",
                    help=f"全市场扫描只扫前 {jobs.TRIAL_LIMIT} 只，用来确认能不能跑通")
    args = ap.parse_args()
    # 任务脚本里的 data/、output/ 都是相对路径，按这里的工作目录算。
    os.chdir(ROOT)
    result = run(ROOT, limit=jobs.TRIAL_LIMIT if args.trial else None)
    if result is not None and result.status == process.FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
