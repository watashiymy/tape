from datetime import date, datetime
from pathlib import Path

import pytest

from quant.runner import view
from quant.runner.process import FAILED, RUNNING, STOPPED, SUCCESS, RunState
from quant.runner.progress import Progress, parse_backtest, parse_market_scan

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCAN_LOG = (FIXTURES / "market_scan_sample.log").read_text(encoding="utf-8")
BACKTEST_LOG = (FIXTURES / "backtest_sample.log").read_text(encoding="utf-8")


def _state(**kw) -> RunState:
    base = dict(script="market_scan", run_id="market_scan_20260825_100000_000",
                pid=4321, argv=["python", "-u", "scripts/run_market_scan.py"],
                log_path="/tmp/x.log", started_at="2026-08-25T10:00:00",
                status="running", exit_code=None, finished_at=None)
    return RunState(**(base | kw))


def test_idle_pill_when_never_run():
    text, kind = view.status_pill(None)
    assert text == "空闲"
    assert kind == view.PILL_IDLE


@pytest.mark.parametrize("status, word, kind", [
    ("running", "运行中", "running"),
    ("success", "成功", "success"),
    ("stopped", "已停止", "idle"),
    ("failed", "失败", "failed"),
])
def test_pill_words_and_colors(status, word, kind):
    text, got = view.status_pill(_state(status=status, exit_code=0))
    assert word in text
    assert got == kind


def test_failed_pill_carries_exit_code():
    text, kind = view.status_pill(_state(status="failed", exit_code=3))
    assert "退出码 3" in text
    assert kind == view.PILL_FAILED


def test_failed_pill_says_unknown_when_exit_code_lost():
    text, _ = view.status_pill(_state(status="failed", exit_code=None))
    assert "未知" in text and "None" not in text


def test_unknown_status_pill_does_not_crash():
    text, kind = view.status_pill(_state(status="paused"))
    assert "paused" in text
    assert kind == view.PILL_IDLE


def test_pill_kinds_are_the_four_css_classes():
    assert {view.PILL_RUNNING, view.PILL_SUCCESS, view.PILL_FAILED, view.PILL_IDLE} == \
        {"running", "success", "failed", "idle"}


@pytest.mark.parametrize("seconds, text", [
    (None, "—"),
    (0, "0秒"),
    (45.4, "45秒"),
    (60, "1分0秒"),
    (758, "12分38秒"),
    (3905, "1小时5分"),
    (-3, "0秒"),
])
def test_human_duration(seconds, text):
    assert view.human_duration(seconds) == text


@pytest.mark.parametrize("seconds, text", [
    (None, ""),
    (0, ""),
    (-5, ""),
    (30, "~1分钟内"),
    (452.4, "~8分钟"),
    (3905, "~1小时5分钟"),
])
def test_human_eta(seconds, text):
    assert view.human_eta(seconds) == text


def test_progress_ratio_needs_both_current_and_total():
    assert view.progress_ratio(Progress()) is None
    assert view.progress_ratio(Progress(current=5)) is None
    assert view.progress_ratio(Progress(total=3010)) is None


def test_progress_ratio_value():
    assert view.progress_ratio(Progress(current=1800, total=3010)) == pytest.approx(0.598, abs=1e-3)


def test_progress_ratio_survives_zero_and_overflow():
    assert view.progress_ratio(Progress(current=5, total=0)) is None
    assert view.progress_ratio(Progress(current=9, total=3)) == 1.0


def _joined(*args, **kw) -> str:
    return "，".join(x for x in view.progress_lines(*args, **kw) if x)


def test_progress_lines_split_headline_from_detail():
    running = "\n".join(SCAN_LOG.splitlines()[:20])
    head, detail = view.progress_lines(parse_market_scan(running), elapsed_s=900,
                                       status="running")
    assert head == "扫描中，1800/3010（60%）"
    assert detail == "已用 15分0秒，预计剩余 ~8分钟，信号 58 条，失败 0 只"


def test_progress_lines_detail_is_empty_when_nothing_to_say():
    assert view.progress_lines(Progress(phase="启动中"), status="running") == ("启动中", "")


def test_progress_lines_headline_never_hides_the_phase():
    crashed = ("\n".join(SCAN_LOG.splitlines()[:20])
               + "\nTraceback (most recent call last):\nValueError: boom")
    head, _ = view.progress_lines(parse_market_scan(crashed), elapsed_s=900,
                                  status="running")
    assert head.startswith("异常退出")


