import ast
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import streamlit as st
from streamlit.runtime.scriptrunner_utils.script_run_context import ScriptRunContext
from streamlit.testing.v1 import AppTest

from quant.runner import jobs, process, view
from tests.conftest import (app_module, copy_app, element_path, goto_page, path_to_element,
                            sits_on_the_right)

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "app" / "dashboard.py"
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
SOURCE = DASHBOARD.read_text(encoding="utf-8")
# 前 14 行正好停在第一个策略开始算
BACKTEST_LOG_HALFWAY = "\n".join((ROOT / "tests" / "fixtures" / "backtest_sample.log")
                                 .read_text(encoding="utf-8").splitlines()[:14])

PAGE, JOB = "回测报告", "backtest"
ALL_PAGES = [PAGE, "信号", "任务控制台"]


def _page(tmp_path: Path, page: str) -> AppTest:
    dashboard = copy_app(tmp_path)
    return goto_page(AppTest.from_file(str(dashboard), default_timeout=30).run(), page)


def _fake_run(root: Path, job: str, status: str, *, log: str = "", exit_code=None,
              argv: list[str] | None = None) -> None:
    runs = root / "output" / "runs"
    (runs / "logs").mkdir(parents=True, exist_ok=True)
    log_path = runs / "logs" / f"{job}_20260825_100000_000.log"
    log_path.write_text(log, encoding="utf-8")
    started = datetime.now() - timedelta(minutes=3)
    payload = {
        # running 时 pid 必须是活着的进程，否则 read_state 会把它改判成 failed，所以用测试进程自己的。
        "script": job, "run_id": f"{job}_20260825_100000_000", "pid": os.getpid(),
        "argv": argv or [sys.executable, "-u", jobs.JOBS[job].script],
        "log_path": str(log_path), "started_at": started.isoformat(timespec="seconds"),
        "status": status, "exit_code": exit_code,
        "finished_at": None if status == "running"
        else datetime.now().isoformat(timespec="seconds"),
    }
    (runs / f"{job}.json").write_text(json.dumps(payload, ensure_ascii=False),
                                      encoding="utf-8")


def _bar_keys(at: AppTest) -> list[str]:
    return [b.key for b in at.button if b.key.startswith("bar_")]


def _walk(node):
    for child in getattr(node, "children", {}).values():
        yield child
        yield from _walk(child)


def _main_links(at: AppTest) -> list[str]:
    return [el.proto.label for el in at.main.get("page_link") if "帮助中心" not in el.proto.label]


def _guide():
    return app_module("guide")


def _backtest_run(root: Path, name: str = "ma_cross_20260826_112606") -> None:
    run = root / "output" / name
    run.mkdir(parents=True, exist_ok=True)
    (run / "metrics.json").write_text('{"n_trades": 243}', encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "trades.csv").write_text("symbol,action\n", encoding="utf-8")


def _htmls(at: AppTest) -> list[str]:
    """theme.inject() 的 <style> 也走 st.html：不滤掉的话，CSS 里的类名会让「页面上有某个类」的断言永远成立。"""
    return [b for e in at.get("html")
            if not (b := e.proto.body).lstrip().startswith("<style>")]


def _sidebar_text(at: AppTest) -> str:
    return " ".join(e.value for e in [*at.sidebar.caption, *at.sidebar.warning,
                                      *at.sidebar.markdown, *at.sidebar.info])


@pytest.fixture
def exposed_address():
    from streamlit import config as st_config
    before = st.get_option("server.address")
    st_config.set_option("server.address", "0.0.0.0")
    try:
        yield
    finally:
        st_config.set_option("server.address", before)


def test_sidebar_no_longer_claims_the_panel_is_read_only(tmp_path):
    at = _page(tmp_path, "回测报告")
    text = " ".join(c.value for c in at.sidebar.caption)
    assert "只读" not in text, f"侧边栏仍自称只读: {text}"


