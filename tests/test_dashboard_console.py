import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from quant.runner import jobs, process, steps, view
from tests.conftest import (app_module, copy_app, element_path, goto_page, path_to_element,
                            sits_on_the_right, stub_navigation)

DASHBOARD = Path(__file__).resolve().parent.parent / "app" / "dashboard.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCAN_LOG = (FIXTURES / "market_scan_sample.log").read_text(encoding="utf-8")
BACKTEST_LOG = (FIXTURES / "backtest_sample.log").read_text(encoding="utf-8")
CONSOLE = "任务控制台"
CONSOLE_JOBS = ("market_scan", "daily_signal", "market_breadth", "backtest")
WITH_OPTIONS = tuple(name for name in CONSOLE_JOBS if jobs.JOBS[name].params)


def _htmls(at: AppTest) -> list[str]:
    """theme.inject() 的 <style> 也走 st.html：不滤掉的话，CSS 里的类名会让「页面上有某个类」的断言永远成立。"""
    return [b for e in at.get("html")
            if not (b := e.proto.body).lstrip().startswith("<style>")]


def _zone_heads(at: AppTest) -> list[str]:
    return [h for h in _htmls(at) if 'class="qd-section"' in h]


def _card_titles(at: AppTest) -> list[str]:
    return [h for h in _htmls(at) if 'class="qd-task-title"' in h]


def _card_metas(at: AppTest) -> list[str]:
    return [h for h in _htmls(at) if 'class="qd-task-status"' in h]


def _card_block(at: AppTest, name: str):
    best = None
    for block in _descend(at.main):
        if (getattr(block, "type", "") == "flex_container" and block.proto.flex_container.border
                and f"start_{name}" in _keys_under(block)):
            best = block  # 自外向里展开，最后一个符合的才是最里层，不能一找到就返回
    assert best is not None, f"找不到 {name} 的卡片"
    return best


def _card_html(at: AppTest, name: str) -> list[str]:
    return [b for e in _descend(_card_block(at, name))
            if (b := getattr(getattr(e, "proto", None), "body", None)) and "qd-" in b]


def _card_meta(at: AppTest, name: str) -> str:
    return next((h for h in _card_html(at, name) if 'class="qd-task-status"' in h), "")


def _expanders(at: AppTest, label: str) -> list:
    return [e for e in at.expander if e.label == label]


def _descend(block):
    yield block
    for child in getattr(block, "children", {}).values():
        yield from _descend(child)


def _keys_under(block) -> set[str]:
    return {k for e in _descend(block) if (k := getattr(e, "key", None))}


def _guide():
    return app_module("guide")


def _log_tails(at: AppTest) -> list[str]:
    """不能直接数 at.code：折叠区里的日志全文也在里面，分不清日志尾部是不是摊在卡片上。"""
    return [el.value for block in _descend(at.main)
            if getattr(block, "type", "") == "flex_container" and block.proto.autoscroll
            for el in _descend(block) if getattr(el, "type", "") == "code"]


def _kinds(at: AppTest) -> list[str]:
    return [getattr(e, "type", "") for e in _descend(at.main)]


def _console(tmp_path: Path) -> AppTest:
    dashboard = copy_app(tmp_path)
    return goto_page(AppTest.from_file(str(dashboard), default_timeout=30).run(),
                     CONSOLE)