def test_progress_lines_of_stopped_run_keeps_eta_out_of_both_lines():
    stopped = "\n".join(SCAN_LOG.splitlines()[:20])
    head, detail = view.progress_lines(parse_market_scan(stopped), elapsed_s=900,
                                       status="stopped")
    assert "预计剩余" not in head and "预计剩余" not in detail
    assert "扫描中" not in head and "扫描中" not in detail
    assert head.startswith("已停止")


def test_caption_of_running_scan_uses_real_log():
    running = "\n".join(SCAN_LOG.splitlines()[:20])
    caption = _joined(parse_market_scan(running), elapsed_s=900, status="running")
    # 剩余 673 / 1800 × 1210 ≈ 452 秒；已用的 900 秒是墙钟时间，不是日志里的 673 秒。
    assert caption == "扫描中，1800/3010（60%），已用 15分0秒，预计剩余 ~8分钟，信号 58 条，失败 0 只"


def test_caption_without_progress_falls_back_to_phase_and_elapsed():
    caption = _joined(Progress(phase="获取数据中"), elapsed_s=12, status="running")
    assert caption == "获取数据中，已用 12秒"


def test_caption_keeps_phase_when_progress_known():
    crashed = "\n".join(SCAN_LOG.splitlines()[:20]) + "\nTraceback (most recent call last):\nValueError: boom"
    caption = _joined(parse_market_scan(crashed), elapsed_s=900, status="running")
    assert caption.startswith("异常退出，1800/3010（60%）")


def test_caption_of_finished_backtest_carries_no_paths():
    p = parse_backtest(BACKTEST_LOG)
    assert len(p.outputs) == 2
    caption = _joined(p, elapsed_s=243, status="success")
    assert caption == "完成，已用 4分3秒", caption
    assert "output/" not in caption


def test_caption_never_shows_elapsed_when_unknown():
    assert _joined(Progress(phase="启动中"), status="running") == "启动中"


def test_caption_of_stopped_run_drops_eta_and_running_phase():
    stopped = "\n".join(SCAN_LOG.splitlines()[:20])
    caption = _joined(parse_market_scan(stopped), elapsed_s=900, status="stopped")
    assert caption == "已停止，1800/3010（60%），已用 15分0秒，信号 58 条，失败 0 只"


def test_caption_of_failed_run_without_traceback_says_failed():
    failed = "\n".join(SCAN_LOG.splitlines()[:20])
    caption = _joined(parse_market_scan(failed), elapsed_s=900, status="failed")
    assert caption.startswith("失败，1800/3010（60%）")
    assert "预计剩余" not in caption and "扫描中" not in caption


def test_caption_keeps_crashed_phase_from_log_but_still_no_eta():
    crashed = ("\n".join(SCAN_LOG.splitlines()[:20])
               + "\nTraceback (most recent call last):\nValueError: boom")
    caption = _joined(parse_market_scan(crashed), elapsed_s=900, status="failed")
    assert caption.startswith("异常退出，1800/3010（60%）")
    assert "预计剩余" not in caption


def test_caption_of_success_whose_log_is_gone_still_says_done():
    partial = "\n".join(SCAN_LOG.splitlines()[:20])
    caption = _joined(parse_market_scan(partial), elapsed_s=1500, status="success")
    assert caption.startswith("完成，1800/3010（60%）")
    assert "预计剩余" not in caption


def test_elapsed_of_running_job_counts_to_now():
    state = _state(started_at="2026-08-25T10:00:00")
    now = datetime.fromisoformat("2026-08-25T10:12:38")
    assert view.elapsed_seconds(state, now=now) == 758.0


def test_elapsed_of_finished_job_freezes_at_finished_at():
    state = _state(status="success", exit_code=0, finished_at="2026-08-25T10:12:38")
    now = datetime.fromisoformat("2026-08-26T09:00:00")
    assert view.elapsed_seconds(state, now=now) == 758.0


def test_elapsed_is_none_when_timestamp_unparsable():
    assert view.elapsed_seconds(_state(started_at="")) is None


def test_elapsed_never_negative():
    state = _state(started_at="2026-08-25T10:00:00")
    assert view.elapsed_seconds(state, now=datetime.fromisoformat("2026-08-25T09:00:00")) == 0.0


def test_started_text_says_today_or_the_full_date():
    state = _state(started_at="2026-08-25T09:07:41")
    assert view.started_text(state, date(2026, 8, 25)) == "今天 09:07"
    assert view.started_text(state, date(2026, 8, 26)) == "2026-08-25 09:07"