def test_sidebar_has_no_security_warning_when_bound_to_loopback(tmp_path):
    assert st.get_option("server.address") == "127.0.0.1", \
        "测试得在项目根目录跑，才吃得到 .streamlit/config.toml"
    at = _page(tmp_path, "回测报告")
    assert at.sidebar.warning == [], [w.value for w in at.sidebar.warning]


def test_sidebar_warns_when_the_panel_listens_on_all_interfaces(tmp_path, exposed_address):
    at = _page(tmp_path, "回测报告")
    text = _sidebar_text(at)
    assert "--server.address 127.0.0.1" in text and "0.0.0.0" in text, \
        f"缺少暴露风险提示: {text}"
    assert "局域网" in text, text


def test_sidebar_warning_shows_on_every_page_when_exposed(tmp_path, exposed_address):
    for page in ALL_PAGES:
        at = _page(tmp_path, page)
        assert "局域网" in _sidebar_text(at), f"{page} 页的侧边栏没有安全提示"


@pytest.mark.parametrize("address, loopback", [
    ("127.0.0.1", True), ("localhost", True), ("::1", True), ("LOCALHOST", True),
    ("0.0.0.0", False), ("192.168.1.8", False), ("", False), (None, False),
])
def test_is_loopback_treats_the_factory_default_as_exposed(address, loopback):
    from tests.conftest import app_module
    assert app_module("ui").is_loopback(address) is loopback


def test_page_title_is_not_stale():
    tree = ast.parse(SOURCE)
    titles = [ast.unparse(kw.value) for node in ast.walk(tree)
              if isinstance(node, ast.Call)
              and getattr(node.func, "attr", "") == "set_page_config"
              for kw in node.keywords if kw.arg == "page_title"]
    assert titles == ["theme.PAGE_TITLE"], \
        f"page_title 应取自 theme（别再写死版本号）: {titles}"


def test_only_the_backtest_page_has_a_bar(tmp_path):
    assert _bar_keys(_page(tmp_path, PAGE)) == ["bar_start_backtest"]
    assert _bar_keys(_page(tmp_path, "信号")) == [], "信号由右上角的「更新」来跑"


def test_the_bar_is_there_even_with_no_results_yet(tmp_path):
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    start = at.button("bar_start_backtest")
    assert start.disabled is False
    hints = " ".join(i.value for i in at.info)
    assert f"「{start.label}」" in hints, f"空态没点名「{start.label}」: {hints}"


def test_control_bar_shows_the_current_status(tmp_path):
    _fake_run(tmp_path, JOB, "failed", exit_code=3, log="Traceback\n")
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    text = " ".join(_htmls(at))
    assert jobs.JOBS[JOB].label in text and "退出码 3" in text, text
    assert "qd-pill-failed" in text, text


def test_the_backtest_bar_counts_the_results_on_disk(tmp_path):
    _backtest_run(tmp_path)
    at = _page(tmp_path, "回测报告")
    strip = next(h for h in _htmls(at) if 'class="qd-strip"' in h)
    assert "共 1 次" in strip and "双均线交叉" in strip, strip


def test_the_bar_sits_in_one_bordered_container_without_a_divider(tmp_path):
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    cards = [n for n in _walk(at._tree)
             if getattr(n, "type", "") == "flex_container" and n.proto.flex_container.border]
    assert len(cards) == 1, f"任务条应恰好一个带框容器，实际 {len(cards)} 个"
    assert "bar_start_backtest" in {getattr(e, "key", None) for e in _walk(cards[0])}
    assert not at.main.get("divider"), "任务条下面不该再有分隔线"


def test_an_idle_bar_carries_no_standing_hint_and_no_standing_link(tmp_path):
    _fake_run(tmp_path, JOB, "success", exit_code=0, log="全部完成\n")
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    assert _main_links(at) == [], _main_links(at)
    assert not any("任务控制台" in c.value for c in at.main.caption), \
        [c.value for c in at.main.caption]
    tip = at.button("bar_start_backtest").proto.help
    assert tip == _guide().BAR_START_HELP[JOB] and "任务控制台" in tip, tip


