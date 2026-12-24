import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from quant.runner import failure, process, progress, view

FIX = Path(__file__).resolve().parent / "fixtures"
TB = 'Traceback (most recent call last):\n  File "x.py", line 1, in <module>\n    main()\n'
ESC = "\x1b"


def _text(log: str, exit_code: int | None = 1) -> str:
    return failure.diagnose(log, exit_code).text


@pytest.mark.parametrize("log,expected", [
    (TB + "ModuleNotFoundError: No module named 'baostock'\n", "缺少运行组件 baostock"),
    (TB + "ModuleNotFoundError: No module named 'pandas.core'\n", "缺少运行组件 pandas，"),
    (TB + "ImportError: dlopen failed\n", "缺少运行组件，"),
    (TB + "quant.data.baostock_provider.SourceUnavailable: baostock 错误 10002007: 网络接收错误\n",
     "连不上数据源"),
    (TB + "ConnectionResetError: [Errno 54] Connection reset by peer\n", "连不上数据源"),
    (TB + "PermissionError: [Errno 13] Permission denied: 'output/scan/2026-08-26.csv'\n",
     "文件写不进去（output/scan/2026-08-26.csv）"),
    (TB + "OSError: [Errno 28] No space left on device\n", "文件写不进去。检查磁盘空间"),
    (TB + "quant.data.baostock_provider.BaostockError: baostock 错误 10001011: 黑名单用户。\n",
     "它的说法是「黑名单用户」"),
    ("\n全部 25 只标的的数据都停在 2026-08-26 之前：这是「数据未就绪」\n", "2026-08-26 的数据还没发布"),
    ("query_all_stock(2026-08-26) 返回空：2026-08-26 非交易日\n", "2026-08-26 的数据还没发布"),
    ("2026-08-29（周六）不是交易日，没有当日行情可算\n", "2026-08-29（周六）不是交易日"),
])
def test_common_causes_get_one_plain_chinese_sentence(log, expected):
    found = failure.diagnose(log, 1)
    assert expected in found.text and found.recognised, found
    assert "Error" not in found.text and "\n" not in found.text


def test_the_real_stale_and_breadth_logs():
    assert "2026-08-26 的数据还没发布" in _text((FIX / "daily_signal_stale_sample.log").read_text("utf-8"))
    assert _text((FIX / "market_breadth_failed.log").read_text("utf-8")).startswith("2026-08-14 拿不到数据")


def test_an_early_stop_names_the_count_and_the_cause():
    log = ("[25/3000] 信号 0 条，失败 0 只，耗时 9s\n失败清单（重试一次后仍失败）：\n"
           "  600001: PermissionError: [Errno 13] Permission denied: 'data/cache/600001.parquet'\n\n"
           "连续 20 只取数失败，提前停下（扫到 45/3000 只，没有保存结果）。最后一次的原因："
           "PermissionError: [Errno 13] Permission denied: 'data/cache/600001.parquet'\n")
    text = _text(log)
    assert text.startswith("连续 20 只股票取不到数据，已提前停下。文件写不进去"), text


def test_every_symbol_failing_reports_the_last_cause():
    log = ("失败清单（重试一次后仍失败）：\n  600001: ConnectionError: boom\n\n"
           "全部标的取数失败，没有一只完成判定——本轮没有任何结论\n")
    assert _text(log) == failure.NOTHING_FETCHED.format(cause=failure.SOURCE_DOWN)


def test_an_unknown_error_is_quoted_and_marked_as_not_recognised():
    found = failure.diagnose(TB + "KeyError: 'close'\nlogout success!\n", 1)
    assert "KeyError: 'close'" in found.text and not found.recognised
    assert "清单文件损坏" in _text(TB + "RuntimeError: 清单文件损坏: a.parquet\n")
    assert "RuntimeError" not in _text(TB + "RuntimeError: 清单文件损坏: a.parquet\n")


def test_only_the_last_error_of_a_chain_counts():
    chained = (TB + "ConnectionResetError: x\n\nDuring handling of the above exception, "
               "another exception occurred:\n\n" + TB + "KeyError: 'close'\n")
    assert "KeyError" in _text(chained)


def test_a_progress_line_is_never_passed_off_as_the_cause():
    log = "[425/3015] 信号 14 条，失败 0 只，耗时 855s\n"
    assert _text(log, None) == failure.VANISHED
    assert _text(log, -9) == failure.KILLED
    assert _text(log, 1) == failure.NO_CLUE