@pytest.mark.parametrize("started_at", [None, "", "不是时间"])
def test_started_text_is_empty_when_the_timestamp_is_unusable(started_at):
    assert view.started_text(_state(started_at=started_at), date(2026, 8, 25)) == ""


def test_finished_on_is_true_for_a_run_that_ended_that_day():
    state = _state(status="success", exit_code=0, finished_at="2026-08-25T18:21:07")
    assert view.finished_on(state, date(2026, 8, 25)) is True


def test_finished_on_is_false_for_an_older_run():
    state = _state(status="success", exit_code=0, finished_at="2026-08-22T18:21:07")
    assert view.finished_on(state, date(2026, 8, 25)) is False


def test_finished_on_compares_the_end_not_the_start():
    state = _state(status="success", exit_code=0,
                   started_at="2026-08-24T23:50:00", finished_at="2026-08-25T00:08:00")
    assert view.finished_on(state, date(2026, 8, 25)) is True
    assert view.finished_on(state, date(2026, 8, 24)) is False


@pytest.mark.parametrize("finished_at", [None, "", "不是时间"])
def test_finished_on_does_not_guess_when_the_timestamp_is_unusable(finished_at):
    assert view.finished_on(_state(finished_at=finished_at), date(2026, 8, 25)) is False


def test_start_enabled_when_nothing_runs():
    assert view.start_button_state(None, "backtest") == (False, "")


def test_start_disabled_and_tells_which_job_runs():
    disabled, notice = view.start_button_state("market_scan", "backtest")
    assert disabled is True
    assert "全市场扫描" in notice and "market_scan" not in notice


def test_start_disabled_for_the_running_job_itself():
    disabled, notice = view.start_button_state("market_scan", "market_scan")
    assert disabled is True and notice


def test_unknown_running_job_name_does_not_crash():
    disabled, notice = view.start_button_state("ghost", "backtest")
    assert disabled is True and "ghost" in notice


def test_busy_pill_is_idle_when_nothing_runs():
    assert view.busy_pill(None) == (view.IDLE_TEXT, view.PILL_IDLE)


def test_busy_pill_names_the_running_job_in_chinese():
    text, kind = view.busy_pill("market_scan")
    assert "全市场扫描" in text and "运行中" in text
    assert "market_scan" not in text
    assert kind == view.PILL_RUNNING


def test_busy_pill_of_an_unknown_job_name_does_not_crash():
    text, kind = view.busy_pill("ghost")
    assert "ghost" in text and kind == view.PILL_RUNNING


def test_unknown_text_never_claims_idle():
    assert "未知" in view.UNKNOWN_TEXT
    assert "空闲" not in view.UNKNOWN_TEXT


def test_no_output_note_speaks_up_when_a_stopped_run_left_nothing():
    p = Progress(phase="已停止", current=2500, total=3012,
                          extras={"信号": "130 条"}, outputs=())
    note = view.no_output_note(p, status=STOPPED, job_name="market_scan")
    assert "没有保存任何结果" in note
    assert "上一次" in note, "没说清页面上看到的是哪一次的结果"
    assert "第 1 只" in note, "没说清重跑是从头开始（不存在断点续跑）"


def test_no_output_note_points_at_the_signals_page_only():
    p = Progress(phase="已停止", current=2500, total=3012,
                 extras={"信号": "130 条"}, outputs=())
    note = view.no_output_note(p, status=STOPPED, job_name="market_scan")
    assert "「信号」页" in note and "页尾" not in note, note


def test_no_output_note_for_signal_tracking_does_not_talk_about_scanning():
    p = Progress(phase="异常退出", extras={}, outputs=())
    note = view.no_output_note(p, status=FAILED, job_name="daily_signal")
    assert "没有保存任何结果" in note and "「信号」页" in note, note
    assert "第 1 只" not in note and "整轮" not in note, note


def test_no_output_note_for_backtest_points_at_the_report_page():
    p = Progress(phase="异常退出", extras={}, outputs=())
    note = view.no_output_note(p, status=FAILED, job_name="backtest")
    assert "没有保存任何结果" in note and "「回测报告」" in note, note
    assert "「信号」页" not in note and "第 1 只" not in note, note


def test_no_output_note_of_an_unknown_job_still_says_the_one_true_thing():
    p = Progress(phase="异常退出", extras={}, outputs=())
    note = view.no_output_note(p, status=FAILED, job_name="mystery")
    assert "没有保存任何结果" in note and "页" not in note, note