def test_control_bar_points_to_the_console_while_something_runs(tmp_path):
    _fake_run(tmp_path, JOB, "running", log="login success!\n")
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    assert any("任务控制台" in label for label in _main_links(at)), _main_links(at)


def test_control_bar_offers_the_log_after_a_failed_run(tmp_path):
    _fake_run(tmp_path, "backtest", "failed", exit_code=1, log="Traceback\n")
    at = _page(tmp_path, "回测报告")
    assert not at.exception, at.exception
    assert any("上次的日志" in label for label in _main_links(at)), _main_links(at)


def _bar_notices(at: AppTest) -> list[str]:
    return [h for h in _htmls(at) if 'class="qd-notice"' in h and "上次没跑成" in h]


def test_control_bar_says_why_the_last_run_failed(tmp_path):
    _fake_run(tmp_path, JOB, "failed", exit_code=1,
              log="Traceback (most recent call last):\nModuleNotFoundError: No module named 'baostock'\n")
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    said = _bar_notices(at)
    assert len(said) == 1, said
    started = view.started_text(process.read_state(JOB, tmp_path / "output" / "runs"),
                                datetime.now().date())
    assert f"「{jobs.JOBS[JOB].label}」上次没跑成（{started}）：缺少运行组件 baostock" in said[0], said
    order = _htmls(at)
    assert order.index(said[0]) > next(i for i, h in enumerate(order) if 'class="qd-strip"' in h), \
        "原因要排在任务行下面，排在上面会把开始按钮顶下去"


@pytest.mark.parametrize("status, code", [("success", 0), ("stopped", -15)])
def test_control_bar_gives_no_reason_when_nothing_went_wrong(tmp_path, status, code):
    _fake_run(tmp_path, JOB, status, exit_code=code, log="login success!\n")
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    assert _bar_notices(at) == []


def test_control_bar_start_passes_only_whitelisted_default_argv(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _page(tmp_path, PAGE)
    at.button("bar_start_backtest").click().run()
    assert len(started) == 1, started
    job_name, argv, runs_dir = started[0]
    assert job_name == JOB
    assert argv == [sys.executable, "-u", jobs.JOBS[JOB].script]
    assert Path(runs_dir) == tmp_path / "output" / "runs"


def test_control_bar_start_requests_a_full_rerun(tmp_path, monkeypatch):
    reruns: list[int] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: None)
    at = _page(tmp_path, PAGE)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.button("bar_start_backtest").click().run()
    assert reruns, "点了开始却没请求整页重跑"