def _fake_run(root: Path, job: str, status: str, *, log: str = "", exit_code=None,
              argv: list[str] | None = None, minutes_ago: float = 3.0,
              pid: int | None = None, finished_days_ago: float = 0.0) -> Path:
    runs = root / "output" / "runs"
    (runs / "logs").mkdir(parents=True, exist_ok=True)
    log_path = runs / "logs" / f"{job}_20260825_100000_000.log"
    log_path.write_text(log, encoding="utf-8")
    started = datetime.now() - timedelta(minutes=minutes_ago)
    payload = {
        "script": job, "run_id": f"{job}_20260825_100000_000",
        # running 时 pid 必须是活着的进程，否则 read_state 会把它改判成 failed，所以用测试进程自己的。
        "pid": pid if pid is not None else os.getpid(),
        "argv": argv or [sys.executable, "-u", jobs.JOBS[job].script],
        "log_path": str(log_path),
        "started_at": started.isoformat(timespec="seconds"),
        "status": status, "exit_code": exit_code,
        "finished_at": None if status == "running" else (
            datetime.now() - timedelta(days=finished_days_ago)).isoformat(timespec="seconds"),
    }
    (runs / f"{job}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return log_path


def _last_runs(at: AppTest) -> list[str]:
    return [c.value for c in at.main.caption if c.value.startswith("上次运行：")]


def _started(root: Path, job: str) -> str:
    return view.started_text(process.read_state(job, root / "output" / "runs"), date.today())


def test_home_is_the_default_landing_page(tmp_path):
    dashboard = copy_app(tmp_path)
    at = AppTest.from_file(str(dashboard), default_timeout=30).run()
    assert not at.exception
    heads = [e.proto.body for e in at.get("html") if 'class="qd-head"' in e.proto.body]
    assert heads and 'class="qd-title">市场概览<' in heads[0], heads
    at = goto_page(at, CONSOLE)
    assert not at.exception
    heads = [e.proto.body for e in at.get("html") if 'class="qd-head"' in e.proto.body]
    assert heads and f'class="qd-title">{CONSOLE}<' in heads[0], heads


def _guide_links(at: AppTest) -> list[str]:
    return [el.proto.label for el in at.get("page_link") if "使用说明" in el.proto.label]


def test_console_points_first_time_users_at_the_guide(tmp_path):
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    assert _guide_links(at) == ["第一次用？先看「使用说明」"], _guide_links(at)


def test_the_first_run_hint_disappears_once_anything_has_run(tmp_path):
    _fake_run(tmp_path, "backtest", "success", log="全部完成: 2 个策略\n", exit_code=0)
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    assert _guide_links(at) == [], _guide_links(at)


def test_the_first_run_hint_stays_quiet_when_the_state_file_is_corrupt(tmp_path):
    runs = tmp_path / "output" / "runs"
    runs.mkdir(parents=True)
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    assert _guide_links(at) == []


def test_every_job_has_a_card(tmp_path):
    assert set(CONSOLE_JOBS) == set(jobs.JOBS)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    text = " ".join(_card_titles(at))
    for name in CONSOLE_JOBS:
        label = jobs.JOBS[name].label
        assert f'class="qd-task-title">{label}<' in text, f"缺少「{label}」卡片，实际: {text}"
    for name in CONSOLE_JOBS:
        assert at.button(f"start_{name}"), name


def test_empty_state_when_nothing_ever_ran(tmp_path):
    at = _console(tmp_path)
    assert not at.exception
    keys = [b.key for b in at.button]
    for name in CONSOLE_JOBS:
        assert at.button(f"start_{name}").disabled is False, name
        assert f"stop_{name}" not in keys, f"{name} 空闲着却有停止按钮"
    for name in WITH_OPTIONS:
        assert at.button(f"rerun_{name}").disabled is True, name
    metas = _card_metas(at)
    assert len(metas) == len(CONSOLE_JOBS), metas
    assert all(steps.UNKNOWN in _card_meta(at, name) for name in WITH_OPTIONS), metas
    assert _guide().FACTS["breadth_first_run"] in _card_meta(at, "market_breadth"), "点之前要看得到要多久"
    titles = _card_titles(at)
    assert len(titles) == len(CONSOLE_JOBS), titles
    for head in titles:
        assert "空闲" in head and "qd-pill-idle" in head, head
    plain = _zone_heads(at)
    assert not [h for h in plain if "qd-pill-" in h], plain
    assert [h for h in plain if "每日流水线" in h], plain
    assert [h for h in plain if "研究工具" in h], plain
    assert len(plain) == 2, plain
    rows = [e.proto.body for e in at.get("html") if 'class="qd-manual-row"' in e.proto.body]
    assert len(rows) == 1 and "人工步骤" in rows[0] and "加进信号池" in rows[0], rows
    links = [el.proto.label for el in at.get("page_link")]
    assert "去看扫描结果" in links and "去增删信号池" in links, links


def test_console_page_starts_no_process(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(process, "start", lambda *a, **k: calls.append(a))
    _console(tmp_path)
    assert calls == []


def test_start_buttons_all_disabled_while_a_job_runs(tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG.split("已保存")[0])
    at = _console(tmp_path)
    assert not at.exception, at.exception
    for name in CONSOLE_JOBS:
        assert at.button(f"start_{name}").disabled is True, f"{name} 的开始按钮没被互斥禁用"
    notices = [c.value for c in at.caption]
    assert any("全市场扫描" in n and "正在运行" in n for n in notices), notices


def test_stop_button_exists_only_on_the_running_card(tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG.split("已保存")[0])
    at = _console(tmp_path)
    keys = [b.key for b in at.button]
    assert at.button("stop_market_scan").disabled is False
    assert "stop_backtest" not in keys and "stop_daily_signal" not in keys, keys
    assert at.button("start_market_scan").disabled is True, "主按钮还在原位，只是禁用"
    assert at.button("rerun_market_scan").disabled is True, "运行中不得重跑（互斥）"


def test_the_running_card_does_not_repeat_the_mutex_notice_about_itself(tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG.split("已保存")[0])
    at = _console(tmp_path)
    notices = [c.value for c in at.caption if "正在运行" in c.value]
    assert len(notices) == len(CONSOLE_JOBS) - 1, notices


def test_failed_state_shows_exit_code(tmp_path):
    _fake_run(tmp_path, "backtest", "failed", exit_code=3,
              log="login success!\nTraceback (most recent call last):\nValueError: boom\n")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert any("退出码 3" in h and "qd-pill-failed" in h for h in _card_titles(at)), \
        _card_titles(at)


def test_stopped_state_shows_badge_and_reenables_start(tmp_path):
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15,
              log=SCAN_LOG.split("已保存")[0])
    at = _console(tmp_path)
    assert any("已停止" in h and "qd-pill-idle" in h for h in _card_titles(at)), _card_titles(at)
    assert at.button("start_market_scan").disabled is False, "停掉的任务不该继续占着互斥"


def test_running_scan_shows_progress_bar_with_real_percent(tmp_path):
    _fake_run(tmp_path, "market_scan", "running",
              log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _console(tmp_path)
    bars = at.get("progress")
    assert len(bars) == 1, f"运行中且有 current/total 时应有且仅有一个进度条，实际 {len(bars)}"
    # 1800/3010 = 59.8%，st.progress 取整是截断，所以是 59。
    assert bars[0].proto.value == 59
    assert "1800/3010" in bars[0].proto.text
    assert "预计剩余" not in bars[0].proto.text, bars[0].proto.text
    assert any("预计剩余" in c.value for c in at.main.caption), \
        [c.value for c in at.main.caption]


def test_the_stop_button_on_a_card_sits_to_the_right_of_the_progress(tmp_path):
    _fake_run(tmp_path, "market_scan", "running",
              log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _console(tmp_path)
    row = element_path(at, "stop_market_scan")[-1]
    kinds = [getattr(e, "type", "") for e in row.children.values()]
    assert kinds == ["progress", "button"], f"进度那一行应是「进度条、停止」: {kinds}"
    assert sits_on_the_right(at, "stop_market_scan")
    # 停止不能和开始在同一行：任务跑完那一刻，光标底下的按钮会从停止变成开始，再点一下就误启动。
    assert not [n for n in element_path(at, "start_market_scan") if n is row]


def test_stopped_midway_scan_shows_where_it_stopped_without_faking_eta(tmp_path):
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15,
              log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _console(tmp_path)
    assert not at.exception, at.exception
    bars = at.get("progress")
    assert len(bars) == 1, f"停在 60% 也该看得见停在哪儿，实际进度条 {len(bars)} 个"
    text = " ".join([bars[0].proto.text, *(c.value for c in at.main.caption)])
    assert "1800/3010" in text and "已用" in text, text
    assert "预计剩余" not in text, f"任务已停止却还在报 ETA: {text}"
    assert "扫描中" not in text, f"任务已停止却还在说「扫描中」: {text}"
    assert "已停止" in bars[0].proto.text, bars[0].proto.text
    assert at.get("status") == [], "已终止的任务不该再转圈"


def test_crashed_scan_does_not_extrapolate_eta_either(tmp_path):
    _fake_run(tmp_path, "market_scan", "failed", exit_code=1,
              log="\n".join(SCAN_LOG.splitlines()[:20])
                  + "\nTraceback (most recent call last):\nValueError: boom\n")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    bar_text = at.get("progress")[0].proto.text
    assert bar_text.startswith("异常退出，1800/3010"), bar_text
    everything = " ".join([bar_text, *(c.value for c in at.main.caption)])
    assert "预计剩余" not in everything, f"任务已崩溃却还在报 ETA: {everything}"


def test_running_job_without_parsable_progress_shows_spinner(tmp_path):
    _fake_run(tmp_path, "daily_signal", "running", log="login success!\n")
    at = _console(tmp_path)
    assert at.get("progress") == [], "无 current/total 时不许画进度条"
    assert len(at.status) == 1 and at.status[0].state == "running"
    assert at.status[0].label == "获取数据中", at.status[0].label
    assert any("已用" in c.value for c in at.main.caption), \
        [c.value for c in at.main.caption]


def test_log_tail_is_30_lines_and_expander_has_everything(tmp_path):
    full = "\n".join(f"line {i}" for i in range(1, 41))
    _fake_run(tmp_path, "daily_signal", "running", log=full)
    at = _console(tmp_path)
    codes = [c.value for c in at.code]
    assert _log_tails(at) == ["\n".join(f"line {i}" for i in range(11, 41))], \
        "摊在卡片上的应是最后 30 行"
    assert full in codes, "expander 里应有完整日志"
    assert any("完整日志" in e.label for e in at.expander)


def test_corrupt_state_file_shows_error_not_crash(tmp_path):
    runs = tmp_path / "output" / "runs"
    runs.mkdir(parents=True)
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    at = _console(tmp_path)
    assert not at.exception, f"损坏状态文件不该崩页: {at.exception}"
    assert any("损坏" in e.value for e in at.error), [e.value for e in at.error]


def test_finished_scan_shows_result_table(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-24.csv").write_text(
        "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
        # 代码取 000020：带前导零，被读成数字时才看得出来。
        "2026-08-24,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n", encoding="utf-8")
    _fake_run(tmp_path, "market_scan", "success", exit_code=0, log=SCAN_LOG)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert len(at.dataframe) == 1, "成功后应展示当次扫描 CSV"
    assert at.dataframe[0].value["symbol"].tolist() == ["000020"]


def _finished_scan(tmp_path) -> Path:
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    csv = scan / "2026-08-24.csv"
    csv.write_text(
        "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
        "2026-08-24,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n", encoding="utf-8")
    _fake_run(tmp_path, "market_scan", "success", exit_code=0, log=SCAN_LOG)
    return csv


def test_the_scan_result_card_says_whether_it_was_a_trial_run(tmp_path):
    from datetime import datetime as _dt

    from quant.signal import scan_meta

    csv = _finished_scan(tmp_path)
    scan_meta.save_meta(scan_meta.ScanMeta(
        date=date(2026, 8, 24), scanned=3, pool_total=3010, limit=3, signals=1,
        skipped={"no_signal": 2}, failed=0, elapsed_s=8.0,
        started_at=_dt(2026, 8, 24, 18, 0, 0)), csv)

    at = _console(tmp_path)

    assert not at.exception, at.exception
    blob = "\n".join(_htmls(at))
    assert "试跑 3 只" in blob, blob


def test_an_old_scan_product_shows_unknown_scope_in_the_console(tmp_path):
    _finished_scan(tmp_path)

    at = _console(tmp_path)

    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]
    assert "范围未知" in "\n".join(_htmls(at))


def test_finished_backtest_shows_metrics_of_every_strategy(tmp_path):
    for name, n_trades in (("ma_cross_20260826_112606", 243), ("donchian_20260826_112606", 436)):
        run = tmp_path / "output" / name
        run.mkdir(parents=True)
        (run / "metrics.json").write_text(json.dumps({"n_trades": n_trades}), encoding="utf-8")
    _fake_run(tmp_path, "backtest", "success", exit_code=0, log=BACKTEST_LOG)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    blob = "\n".join(_htmls(at))
    for n in ("243", "436"):
        assert f'class="qd-metric-value">{n}<' in blob, blob
    assert at.metric == [], "指标卡已改成 .qd-metric，不该再有 st.metric"


def test_finished_backtest_names_its_stocks_like_the_report_page_does(tmp_path):
    for name, stock in (("ma_cross_20260825_100000", "000333"), ("ma_cross_20260826_112606", "600519"),
                        ("donchian_20260826_112606", "600519")):
        run = tmp_path / "output" / name
        run.mkdir(parents=True)
        for file, text in (("metrics.json", '{"n_trades": 1}'), ("report.html", ""),
                           ("trades.csv", "symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n"),
                           ("config_snapshot.json", json.dumps({"universe": [stock]}))):
            (run / file).write_text(text, encoding="utf-8")
    _fake_run(tmp_path, "backtest", "success", exit_code=0, log=BACKTEST_LOG)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    shown = [c.value for c in at.caption if " 组 · " in c.value]
    assert len(shown) == 2 and all("B 组" in s for s in shown), shown
    overview = goto_page(at, "回测报告").get("dataframe")[0].value
    assert overview["股票"].tolist() == ["B 组 · 1 只", "B 组 · 1 只", "A 组 · 1 只"]


def test_missing_result_file_warns_instead_of_crashing(tmp_path):
    _fake_run(tmp_path, "market_scan", "success", exit_code=0, log=SCAN_LOG)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert at.warning, "产物读不到时应有 st.warning"


def test_limit_widget_carries_the_whitelist_bounds(tmp_path):
    at = _console(tmp_path)
    widget = at.number_input("market_scan_limit")
    assert widget.min == 1, f"下界应为 1，实际 {widget.min}"
    assert widget.max == jobs.LIMIT_MAX, f"上界应为 {jobs.LIMIT_MAX}，实际 {widget.max}"


def test_start_failure_from_runner_is_shown_not_raised(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("「全市场扫描」正在运行，同时只允许一个任务（baostock 单会话）")

    monkeypatch.setattr(process, "start", boom)
    at = _console(tmp_path)
    at.button("start_backtest").click().run()
    assert not at.exception, f"启动失败不该崩页: {at.exception}"
    assert any("启动失败" in e.value and "正在运行" in e.value for e in at.error), \
        [e.value for e in at.error]


def test_start_button_builds_whitelisted_argv(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _console(tmp_path)
    at.number_input("market_scan_limit").set_value(30).run()
    at.button("start_market_scan").click().run()
    assert len(started) == 1, started
    job_name, argv, runs_dir = started[0]
    assert job_name == "market_scan"
    assert argv == [sys.executable, "-u", jobs.JOBS["market_scan"].script, "--limit", "30"]
    assert Path(runs_dir) == tmp_path / "output" / "runs"


def test_date_picker_value_reaches_argv(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _console(tmp_path)
    at.date_input("market_scan_date").set_value(date(2026, 8, 24)).run()
    at.button("start_market_scan").click().run()
    assert [a[1] for a in started] == [
        [sys.executable, "-u", jobs.JOBS["market_scan"].script, "--date", "2026-08-24"]]


def test_strategy_dropdown_and_refresh_flag_reach_argv(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _console(tmp_path)
    at.selectbox("backtest_strategy").set_value("ma_cross").run()
    at.checkbox("backtest_refresh").set_value(True).run()
    at.button("start_backtest").click().run()
    assert [a[1] for a in started] == [
        [sys.executable, "-u", jobs.JOBS["backtest"].script,
         "--strategy", "ma_cross", "--refresh"]]


def test_strategy_dropdown_displays_chinese_labels_but_the_value_is_the_key(tmp_path,
                                                                            monkeypatch):
    from quant.strategy import REGISTRY, strategy_label

    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _console(tmp_path)
    box = at.selectbox("backtest_strategy")
    assert box.options == ["全部"] + [strategy_label(k) for k in REGISTRY], \
        "选项的显示文案应是中文显示名（「全部」除外）"
    assert "双均线交叉" in box.options and "ma_cross" not in box.options
    box.set_value("ma_cross").run()
    assert at.selectbox("backtest_strategy").value == "ma_cross", "底层值必须仍是键"
    at.button("start_backtest").click().run()
    assert [a[1] for a in started] == [
        [sys.executable, "-u", jobs.JOBS["backtest"].script,
         "--strategy", "ma_cross"]], "argv 里传的必须是键，不是中文"


def test_finished_scan_result_table_displays_the_strategy_label(tmp_path):
    csv = _finished_scan(tmp_path)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    shown = at.dataframe[0].value
    shown = getattr(shown, "data", shown)
    assert shown["strategy"].tolist() == ["双均线交叉"]
    assert "ma_cross" in csv.read_text(encoding="utf-8"), "导出物是数据，保持键"


def test_strategy_all_option_omits_the_flag(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _console(tmp_path)
    assert at.selectbox("backtest_strategy").value == "全部", "默认应为「全部」"
    at.button("start_backtest").click().run()
    assert [a[1] for a in started] == [
        [sys.executable, "-u", jobs.JOBS["backtest"].script]], "「全部」不该拼进 argv"
    assert not at.error, [e.value for e in at.error]


def test_corrupt_state_file_offers_no_start_button(tmp_path):
    runs = tmp_path / "output" / "runs"
    runs.mkdir(parents=True)
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert list(at.button) == [], f"互斥状态未知却给了按钮: {[b.label for b in at.button]}"


def test_rerun_button_reuses_last_argv(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    argv = [sys.executable, "-u", jobs.JOBS["market_scan"].script, "--limit", "30"]
    _fake_run(tmp_path, "market_scan", "success", exit_code=0, log=SCAN_LOG, argv=argv)
    at = _console(tmp_path)
    at.button("rerun_market_scan").click().run()
    assert [a[1] for a in started] == [argv]


def test_rerun_refuses_tampered_argv(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    _fake_run(tmp_path, "market_scan", "success", exit_code=0, log=SCAN_LOG,
              argv=[sys.executable, "-u", "-c", "print('pwned')"])
    at = _console(tmp_path)
    at.button("rerun_market_scan").click().run()
    assert started == [], f"被篡改的 argv 竟然被执行了: {started}"
    assert at.error, "应提示无法重跑"


def test_stop_button_calls_stop_not_kill(tmp_path, monkeypatch):
    stopped: list = []
    monkeypatch.setattr(process, "stop", lambda state, runs_dir: stopped.append(state))
    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG.split("已保存")[0])
    at = _console(tmp_path)
    at.button("stop_market_scan").click().run()
    assert len(stopped) == 1 and stopped[0].script == "market_scan"


def _run_every(fragment_fn):
    """st.fragment 不对外暴露 run_every，只能从它的闭包变量里取。"""
    cells = dict(zip(fragment_fn.__code__.co_freevars,
                     (c.cell_contents for c in fragment_fn.__closure__ or ())))
    assert "run_every" in cells, f"streamlit 内部结构变了，闭包变量: {list(cells)}"
    return cells["run_every"]


def test_idle_cards_do_not_poll(tmp_path, monkeypatch):
    import importlib.util

    dashboard = copy_app(tmp_path)
    stub_navigation(monkeypatch, CONSOLE)
    spec = importlib.util.spec_from_file_location("dashboard_console_probe",
                                                  dashboard)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    console, ui = app_module("pages_console"), app_module("ui")

    assert _run_every(console._card_idle) is None
    assert _run_every(console._card_live) == ui.AUTO_REFRESH_S
    assert console._card_for(None) is console._card_idle
    assert console._card_for("market_scan") is console._card_live


def test_card_requests_full_rerun_when_the_running_job_finishes(tmp_path, monkeypatch):
    import streamlit as st

    reruns: list[int] = []
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    _fake_run(tmp_path, "market_scan", "success", exit_code=0, log=SCAN_LOG)
    at = _console(tmp_path)
    real_any_running = process.any_running
    real_read_state = process.read_state
    entered_card = {"yes": False}

    def read_state_probe(*a, **kw):
        # 卡片一开始就调 read_state，用它分开「整页快照时还在跑」和「卡片再问时已跑完」两个阶段；
        # 不能数 any_running 的调用次数：页头也会调一次，会错位。
        entered_card["yes"] = True
        return real_read_state(*a, **kw)

    def any_running_that_just_finished(runs_dir):
        if entered_card["yes"]:
            return real_any_running(runs_dir)
        return "market_scan"

    monkeypatch.setattr(process, "read_state", read_state_probe)
    monkeypatch.setattr(process, "any_running", any_running_that_just_finished)
    reruns.clear()
    at.run()
    # AppTest 不模拟 fragment 局部重跑，只能断言重跑请求发出去了。
    assert reruns, "任务已经结束，卡片却没请求整页重跑——轮询会一直空转下去"


def test_start_click_requests_full_rerun(tmp_path, monkeypatch):
    import streamlit as st

    reruns: list[int] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: None)
    at = _console(tmp_path)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.button("start_daily_signal").click().run()
    # AppTest 的点击本来就整页重跑，渲染结果看不出差别，只能断言重跑请求发出去了。
    assert reruns, "点了开始却没请求整页重跑"


def test_stop_click_requests_full_rerun(tmp_path, monkeypatch):
    import streamlit as st

    reruns: list[int] = []
    monkeypatch.setattr(process, "stop", lambda state, runs_dir: None)
    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG.split("已保存")[0])
    at = _console(tmp_path)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.button("stop_market_scan").click().run()
    assert reruns, "点了停止却没请求整页重跑"


@pytest.mark.parametrize("page", ["回测报告", "个股K线", "信号", CONSOLE])
def test_all_pages_still_render(tmp_path, page):
    dashboard = copy_app(tmp_path)
    at = goto_page(AppTest.from_file(str(dashboard), default_timeout=30).run(), page)
    assert not at.exception, f"页面 {page} 抛异常: {at.exception}"


def test_a_corrupt_scan_meta_does_not_take_the_whole_page_down(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-09-01.csv").write_text("date,symbol\n", encoding="utf-8")
    (scan / "2026-09-01.meta.json").write_text("{ broken json", encoding="utf-8")

    at = _console(tmp_path)

    assert not at.exception, at.exception
    for name in CONSOLE_JOBS:
        assert at.button(f"start_{name}"), f"{name} 的开始按钮不见了"
    warnings = [w.value for w in at.main.warning]
    assert any("损坏" in w for w in warnings), f"没有如实说文件坏了：{warnings}"


def test_the_rerun_hint_is_plain_sight_text_naming_the_parameters(tmp_path):
    _fake_run(tmp_path, "market_scan", "success",
              argv=[sys.executable, "-u", jobs.JOBS["market_scan"].script,
                    "--date", "2026-09-01"],
              log=SCAN_LOG)
    at = _console(tmp_path)
    assert not at.exception, at.exception

    captions = [c.value for c in at.main.caption]
    assert any("沿用上次参数" in c and "2026-09-01" in c for c in captions), \
        f"页面上没写清要重跑哪一天：{captions}"
    assert sum("没有可沿用的参数" in c for c in captions) == len(WITH_OPTIONS) - 1, captions
    assert not at.button("rerun_market_scan").help, "同一句话已经写在按钮上方，悬停里不放第二遍"


def test_each_card_has_exactly_one_primary_button_with_its_own_label(tmp_path):
    at = _console(tmp_path)
    assert not at.exception, at.exception
    guide = _guide()
    for name in CONSOLE_JOBS:
        btn = at.button(f"start_{name}")
        assert btn.label == guide.CONSOLE_START[name], btn.label
        assert btn.proto.type == "primary", f"{name} 的开始不是主按钮"
        assert btn.proto.icon == ":material/play_arrow:", btn.proto.icon
    primary = [b.key for b in at.button if b.proto.type == "primary"]
    assert sorted(primary) == sorted(["update_start", *(f"start_{n}" for n in CONSOLE_JOBS)]), \
        f"主按钮只该是右上角的「更新」和每张卡片的开始: {primary}"


def test_only_the_scan_card_offers_a_trial_run(tmp_path):
    at = _console(tmp_path)
    trials = [b for b in at.button if b.key.startswith("trial_")]
    assert [b.key for b in trials] == ["trial_market_scan"]
    assert trials[0].label == _guide().CONSOLE_TRIAL_LABEL
    assert trials[0].proto.type == "secondary", "试跑是次按钮：主按钮只有一个"
    assert trials[0].help == _guide().CONSOLE_TRIAL_HELP


def test_trial_button_starts_a_scan_limited_to_the_trial_size(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _console(tmp_path)
    at.button("trial_market_scan").click().run()
    assert [a[:2] for a in started] == [(
        "market_scan",
        [sys.executable, "-u", jobs.JOBS["market_scan"].script,
         "--limit", str(jobs.TRIAL_LIMIT)])], started
    assert not at.error, [e.value for e in at.error]


def test_trial_button_keeps_the_chosen_date_but_not_a_typed_limit(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _console(tmp_path)
    at.number_input("market_scan_limit").set_value(30).run()
    at.date_input("market_scan_date").set_value(date(2026, 8, 24)).run()
    at.button("trial_market_scan").click().run()
    assert [a[1] for a in started] == [
        [sys.executable, "-u", jobs.JOBS["market_scan"].script,
         "--limit", str(jobs.TRIAL_LIMIT), "--date", "2026-08-24"]]


def test_trial_button_obeys_the_global_mutex(tmp_path):
    _fake_run(tmp_path, "backtest", "running", log="login success!\n")
    at = _console(tmp_path)
    assert at.button("trial_market_scan").disabled is True, "别的任务在跑，试跑也不许点"


def test_params_and_rerun_live_in_a_collapsed_options_expander(tmp_path):
    at = _console(tmp_path)
    options = _expanders(at, _guide().CONSOLE_OPTIONS)
    assert len(options) == len(WITH_OPTIONS), "没有参数的任务，折叠区里只会剩一个和「开始」一样的重跑"
    assert all(e.proto.expanded is False for e in options), "更多选项默认该是收起的"
    inside = set().union(*(_keys_under(e) for e in options))
    widgets = {f"{job.name}_{p.name}" for name in CONSOLE_JOBS
               for job in [jobs.JOBS[name]] for p in job.params if p.on_console}
    assert widgets <= inside, f"有参数控件露在折叠区外面: {sorted(widgets - inside)}"
    assert {b.key for b in at.button if b.key.startswith("rerun_")} == {f"rerun_{n}" for n in WITH_OPTIONS}
    assert {f"rerun_{n}" for n in WITH_OPTIONS} <= inside, sorted(inside)
    assert not {f"start_{n}" for n in CONSOLE_JOBS} & inside, "主按钮不该被藏进折叠区"


def _callouts(at: AppTest) -> list[str]:
    return [h for h in _htmls(at) if 'class="qd-callout"' in h]


def _page_links(at: AppTest) -> list[str]:
    return [el.proto.label for el in at.get("page_link")]


def test_first_time_visitors_are_pointed_at_the_trial_button(tmp_path):
    at = _console(tmp_path)
    assert not at.exception, at.exception
    guide = _guide()
    callouts = _callouts(at)
    assert len(callouts) == 1, callouts
    assert guide.CONSOLE_TRIAL_LABEL in callouts[0], callouts[0]
    assert guide.CONSOLE_FIRST_RUN_LINK in _page_links(at), _page_links(at)


def test_the_first_time_callout_is_gone_once_anything_has_run(tmp_path):
    _fake_run(tmp_path, "backtest", "success", log="全部完成: 2 个策略\n", exit_code=0)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert _callouts(at) == []
    assert _guide().CONSOLE_FIRST_RUN_LINK not in _page_links(at)


def test_the_first_time_callout_stays_quiet_when_the_state_file_is_corrupt(tmp_path):
    runs = tmp_path / "output" / "runs"
    runs.mkdir(parents=True)
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert _callouts(at) == []


def test_the_rerun_button_sits_right_of_the_line_that_says_what_it_reruns(tmp_path):
    _finished_scan(tmp_path)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    row = element_path(at, "rerun_market_scan")[-1]
    said, button = row.children.values()
    assert getattr(said, "type", "") == "caption" and said.value.startswith("沿用上次参数"), said
    assert button.key == "rerun_market_scan"
    assert sits_on_the_right(at, "rerun_market_scan")
    assert not _in_a_ratio_column(at, "rerun_market_scan")


def test_the_manual_step_line_only_states_the_fact(tmp_path):
    at = _console(tmp_path)
    rows = [h for h in _htmls(at) if 'class="qd-manual-row"' in h]
    assert len(rows) == 1 and "加进信号池" in rows[0], rows
    assert "值不值得" not in rows[0] and "自己判断" not in rows[0], rows[0]
    link = next(e for e in at.get("page_link") if e.proto.label == "去增删信号池")
    assert link.proto.help == _guide().PIPELINE_MANUAL_HELP


def _in_a_ratio_column(at: AppTest, key: str) -> bool:
    """按比例分的窄栏在窄屏上会把长按钮挤成两行；中间隔着一层横向容器也算，所以看最近的两层。"""
    path = element_path(at, key)
    return any(getattr(n, "type", "") == "column" for n in path[-2:])


@pytest.mark.parametrize("name", CONSOLE_JOBS)
def test_the_start_button_says_what_it_will_run_on_hover(tmp_path, name):
    at = _console(tmp_path)
    guide = _guide()
    tip = at.button(f"start_{name}").proto.help
    assert tip == guide.CONSOLE_START_HELP[name] and len(tip) > 20, tip
    facts = {"market_scan": ("scan_minutes", "scan_cold", "data_ready"),
             "daily_signal": ("data_ready",), "backtest": ("backtest_seconds",),
             "market_breadth": ("breadth_first_run",)}[name]
    for key in facts:
        assert guide.FACTS[key] in tip, f"{name} 主按钮的悬停说明里缺 {key}: {tip}"


def test_the_limit_box_says_what_blank_means_inside_the_box(tmp_path):
    at = _console(tmp_path)
    box = at.number_input(key="market_scan_limit")
    assert box.label == "只扫前 N 只", box.label
    assert box.proto.placeholder == "留空 = 全量"
    labels = [e.label for kind in ("number_input", "date_input", "selectbox", "checkbox")
              for e in at.get(kind)]
    assert labels and not [x for x in labels if "（" in x or "(" in x], labels


@pytest.mark.parametrize("name", CONSOLE_JOBS)
def test_a_failed_start_is_reported_across_the_card_not_inside_the_button_column(tmp_path, name,
                                                                                 monkeypatch):
    def refuse(*args, **kwargs):
        raise RuntimeError("另一个任务抢先了")
    monkeypatch.setattr(process, "start", refuse)
    at = _console(tmp_path)
    at = at.button(f"start_{name}").click().run()
    errors = [e for e in at.error if "启动失败" in e.value]
    assert len(errors) == 1, [e.value for e in at.error]
    path_to_error = path_to_element(at, errors[0])
    assert not [n for n in path_to_error if getattr(n, "type", "") == "column"], \
        "启动失败的提示落在了某一栏里"


def test_a_failed_rerun_is_reported_below_its_row_not_inside_it(tmp_path, monkeypatch):
    _finished_scan(tmp_path)

    def refuse(*args, **kwargs):
        raise RuntimeError("另一个任务抢先了")
    monkeypatch.setattr(process, "start", refuse)
    at = _console(tmp_path)
    at = at.button("rerun_market_scan").click().run()
    assert not at.exception, at.exception
    errors = [e for e in at.error if "启动失败" in e.value]
    assert len(errors) == 1, [e.value for e in at.error]
    row = element_path(at, "rerun_market_scan")[-1]
    assert not [n for n in path_to_element(at, errors[0]) if n is row], "报错落在了按钮那一行里"


@pytest.mark.parametrize("name", CONSOLE_JOBS)
def test_a_card_explains_itself_in_the_help_dot_not_on_its_face(tmp_path, name):
    at = _console(tmp_path)
    assert not at.exception, at.exception
    title, *rest = _card_html(at, name)
    assert 'class="qd-task-title"' in title and 'class="qd-help-tip"' in title, title
    tip = title.split('class="qd-help-tip">', 1)[1]
    assert "做什么" in tip and "多久" in tip and "什么时候跑" in tip, tip
    assert len(rest) == 1 and 'class="qd-task-status"' in rest[0], rest
    assert "qd-task-lead" not in "".join(rest), "卡片上又有一句常驻的说明了"


def test_the_latest_product_line_is_labelled_and_dated(tmp_path):
    _finished_scan(tmp_path)
    at = _console(tmp_path)
    scan_meta_line = _card_meta(at, "market_scan")
    assert _guide().CONSOLE_STATUS_KEY in scan_meta_line
    assert "最近一次 2026-08-24" in scan_meta_line, scan_meta_line


def test_a_successful_run_folds_into_one_summary_line(tmp_path):
    _finished_scan(tmp_path)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    guide = _guide()
    assert at.get("progress") == [], "成功了还画进度条：一条 100% 的琥珀色横杠什么都没说"
    said = _last_runs(at)
    assert len(said) == 1 and "已用" in said[0], said
    assert said[0].startswith(f"上次运行：{_started(tmp_path, 'market_scan')}，完成"), said
    logs = _expanders(at, guide.CONSOLE_LOG)
    assert len(logs) == 1 and logs[0].proto.expanded is False, [e.label for e in at.expander]
    assert _expanders(at, guide.CONSOLE_FULL_LOG) == [], "没有摊着的日志尾部，就没有「完整日志」"
    assert _log_tails(at) == [], "成功了卡片上还摊着日志尾部"
    assert [c.value.strip() for c in at.code] == [SCAN_LOG.strip()], \
        "日志只该出现一次（全文，在折叠区里）"


def test_a_result_from_today_is_open_and_still_a_real_table(tmp_path):
    _finished_scan(tmp_path)
    at = _console(tmp_path)
    result = _expanders(at, _guide().CONSOLE_RESULT)
    assert len(result) == 1 and result[0].proto.expanded is True
    assert len(at.dataframe) == 1


def test_the_scan_result_explains_itself_in_the_dot_after_its_title(tmp_path):
    _finished_scan(tmp_path)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    hint = _guide().TABLE_HINTS["scan"]
    heads = [h for h in _htmls(at) if 'class="qd-section">本次扫描结果' in h]
    assert len(heads) == 1, heads
    assert app_module("theme").help_dot(hint) in heads[0]
    assert heads[0].index("qd-help-dot") < heads[0].index("qd-section-pill")
    assert hint not in [c.value for c in at.main.caption]


def test_an_older_result_starts_collapsed_but_is_not_thrown_away(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-24.csv").write_text(
        "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
        "2026-08-24,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n", encoding="utf-8")
    _fake_run(tmp_path, "market_scan", "success", exit_code=0, log=SCAN_LOG,
              finished_days_ago=3)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    result = _expanders(at, _guide().CONSOLE_RESULT)
    assert len(result) == 1 and result[0].proto.expanded is False
    assert len(at.dataframe) == 1, "收起不等于不渲染"


def test_a_failed_run_keeps_its_log_tail_in_plain_sight(tmp_path):
    _fake_run(tmp_path, "backtest", "failed", exit_code=3,
              log="login success!\nTraceback (most recent call last):\nValueError: boom\n")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    guide = _guide()
    tails = _log_tails(at)
    assert len(tails) == 1 and "ValueError: boom" in tails[0], \
        f"失败了日志尾部却没摊在卡片上（只在折叠区里不算）: {tails}"
    assert len(_expanders(at, guide.CONSOLE_FULL_LOG)) == 1
    assert _expanders(at, guide.CONSOLE_LOG) == [] and _expanders(at, guide.CONSOLE_RESULT) == []


def test_the_last_run_line_carries_the_full_date_once_it_is_not_today(tmp_path):
    _fake_run(tmp_path, "daily_signal", "success", exit_code=0, log="login success!\n",
              minutes_ago=5 * 24 * 60, finished_days_ago=5)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    day = f"{datetime.now() - timedelta(days=5):%Y-%m-%d}"
    said = _last_runs(at)
    assert len(said) == 1 and said[0].startswith(f"上次运行：{day} "), said
    assert "没有保存" not in said[0], said


def test_a_scan_stopped_on_an_earlier_day_is_one_dated_line(tmp_path):
    log = "\n".join(SCAN_LOG.splitlines()[:20])
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15, log=log,
              minutes_ago=36 * 24 * 60 + 2, finished_days_ago=36)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    said = _last_runs(at)
    assert len(said) == 1 and "已停止，1800/3010" in said[0] and "已用" in said[0], said
    assert said[0].startswith(f"上次运行：{_started(tmp_path, 'market_scan')}，"), said
    assert "今天" not in said[0], said
    assert said[0].endswith("没有保存结果") and "信号" not in said[0], \
        f"扫出来的条数没有存下来，不能写得像存下来了: {said}"
    assert at.get("progress") == [], "一个多月前停在哪儿，不值得再占一条进度条"
    assert _log_tails(at) == []
    assert not [c.value for c in at.main.caption if "没有保存任何结果" in c.value]
    logs = _expanders(at, _guide().CONSOLE_LOG)
    assert len(logs) == 1 and logs[0].proto.expanded is False
    assert [c.value.strip() for c in at.code] == [log.strip()], "收起来不等于丢掉"


def test_a_run_that_failed_on_an_earlier_day_keeps_its_reason_but_folds_the_log(tmp_path):
    _fake_run(tmp_path, "backtest", "failed", exit_code=3,
              log="login success!\nTraceback (most recent call last):\nValueError: boom\n",
              minutes_ago=2 * 24 * 60 + 2, finished_days_ago=2)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    said = _last_runs(at)
    assert len(said) == 1 and said[0].endswith("没有保存结果"), said
    notices = [h for h in _card_html(at, "backtest") if "qd-notice" in h]
    assert len(notices) == 1 and "ValueError: boom" in notices[0], notices
    assert _log_tails(at) == []
    assert "「完整日志」" in notices[0], "前提：原因里让人去看「完整日志」"
    logs = _expanders(at, "完整日志")
    assert len(logs) == 1 and logs[0].proto.expanded is False
    assert _expanders(at, _guide().CONSOLE_LOG) == []


def test_a_run_stopped_today_says_when_it_started_and_keeps_its_progress(tmp_path):
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15,
              log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _console(tmp_path)
    assert not at.exception, at.exception
    said = _last_runs(at)
    assert len(said) == 1, said
    assert said[0].startswith(f"上次运行：{_started(tmp_path, 'market_scan')}，已用"), said
    assert len(at.get("progress")) == 1 and len(_log_tails(at)) == 1


@pytest.mark.parametrize("finished_days_ago", [0, 36])
def test_a_stopped_run_without_a_log_draws_no_empty_log_box(tmp_path, finished_days_ago):
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15, log="",
              minutes_ago=finished_days_ago * 24 * 60 + 3, finished_days_ago=finished_days_ago)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    guide = _guide()
    assert len(_last_runs(at)) == 1, _last_runs(at)
    assert _log_tails(at) == [] and at.code.len == 0
    assert _expanders(at, guide.CONSOLE_LOG) == [] == _expanders(at, guide.CONSOLE_FULL_LOG)


def test_closing_the_browser_is_safe_is_said_on_the_stop_button(tmp_path):
    note = _guide().CONSOLE_BACKGROUND_NOTE
    _fake_run(tmp_path, "market_scan", "running", log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _console(tmp_path)
    assert not at.exception, at.exception
    captions = [c.value for c in at.main.caption]
    assert not [c for c in captions if "关掉浏览器" in c], captions
    assert any("已用" in c for c in captions), captions
    tip = at.button("stop_market_scan").proto.help
    assert tip.startswith(note), tip
    assert "丢掉这趟已扫出的信号" in tip and tip == _guide().stop_help("market_scan")


def _document_order(at: AppTest) -> list[str]:
    out = []
    for el in _descend(at.main):
        if key := getattr(el, "key", None):
            out.append(key)
        elif body := getattr(getattr(el, "proto", None), "body", None):
            out.append(body)
    return out


def _position(order: list[str], needle: str) -> int:
    hits = [i for i, item in enumerate(order) if needle in item]
    assert hits, f"页面上找不到 {needle!r}"
    return hits[0]


def test_the_page_reads_top_to_bottom_in_pipeline_order(tmp_path):
    at = _console(tmp_path)
    assert not at.exception, at.exception
    order = _document_order(at)
    marks = ["每日流水线", "start_market_scan", 'class="qd-manual-row"', "start_daily_signal",
             "研究工具", "start_backtest"]
    positions = [_position(order, m) for m in marks]
    assert positions == sorted(positions), dict(zip(marks, positions))


def test_two_down_arrows_bracket_the_manual_step_and_the_flow_strip_is_gone(tmp_path):
    at = _console(tmp_path)
    htmls = _htmls(at)
    assert not [h for h in htmls if 'class="qd-flow"' in h], "流程条还在页顶"
    assert len([h for h in htmls if h == '<div class="qd-rail"></div>']) == 2
    order = _document_order(at)
    rails = [i for i, item in enumerate(order) if item == '<div class="qd-rail"></div>']
    manual = _position(order, 'class="qd-manual-row"')
    assert rails[0] < manual < rails[1], (rails, manual)


def test_filled_in_params_are_named_on_the_card_face(tmp_path):
    at = _console(tmp_path)
    assert not at.exception, at.exception
    filled = _guide().CONSOLE_PARAMS_SET.split("{")[0]
    assert not [c.value for c in at.main.caption if filled in c.value], "没填参数却有这一行"

    at.number_input("market_scan_limit").set_value(30).run()
    at.date_input("market_scan_date").set_value(date(2026, 8, 24)).run()

    lines = [c.value for c in at.main.caption if filled in c.value]
    assert len(lines) == 1, f"只有扫描那张卡片填了参数: {lines}"
    assert "只扫前 N 只 = 30" in lines[0] and "基准交易日 = 2026-08-24" in lines[0], lines[0]
    hidden = {el.value for e in _expanders(at, _guide().CONSOLE_OPTIONS) for el in _descend(e)
              if getattr(el, "type", "") == "caption"}
    assert lines[0] not in hidden, "这一行写在了折叠区里面，收起来照样看不见"


def test_a_filled_in_strategy_is_named_by_its_display_name(tmp_path):
    at = _console(tmp_path)
    at.selectbox("backtest_strategy").set_value("ma_cross").run()
    filled = _guide().CONSOLE_PARAMS_SET.split("{")[0]
    lines = [c.value for c in at.main.caption if filled in c.value]
    assert len(lines) == 1 and "双均线交叉" in lines[0] and "ma_cross" not in lines[0], lines


def _boom(*a, **k):
    raise RuntimeError("「全市场扫描」正在运行，同时只允许一个任务")


def test_a_failed_start_is_reported_under_the_buttons_not_below_the_results(tmp_path, monkeypatch):
    _finished_scan(tmp_path)
    monkeypatch.setattr(process, "start", _boom)
    at = _console(tmp_path)
    at.button("start_market_scan").click().run()
    assert any("启动失败" in e.value for e in at.error), [e.value for e in at.error]
    kinds = _kinds(at)
    assert kinds.index("error") < kinds.index("dataframe"), "失败提示排在结果表后面"
    assert kinds.index("error") < kinds.index("expander"), "失败提示排在折叠区后面"


def test_a_click_is_acted_on_before_the_rest_of_the_card_renders(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    _fake_run(tmp_path, "backtest", "success", exit_code=0, log=BACKTEST_LOG)
    at = _console(tmp_path)

    def unreadable(state):
        raise RuntimeError("日志读不出来")

    monkeypatch.setattr(process, "read_log", unreadable)
    at.button("start_backtest").click().run()
    assert [a[0] for a in started] == ["backtest"], "卡片下半截出错，把这次点击也吞掉了"


def test_a_result_file_of_the_wrong_shape_warns_instead_of_crashing(tmp_path):
    for name in ("ma_cross_20260826_112606", "donchian_20260826_112606"):
        run = tmp_path / "output" / name
        run.mkdir(parents=True)
        (run / "metrics.json").write_text("[1, 2, 3]", encoding="utf-8")
    _fake_run(tmp_path, "backtest", "success", exit_code=0, log=BACKTEST_LOG)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert at.warning, "结果读不懂时应有 st.warning"
    assert at.button("start_backtest"), "卡片被打没了"


def test_a_state_file_with_a_broken_argv_does_not_take_the_page_down(tmp_path):
    _fake_run(tmp_path, "market_scan", "success", exit_code=0, log=SCAN_LOG)
    path = tmp_path / "output" / "runs" / "market_scan.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["argv"] = None
    path.write_text(json.dumps(payload), encoding="utf-8")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert any("改坏" in c.value for c in at.main.caption), [c.value for c in at.main.caption]
    for name in CONSOLE_JOBS:
        assert at.button(f"start_{name}"), f"{name} 的卡片没渲染出来"


def test_rerun_is_disabled_on_every_card_while_any_job_runs(tmp_path):
    _fake_run(tmp_path, "backtest", "success", exit_code=0, log=BACKTEST_LOG)
    at = _console(tmp_path)
    assert at.button("rerun_backtest").disabled is False, "前提：空闲时回测可以重跑"
    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG.split("已保存")[0])
    at = _console(tmp_path)
    assert at.button("rerun_backtest").disabled is True, "别的任务在跑，回测的重跑却还能点"


@pytest.mark.parametrize("job", ["daily_signal", "backtest"])
def test_a_running_job_without_a_progress_bar_still_has_its_stop_button(tmp_path, job):
    _fake_run(tmp_path, job, "running", log="login success!\n")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert at.get("progress") == [], "前提：这两个任务没有进度条"
    assert at.button(f"stop_{job}").disabled is False


@pytest.mark.parametrize("status,code", [("failed", 1), ("stopped", -15), ("success", 0)])
def test_no_stop_button_once_the_run_is_over(tmp_path, status, code):
    _fake_run(tmp_path, "market_scan", status, exit_code=code,
              log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert "stop_market_scan" not in [b.key for b in at.button]


def test_a_stopped_scan_says_that_nothing_was_saved(tmp_path):
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15,
              log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _console(tmp_path)
    notes = [c.value for c in at.main.caption if "没有保存任何结果" in c.value]
    assert len(notes) == 1 and "第 1 只" in notes[0], notes


def test_a_failed_backtest_points_at_the_report_page_not_at_scanning(tmp_path):
    _fake_run(tmp_path, "backtest", "failed", exit_code=3,
              log="login success!\nTraceback (most recent call last):\nValueError: boom\n")
    at = _console(tmp_path)
    notes = [c.value for c in at.main.caption if "没有保存任何结果" in c.value]
    assert len(notes) == 1, notes
    assert "回测报告" in notes[0] and "第 1 只" not in notes[0] and "「信号」页" not in notes[0], notes[0]


def test_the_first_time_callout_survives_a_run_of_the_closing_data_job(tmp_path):
    _fake_run(tmp_path, "market_breadth", "success", exit_code=0, log="")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert len(_callouts(at)) == 1, "只补过收盘数据，还没试跑过扫描，首次引导不该不见"


def _backtest_meta(at: AppTest) -> str:
    return _card_meta(at, "backtest")


def test_the_backtest_card_reports_results_on_disk_even_if_the_panel_never_ran_it(tmp_path):
    run = tmp_path / "output" / "ma_cross_20260826_112606"
    run.mkdir(parents=True)
    for name in ("metrics.json", "report.html", "trades.csv"):
        (run / name).write_text("{}", encoding="utf-8")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    meta = _backtest_meta(at)
    assert "最近一次" in meta and "双均线交叉" in meta and "共 1 次" in meta, meta
    assert steps.UNKNOWN not in meta, f"磁盘上明明有回测结果: {meta}"


def test_the_backtest_card_keeps_its_latest_result_line_after_the_panel_ran_it(tmp_path):
    for name in ("ma_cross_20260826_112606", "donchian_20260826_112606"):
        run = tmp_path / "output" / name
        run.mkdir(parents=True)
        for f in ("metrics.json", "report.html", "trades.csv"):
            (run / f).write_text("{}", encoding="utf-8")
    _fake_run(tmp_path, "backtest", "success", exit_code=0, log=BACKTEST_LOG)
    at = _console(tmp_path)
    assert "共 2 次" in _backtest_meta(at), _backtest_meta(at)


def test_a_corrupt_scan_meta_is_not_reported_as_never_scanned(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-09-01.csv").write_text("date,symbol\n", encoding="utf-8")
    (scan / "2026-09-01.meta.json").write_text("{ broken json", encoding="utf-8")
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert _card_meta(at, "market_scan") == "", _card_meta(at, "market_scan")
    assert steps.UNKNOWN not in "".join(_card_html(at, "market_scan"))
    assert any("损坏" in w.value for w in at.main.warning)
    assert _card_meta(at, "daily_signal") and _card_meta(at, "backtest")