def test_no_output_note_stays_quiet_when_there_is_something_to_show():
    done = Progress(phase="完成", current=3012, total=3012, extras={},
                             outputs=("output/scan/2026-09-01.csv",))
    assert view.no_output_note(done, status=SUCCESS, job_name="market_scan") == ""
    assert view.no_output_note(done, status=STOPPED, job_name="market_scan") == "", \
        "有产物就不该说「没有产物」"
    running = Progress(phase="扫描中", current=100, total=3012,
                                extras={}, outputs=())
    assert view.no_output_note(running, status=RUNNING, job_name="market_scan") == "", \
        "还在跑的时候说这句话等于劝人别等了"


def test_rerun_hint_names_the_parameters_it_will_reuse():
    from quant.runner import jobs
    hint = view.rerun_hint("market_scan", jobs.build_argv("market_scan", {"limit": 300}))
    assert "300" in hint and "沿用" in hint, hint

    day = view.rerun_hint("market_scan",
                          jobs.build_argv("market_scan", {"date": date(2026, 9, 1)}))
    assert "2026-09-01" in day, day


def test_rerun_hint_says_so_when_there_is_nothing_to_reuse():
    from quant.runner import jobs
    assert "默认" in view.rerun_hint("market_scan", jobs.build_argv("market_scan", {}))
    assert "默认" in view.rerun_hint("daily_signal", jobs.build_argv("daily_signal", {}))


def test_rerun_hint_does_not_promise_a_run_that_will_be_refused():
    hint = view.rerun_hint("market_scan", ["随便", "改", "过"])
    assert "改坏" in hint and "沿用" not in hint, hint


def test_params_summary_is_empty_when_everything_is_left_at_default():
    assert view.params_summary("market_scan", {"limit": None, "date": None}) == ""
    assert view.params_summary("backtest", {"strategy": None, "refresh": False}) == ""
    assert view.params_summary("daily_signal", {}) == ""


def test_params_summary_names_every_value_that_was_filled_in():
    s = view.params_summary("market_scan", {"limit": 30, "date": date(2026, 8, 24)})
    assert s == "只扫前 N 只 = 30、基准交易日 = 2026-08-24", s


def test_params_summary_speaks_to_users_not_in_internal_values():
    s = view.params_summary("backtest", {"strategy": "ma_cross", "refresh": True})
    assert "双均线交叉" in s and "ma_cross" not in s, s
    assert "重新下载全部行情" in s and "True" not in s, s


def test_rerun_hint_uses_the_same_wording_as_the_params_summary():
    from quant.runner import jobs
    values = {"strategy": "ma_cross", "refresh": True}
    hint = view.rerun_hint("backtest", jobs.build_argv("backtest", values))
    assert view.params_summary("backtest", values) in hint, hint
    assert "ma_cross" not in hint and "True" not in hint, hint


def test_rerun_hint_survives_a_state_file_whose_argv_is_not_a_list():
    assert "改坏" in view.rerun_hint("market_scan", None)


def test_bar_follow_up_is_quiet_when_nothing_needs_a_look():
    assert view.bar_follow_up(None, [None, SUCCESS]) is None
    assert view.bar_follow_up(None, []) is None


def test_bar_follow_up_points_at_the_console_while_a_job_runs():
    target, label = view.bar_follow_up("market_scan", [RUNNING, None])
    assert target == "console" and "任务控制台" in label and "日志" in label


def test_bar_follow_up_does_not_send_you_away_for_progress_that_is_right_here():
    _target, own = view.bar_follow_up("market_scan", [None, RUNNING])
    assert "日志" in own and "进度" not in own, own
    _target, other = view.bar_follow_up("backtest", [None, SUCCESS])
    assert "进度" in other and "日志" in other, other


def test_bar_follow_up_points_at_home_for_the_job_that_lives_there():
    target, label = view.bar_follow_up("market_breadth", [None])
    assert target == "home" and "市场概览" in label


@pytest.mark.parametrize("status", [FAILED, STOPPED])
def test_bar_follow_up_offers_the_last_log_after_a_run_that_did_not_finish(status):
    target, label = view.bar_follow_up(None, [SUCCESS, status])
    assert target == "console" and "上次" in label and "日志" in label


def test_bar_follow_up_prefers_the_running_job_over_an_old_failure():
    _target, label = view.bar_follow_up("backtest", [FAILED])
    assert "上次" not in label and "进度" in label
