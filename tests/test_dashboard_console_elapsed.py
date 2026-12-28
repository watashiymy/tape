import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

from quant.runner import view
from tests.test_dashboard_console import _console, _fake_run, _last_runs

CUT_SHORT = ("正在连接数据源…\nlogin success!\n待补 60 天\n"
             "Traceback (most recent call last):\nKeyboardInterrupt\n")


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_a_task_cut_short_two_days_ago_shows_how_long_it_really_ran(tmp_path):
    log = _fake_run(tmp_path, "market_breadth", "running", log=CUT_SHORT, pid=_dead_pid(),
                    minutes_ago=43 * 60 + 44)
    doc = json.loads((tmp_path / "output" / "runs" / "market_breadth.json").read_text("utf-8"))
    last_line = datetime.fromisoformat(doc["started_at"]) + timedelta(seconds=33)
    os.utime(log, (time.time(), last_line.timestamp()))
    at = _console(tmp_path)
    assert not at.exception, at.exception
    said = _last_runs(at)
    assert len(said) == 1, said
    assert f"已用 {view.human_duration(33)}" in said[0], said
    assert "小时" not in said[0], f"半分钟就断了，却按小时算: {said}"