def test_control_bar_start_failure_is_shown_not_raised(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("「全市场扫描」正在运行，同时只允许一个任务（baostock 单会话）")

    monkeypatch.setattr(process, "start", boom)
    at = _page(tmp_path, "回测报告")
    at.button("bar_start_backtest").click().run()
    assert not at.exception, f"启动失败不该崩页: {at.exception}"
    errors = [e for e in at.error if "启动失败" in e.value]
    assert len(errors) == 1, [e.value for e in at.error]
    assert not [n for n in path_to_element(at, errors[0]) if getattr(n, "type", "") == "column"], \
        "启动失败的提示落在了按钮那一栏里"


def test_control_bar_start_disabled_by_the_global_mutex(tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log="[1800/3010] 信号 15 条\n")
    at = _page(tmp_path, "回测报告")
    assert not at.exception, at.exception
    assert at.button("bar_start_backtest").disabled is True, "跨页互斥失效"
    said = [c.value for c in at.main.caption if "正在运行" in c.value]
    assert len(said) == 1 and "全市场扫描" in said[0], said
    assert "bar_stop_backtest" not in _bar_keys(at), "没在跑的任务不该有停止按钮"


@pytest.mark.parametrize("finished", ["success", "failed", "stopped"])
def test_a_job_that_has_run_before_gets_no_stop_button_once_it_is_over(finished, tmp_path):
    _fake_run(tmp_path, JOB, finished, exit_code=0 if finished == "success" else 1,
              log="login success!\n")
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    assert _bar_keys(at) == ["bar_start_backtest"]
    assert not at.main.get("progress") and not at.status, "结束了的任务不该还摊着进度"


def test_a_running_job_shows_how_far_it_is_and_how_to_stop_it(tmp_path):
    _fake_run(tmp_path, JOB, "running", log=BACKTEST_LOG_HALFWAY)
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    assert not at.main.get("progress"), "数不出总共要多久，就不许画进度条"
    [status] = at.status
    assert status.state == "running" and "双均线交叉" in status.label, status.label
    captions = [c.value for c in at.main.caption]
    assert not any("关掉浏览器" in c or "正在运行" in c for c in captions), captions
    tip, guide = at.button("bar_stop_backtest").proto.help, _guide()
    assert tip == guide.stop_help(JOB) and tip.startswith(guide.CONSOLE_BACKGROUND_NOTE)


def test_the_start_button_cannot_slide_under_the_stop_button(tmp_path):
    _fake_run(tmp_path, JOB, "running", log=BACKTEST_LOG_HALFWAY)
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    assert _bar_keys(at) == ["bar_start_backtest", "bar_stop_backtest"], "「停止」要排在任务行下面"
    assert at.button("bar_start_backtest").disabled and not at.button("bar_stop_backtest").disabled
    stop_row = element_path(at, "bar_stop_backtest")[-1]
    assert [getattr(e, "type", "") for e in stop_row.children.values()] == ["status", "button"]
    assert not [n for n in element_path(at, "bar_start_backtest") if n is stop_row], \
        "「停止」不许与「开始」同一行"
    for key in ("bar_start_backtest", "bar_stop_backtest"):
        assert sits_on_the_right(at, key), f"{key} 不在右边"


def _auto_rerun_spy(monkeypatch) -> list[float]:
    """AppTest 不会按 run_every 定时重跑，只能在发给前端的消息里看有没有挂定时。"""
    seen: list[float] = []
    real = ScriptRunContext.enqueue

    def spy(self, msg):
        if msg.WhichOneof("type") == "auto_rerun":
            seen.append(msg.auto_rerun.interval)
        return real(self, msg)
    monkeypatch.setattr(ScriptRunContext, "enqueue", spy)
    return seen


HEAD_IDLE, HEAD_BUSY = 30.0, 2.0


def test_the_bar_refreshes_itself_only_while_a_job_runs(tmp_path, monkeypatch):
    seen = _auto_rerun_spy(monkeypatch)
    at = _page(tmp_path, PAGE)
    seen.clear()
    at = at.run()
    assert not at.exception, at.exception
    assert seen == [HEAD_IDLE], f"没有任务在跑，只有右上角那一处该挂定时: {seen}"

    _fake_run(tmp_path, "market_scan", "running", log="login success!\n")
    seen.clear()
    at = at.run()
    assert not at.exception, at.exception
    assert seen == [HEAD_BUSY, 2.0], f"有任务在跑，任务条应每 2 秒重画一次: {seen}"


def test_the_bar_requests_a_full_rerun_when_the_running_job_finishes(tmp_path, monkeypatch):
    reruns: list[int] = []
    _fake_run(tmp_path, JOB, "success", exit_code=0, log="全部完成\n")
    at = _page(tmp_path, PAGE)
    real_any_running = process.any_running
    real_read_state = process.read_state
    entered_bar = {"yes": False}

    def read_state_probe(*a, **kw):
        # 任务条一开始就调 read_state，页头只调 any_running：拿它分开「整页快照」和「任务条再问」两个阶段。
        entered_bar["yes"] = True
        return real_read_state(*a, **kw)

    def any_running_that_just_finished(runs_dir):
        return real_any_running(runs_dir) if entered_bar["yes"] else JOB

    monkeypatch.setattr(process, "read_state", read_state_probe)
    monkeypatch.setattr(process, "any_running", any_running_that_just_finished)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.run()
    # AppTest 不模拟 fragment 局部重跑，只能断言重跑请求发出去了。
    assert reruns, "任务已经结束，任务条却没请求整页重跑——下面的表还是旧的，轮询也会一直空转"


def test_an_idle_bar_does_not_ask_for_reruns(tmp_path, monkeypatch):
    reruns: list[int] = []
    _fake_run(tmp_path, JOB, "success", exit_code=0, log="全部完成\n")
    at = _page(tmp_path, PAGE)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.run()
    assert reruns == []
    _fake_run(tmp_path, JOB, "running", log=BACKTEST_LOG_HALFWAY)
    at.run()
    assert reruns == [], "任务还在跑（状态没变），不该请求整页重跑"


def test_control_bar_stop_goes_through_runner_stop(tmp_path, monkeypatch):
    stopped: list = []
    reruns: list[int] = []
    monkeypatch.setattr(process, "stop", lambda state, runs_dir: stopped.append(state))
    _fake_run(tmp_path, JOB, "running", log=BACKTEST_LOG_HALFWAY)
    at = _page(tmp_path, PAGE)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.button("bar_stop_backtest").click().run()
    assert len(stopped) == 1 and stopped[0].script == JOB
    assert reruns, "点了停止却没请求整页重跑"


def test_corrupt_state_file_offers_no_start_but_keeps_the_readonly_page(tmp_path):
    runs = tmp_path / "output" / "runs"
    runs.mkdir(parents=True)
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    _backtest_run(tmp_path)
    at = _page(tmp_path, "回测报告")
    assert not at.exception, at.exception
    assert _bar_keys(at) == [], f"互斥状态未知却给了按钮: {_bar_keys(at)}"
    assert any("损坏" in e.value for e in at.error), [e.value for e in at.error]
    blob = " ".join(_htmls(at))
    assert 'class="qd-metric-value">243<' in blob, "只读内容被任务条的故障连坐了"
    assert view.UNKNOWN_TEXT in blob, blob


@pytest.mark.parametrize("running", ["backtest", "daily_signal"])
def test_a_corrupt_state_file_next_to_a_running_job_does_not_spin_the_console(running, tmp_path, monkeypatch):
    _fake_run(tmp_path, running, "running", log="login success!\n")
    # 坏的必须是 market_scan：any_running 按文件名顺序读，读到在跑的就返回，碰不到排在后面的坏文件。
    (tmp_path / "output" / "runs" / "market_scan.json").write_text(
        '{"script": "market_scan", "pid":', encoding="utf-8")
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    reruns: list[int] = []
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at = goto_page(at, "任务控制台")
    assert not at.exception, at.exception
    assert reruns == [], f"控制台在原地打转：一轮渲染里请求了 {len(reruns)} 次整页重跑"
    assert any("损坏" in e.value for e in at.error), [e.value for e in at.error]


def test_the_bar_fails_safe_when_the_mutex_becomes_unreadable_mid_poll(tmp_path, monkeypatch):
    _fake_run(tmp_path, "backtest", "success", exit_code=0, log="已保存: x\n")
    _backtest_run(tmp_path)
    (tmp_path / "output" / "runs" / "market_scan.json").write_text(
        '{"script": "market_scan", "pid":', encoding="utf-8")
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    real_any_running, real_read_state = process.any_running, process.read_state
    entered_bar = {"yes": False}

    def read_state_probe(*a, **kw):
        entered_bar["yes"] = True
        return real_read_state(*a, **kw)

    def any_running_that_just_finished(runs_dir):
        return real_any_running(runs_dir) if entered_bar["yes"] else "backtest"

    reruns: list[int] = []
    monkeypatch.setattr(process, "read_state", read_state_probe)
    monkeypatch.setattr(process, "any_running", any_running_that_just_finished)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at = goto_page(at, PAGE)
    assert not at.exception, at.exception
    assert any("损坏" in e.value for e in at.error), [e.value for e in at.error]
    assert _bar_keys(at) == [], f"互斥状态不可知却给了按钮: {_bar_keys(at)}"
    assert reruns == [], "读不出谁在跑不等于跑完了，不该请求整页重跑"


@pytest.mark.parametrize("page", ALL_PAGES)
def test_every_page_renders_while_a_job_is_running(page, tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log="[1800/3010] 信号 15 条\n")
    at = _page(tmp_path, page)
    assert not at.exception, f"页面 {page} 抛异常: {at.exception}"


def test_bar_buttons_carry_the_console_labels_and_material_icons(tmp_path):
    _fake_run(tmp_path, JOB, "running", log=BACKTEST_LOG_HALFWAY)
    at = _page(tmp_path, PAGE)
    assert not at.exception, at.exception
    guide, start = _guide(), at.button("bar_start_backtest")
    assert (start.label, start.proto.icon) == (guide.CONSOLE_START[JOB], ":material/play_arrow:")
    assert start.proto.type == "secondary", start.proto.type
    stop = at.button("bar_stop_backtest")
    assert (stop.label, stop.proto.icon) == (guide.CONSOLE_STOP, ":material/stop:")


def _reference_section(title: str) -> str:
    lines = REFERENCE.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("#") and title in ln]
    assert starts, f"参考手册缺少「{title}」一节"
    i = starts[0]
    level = len(lines[i]) - len(lines[i].lstrip("#"))
    for j in range(i + 1, len(lines)):
        head = lines[j]
        if head.startswith("#") and (len(head) - len(head.lstrip("#"))) <= level:
            return "\n".join(lines[i + 1:j])
    return "\n".join(lines[i + 1:])


