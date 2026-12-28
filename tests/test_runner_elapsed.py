import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from quant.runner import process, view
from quant.runner.process import FAILED, RUNNING, STOPPED, SUCCESS, RunState

START = datetime(2026, 8, 25, 10, 0, 0)
TWO_DAYS_LATER = 43 * 3600 + 44 * 60
CUT_SHORT = ("正在连接数据源…\nlogin success!\n待补 60 天\n"
             "Traceback (most recent call last):\nKeyboardInterrupt\n")


def _wrote_last(log: Path, at: datetime) -> None:
    # 读取时刻故意留在现在：量的要是“最后一次写入”。
    os.utime(log, (time.time(), at.timestamp()))


def _state(tmp_path: Path, *, status: str, last_output_s: float | None,
           noticed_s: float | None, exit_code: int | None = 0) -> RunState:
    """last_output_s 是任务最后一次写日志离开始多少秒，None 表示日志已经不在；noticed_s 是面板隔多少秒才记下它结束。"""
    log = tmp_path / "job.log"
    if last_output_s is not None:
        log.write_text(CUT_SHORT, encoding="utf-8")
        _wrote_last(log, START + timedelta(seconds=last_output_s))
    noticed = None if noticed_s is None else (
        START + timedelta(seconds=noticed_s)).isoformat(timespec="seconds")
    return RunState(script="market_breadth", run_id="market_breadth_fake", pid=4321,
                    argv=["python", "-u", "scripts/run_market_breadth.py"], log_path=str(log),
                    started_at=START.isoformat(timespec="seconds"), status=status,
                    exit_code=exit_code, finished_at=noticed)


@pytest.mark.parametrize("status, exit_code", [
    (FAILED, None), (SUCCESS, None), (SUCCESS, 0), (FAILED, 1)])
def test_a_run_nobody_saw_end_counts_to_its_last_log_line(tmp_path, status, exit_code):
    state = _state(tmp_path, status=status, exit_code=exit_code, last_output_s=33,
                   noticed_s=TWO_DAYS_LATER)
    assert view.elapsed_seconds(state) == 33.0, "半分钟就断了的任务，被算成了隔两天才发现的那么长"


def test_a_run_seen_ending_reads_the_same_as_before(tmp_path):
    state = _state(tmp_path, status=SUCCESS, last_output_s=757.6, noticed_s=758)
    assert view.human_duration(view.elapsed_seconds(state)) == view.human_duration(758)


def test_a_log_touched_afterwards_does_not_stretch_the_run(tmp_path):
    state = _state(tmp_path, status=SUCCESS, last_output_s=5 * 24 * 3600, noticed_s=758)
    assert view.elapsed_seconds(state) == 758.0


def test_a_stopped_run_counts_to_the_moment_it_was_stopped(tmp_path):
    state = _state(tmp_path, status=STOPPED, exit_code=-15, last_output_s=400, noticed_s=758)
    assert view.elapsed_seconds(state) == 758.0, "停之前日志安静的那几分钟也是在跑"


def test_a_run_whose_log_is_gone_falls_back_to_the_recorded_end(tmp_path):
    state = _state(tmp_path, status=FAILED, exit_code=None, last_output_s=None, noticed_s=758)
    assert view.elapsed_seconds(state) == 758.0


def test_a_running_job_counts_to_now_however_quiet_its_log(tmp_path):
    state = _state(tmp_path, status=RUNNING, exit_code=None, last_output_s=33, noticed_s=None)
    assert view.elapsed_seconds(state, now=START + timedelta(seconds=758)) == 758.0


def test_last_output_at_is_when_the_log_was_last_written(tmp_path):
    state = _state(tmp_path, status=FAILED, last_output_s=33, noticed_s=758)
    assert process.last_output_at(state) == START + timedelta(seconds=33)
    Path(state.log_path).unlink()
    assert process.last_output_at(state) is None


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_a_task_found_dead_two_days_later_is_dated_now_but_timed_by_its_log(tmp_path):
    runs = tmp_path / "runs"
    (runs / "logs").mkdir(parents=True)
    log = runs / "logs" / "market_breadth_fake.log"
    log.write_text(CUT_SHORT, encoding="utf-8")
    started = datetime.now().replace(microsecond=0) - timedelta(seconds=TWO_DAYS_LATER)
    _wrote_last(log, started + timedelta(seconds=33))
    (runs / "market_breadth.json").write_text(json.dumps({
        "script": "market_breadth", "run_id": "market_breadth_fake", "pid": _dead_pid(),
        "argv": ["/bin/echo", "x"], "log_path": str(log),
        "started_at": started.isoformat(timespec="seconds"), "status": RUNNING,
        "exit_code": None, "finished_at": None}), encoding="utf-8")
    before = datetime.now().replace(microsecond=0)
    state = process.read_state("market_breadth", runs)
    assert (state.status, state.exit_code) == (FAILED, None)
    assert datetime.fromisoformat(state.finished_at) >= before, \
        "finished_at 要留着当“哪天发现的”用，不能改成日志的时刻"
    assert view.finished_on(state, datetime.fromisoformat(state.finished_at).date())
    assert view.elapsed_seconds(state) == 33.0


def test_a_task_that_ended_while_the_page_was_closed_is_timed_by_its_log(tmp_path):
    runs = tmp_path / "runs"
    started = process.start("echo_job", [sys.executable, "-c", "print('全部完成: 1 天')"], runs)
    process._CHILDREN[started.pid].wait()
    long_ago = datetime.now().replace(microsecond=0) - timedelta(hours=10)
    doc = json.loads((runs / "echo_job.json").read_text(encoding="utf-8"))
    (runs / "echo_job.json").write_text(
        json.dumps(doc | {"started_at": long_ago.isoformat(timespec="seconds")}), encoding="utf-8")
    _wrote_last(Path(started.log_path), long_ago + timedelta(seconds=40))
    state = process.read_state("echo_job", runs)
    assert (state.status, state.exit_code) == (SUCCESS, 0)
    assert view.elapsed_seconds(state) == 40.0, "关掉网页十小时后才回来看，不该算成跑了十小时"
