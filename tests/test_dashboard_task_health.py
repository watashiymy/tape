import os
import time

import pytest
from streamlit.testing.v1 import AppTest

from tests.conftest import copy_app, goto_page
from tests.test_dashboard_console import SCAN_LOG, _console, _expanders, _fake_run, _guide, _log_tails

RUNNING_LOG = "\n".join(SCAN_LOG.splitlines()[:20]) + "\n"
MISSING = ("Traceback (most recent call last):\n"
           "\x1b[1;35mModuleNotFoundError\x1b[0m: \x1b[35mNo module named 'baostock'\x1b[0m\n")


def _notices(at) -> list[str]:
    return [e.proto.body for e in at.get("html") if 'class="qd-notice"' in e.proto.body]


def _quiet_run(tmp_path, job: str, minutes: float):
    path = _fake_run(tmp_path, job, "running", log=RUNNING_LOG, minutes_ago=30)
    then = time.time() - minutes * 60
    os.utime(path, (then, then))
    # 状态里的进程不是面板起的，静默满十分钟会被当成僵尸，所以这里只测十分钟以内。
    assert minutes < 10


def _page(tmp_path, title: str) -> AppTest:
    return goto_page(AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), title)


@pytest.mark.parametrize("page,job", [("任务控制台", "market_scan"), ("回测报告", "backtest"),
                                      ("任务控制台", "market_breadth")])
def test_a_run_without_progress_says_so_wherever_its_progress_is_shown(tmp_path, page, job):
    _quiet_run(tmp_path, job, 7.2)
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    notes = [n for n in _notices(at) if "没有新进展" in n]
    assert len(notes) == 1 and "已经 7 分钟" in notes[0] and "停止" in notes[0], _notices(at)
    assert not [c.value for c in at.main.caption if "预计剩余" in c.value], "卡住了还报剩余时间，自相矛盾"


@pytest.mark.parametrize("page,job", [("任务控制台", "market_scan"), ("回测报告", "backtest")])
def test_a_healthy_run_shows_no_such_note(tmp_path, page, job):
    _quiet_run(tmp_path, job, 2)
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    assert not [n for n in _notices(at) if "没有新进展" in n]


def test_a_missing_package_is_one_chinese_sentence_with_the_original_in_the_full_log(tmp_path):
    _fake_run(tmp_path, "daily_signal", "failed", log=MISSING, exit_code=1)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert [n for n in _notices(at) if "缺少运行组件 baostock" in n]
    assert _log_tails(at) == [], "原因已经说清了，英文原文只该留在「完整日志」里"
    full = _expanders(at, _guide().CONSOLE_FULL_LOG)
    assert len(full) == 1
    assert "ModuleNotFoundError: No module named 'baostock'" in full[0].code[0].value
    captions = " ".join(c.value for c in at.main.caption)
    assert "ModuleNotFoundError" not in captions and "错误" not in captions


def test_a_stopped_run_is_not_told_why_it_stopped(tmp_path):
    _fake_run(tmp_path, "market_scan", "stopped", log=RUNNING_LOG, exit_code=-15)
    at = _console(tmp_path)
    assert _notices(at) == []