CONSOLE_SECTION = "面板任务控制台"


def test_reference_has_a_console_section_covering_all_three_jobs():
    section = _reference_section(CONSOLE_SECTION)
    for label in ("全市场扫描", "信号跟踪", "回测"):
        assert label in section, f"参考手册控制台一节没写「{label}」"


def test_reference_explains_stop_is_a_gentle_sigterm():
    section = _reference_section(CONSOLE_SECTION)
    assert "SIGTERM" in section, section
    assert "SIGKILL" in section, "10 秒未退才升级 SIGKILL 这一段也要写明"


def test_reference_explains_the_detached_process_semantics():
    section = _reference_section(CONSOLE_SECTION)
    assert "浏览器" in section and "Streamlit" in section, section


def test_reference_explains_the_global_mutex_and_progress():
    section = _reference_section(CONSOLE_SECTION)
    assert "baostock" in section and ("互斥" in section or "只允许一个" in section), section
    assert "进度" in section, "进度条/不确定态的含义要写"


def test_reference_says_the_cli_entries_are_kept_and_equivalent():
    section = _reference_section(CONSOLE_SECTION)
    assert "命令行" in section and "等价" in section, section


def test_reference_security_warning_is_a_paragraph_of_its_own():
    paras = [p.strip() for p in REFERENCE.split("\n\n")]
    hits = [p for p in paras if "--server.address" in p and "0.0.0.0" in p]
    assert hits, "参考手册没有那句 --server.address 0.0.0.0 的安全提示"
    standalone = [p for p in hits if len(p) < 400 and p.count("\n") <= 3]
    assert standalone, f"安全提示没有单独成段: {hits}"


def test_the_docs_no_longer_call_the_dashboard_read_only():
    for name, text in (("README", README), ("参考手册", REFERENCE)):
        assert "纯只读" not in text, f"{name} 仍称面板纯只读"
        assert "不触发任何计算" not in text, f"{name} 仍称面板不触发任何计算"