def test_a_scripts_own_parting_words_are_kept():
    assert _text("login success!\n配置里没有任何策略，拒绝空跑\n") == "配置里没有任何策略，拒绝空跑"


def _state(tmp_path, status: str, log: str = "", *, exit_code=None, quiet_min: float = 0):
    path = tmp_path / "x.log"
    path.write_text(log, encoding="utf-8")
    then = time.time() - quiet_min * 60
    os.utime(path, (then, then))
    return process.RunState(
        script="market_scan", run_id="x", pid=os.getpid(), argv=[], log_path=str(path),
        started_at=(datetime.now() - timedelta(minutes=quiet_min)).isoformat(timespec="seconds"),
        status=status, exit_code=exit_code)


def test_why_failed_reads_the_log_itself(tmp_path):
    log = TB + "ModuleNotFoundError: No module named 'baostock'\n"
    assert "缺少运行组件 baostock" in view.why_failed(_state(tmp_path, process.FAILED, log, exit_code=1))
    assert view.why_failed(_state(tmp_path, process.SUCCESS, log, exit_code=0)) == ""
    assert view.why_failed(_state(tmp_path, process.RUNNING, log)) == ""
    assert "手动停止" in view.why_failed(_state(tmp_path, process.STOPPED, log, exit_code=-15))


@pytest.mark.parametrize("minutes,expected", [(0, ""), (4.9, ""), (5.1, "已经 5 分钟"), (28.2, "已经 28 分钟")])
def test_no_progress_note_only_after_five_quiet_minutes(tmp_path, minutes, expected):
    note = view.no_progress_note(_state(tmp_path, process.RUNNING, "基准日\n", quiet_min=minutes))
    assert note.startswith(expected) and bool(note) == bool(expected), note
    assert not note or "停止" in note


def test_a_finished_run_never_says_it_is_stuck(tmp_path):
    assert view.no_progress_note(_state(tmp_path, process.SUCCESS, quiet_min=60)) == ""


def test_the_note_comes_well_before_the_run_would_be_written_off():
    assert view.NO_PROGRESS_S <= process.LOG_STALE_S / 2


def test_colour_codes_are_removed_from_old_logs(tmp_path):
    coloured = (f"Traceback (most recent call last):\n  File {ESC}[35m\"x.py\"{ESC}[0m, line 1\n"
                f"{ESC}[1;35mModuleNotFoundError{ESC}[0m: {ESC}[35mNo module named 'baostock'{ESC}[0m\n")
    state = _state(tmp_path, process.FAILED, coloured, exit_code=1)
    assert ESC not in process.read_log(state) and "[35m" not in process.read_log(state)
    assert "baostock" in view.why_failed(state)


def test_new_runs_write_no_colour_codes_even_when_the_panel_forces_them(tmp_path, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    code = "import os; print('FORCE_COLOR' in os.environ, flush=True); import nosuchmodule"
    state = process.start("backtest", [sys.executable, "-u", "-c", code], tmp_path / "runs")
    for _ in range(100):
        if (state := process.read_state("backtest", tmp_path / "runs")).status != process.RUNNING:
            break
        time.sleep(0.05)
    assert state.status == process.FAILED
    log = Path(state.log_path).read_text(encoding="utf-8")
    assert log.startswith("False\n") and "nosuchmodule" in log and ESC not in log


CONNECTING = "正在连接数据源…\n"
RETRY = "timed out\n接收数据异常，请稍后再试。\n与数据源的连接中断（网络接收错误），5 秒后重连（第 1/2 次）\n"
PARSERS = [progress.parse_market_scan, progress.parse_daily_signal, progress.parse_backtest,
           progress.parse_market_breadth]


@pytest.mark.parametrize("parse", PARSERS)
def test_connecting_and_reconnecting_show_up_as_the_phase(parse):
    assert parse(CONNECTING).phase == "连接数据源中"
    assert parse(CONNECTING + RETRY).phase == "与数据源的连接中断，正在重连（第 1/2 次）"
    assert parse(CONNECTING + RETRY + "timed out\n接收数据异常，请稍后再试。\n").phase.startswith("与数据源")
    assert "连接" not in parse(CONNECTING + RETRY + "login success!\n").phase


@pytest.mark.parametrize("parse", PARSERS)
def test_a_crash_after_reconnecting_is_a_crash(parse):
    p = parse(CONNECTING + RETRY + TB + "KeyError: 'x'\n")
    assert p.phase == progress.CRASHED and "KeyError" in p.extras["错误"]
