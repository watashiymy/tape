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

from quant.runner import jobs, process, steps, view
from quant.signal import scan_meta
from tests.conftest import (app_module, copy_app, element_path, goto_page, path_to_element,
                            sits_on_the_right)

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "app" / "dashboard.py"
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
SOURCE = DASHBOARD.read_text(encoding="utf-8")
# 前 20 行正好截到 [1800/3010]
SCAN_LOG_HALFWAY = "\n".join((ROOT / "tests" / "fixtures" / "market_scan_sample.log")
                             .read_text(encoding="utf-8").splitlines()[:20])

PAGE_JOBS = {
    "回测报告": ("backtest",),
    "信号": ("daily_signal", "market_scan"),
}
READONLY_PAGES = list(PAGE_JOBS)
ALL_PAGES = [*READONLY_PAGES, "任务控制台"]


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


def _signals(root: Path, day: str = "2026-08-24") -> None:
    sig = root / "output" / "signals"
    sig.mkdir(parents=True, exist_ok=True)
    (sig / f"{day}.csv").write_text(
        "symbol,date,strategy,action,close\n000333," + day + ",ma_cross,BUY,10.0\n",
        encoding="utf-8")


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


@pytest.mark.parametrize("page", READONLY_PAGES)
def test_each_readonly_page_has_a_status_bar_for_its_own_jobs(page, tmp_path):
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    assert sorted(_bar_keys(at)) == sorted(f"bar_start_{job}" for job in PAGE_JOBS[page]), \
        _bar_keys(at)


@pytest.mark.parametrize("page", READONLY_PAGES)
def test_control_bar_renders_even_with_no_results_yet(page, tmp_path):
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    assert at.info, "无产物时原有的提示不该消失"
    for job in PAGE_JOBS[page]:
        assert at.button(f"bar_start_{job}").disabled is False, job


@pytest.mark.parametrize("page", READONLY_PAGES)
def test_the_empty_state_names_the_button_that_is_really_on_the_bar(page, tmp_path):
    at = _page(tmp_path, page)
    hints = " ".join(i.value for i in at.info)
    for job in PAGE_JOBS[page]:
        label = at.button(f"bar_start_{job}").label
        assert f"「{label}」" in hints, f"空态没点名「{label}」: {hints}"


@pytest.mark.parametrize("page", READONLY_PAGES)
def test_control_bar_shows_the_current_status(page, tmp_path):
    job = PAGE_JOBS[page][0]
    _fake_run(tmp_path, job, "failed", exit_code=3, log="Traceback\n")
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    text = " ".join(_htmls(at))
    assert jobs.JOBS[job].label in text and "退出码 3" in text, text
    assert "qd-pill-failed" in text, text


def test_the_bar_says_which_day_the_results_on_this_page_are_from(tmp_path):
    _signals(tmp_path, "2026-08-24")
    _fake_run(tmp_path, "daily_signal", "success", exit_code=0, log="已保存: x.csv\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    strips = [h for h in _htmls(at) if 'class="qd-strip"' in h]
    assert len(strips) == 2, strips
    signal = next(h for h in strips if "信号跟踪" in h)
    said = steps.signal_status(tmp_path / "output" / "signals", None).text
    assert "2026-08-24" in said and said in signal, f"任务条没说最新信号是哪天的: {signal}"
    assert "不是今天的" in signal, signal
    scan = next(h for h in strips if "全市场扫描" in h)
    assert steps.UNKNOWN in scan, f"没扫过就该说没扫过: {scan}"


def test_the_backtest_bar_counts_the_results_on_disk(tmp_path):
    _backtest_run(tmp_path)
    at = _page(tmp_path, "回测报告")
    strip = next(h for h in _htmls(at) if 'class="qd-strip"' in h)
    assert "共 1 次" in strip and "双均线交叉" in strip, strip


def test_the_bar_sits_in_one_bordered_container_without_a_divider(tmp_path):
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    cards = [n for n in _walk(at._tree)
             if getattr(n, "type", "") == "flex_container" and n.proto.flex_container.border]
    assert len(cards) == 1, f"任务条应恰好一个带框容器，实际 {len(cards)} 个"
    inside = {getattr(e, "key", None) for e in _walk(cards[0])}
    assert {"bar_start_daily_signal", "bar_start_market_scan"} <= inside, inside
    assert not at.main.get("divider"), "任务条下面不该再有分隔线"


def test_an_idle_bar_carries_no_standing_hint_and_no_standing_link(tmp_path):
    _fake_run(tmp_path, "daily_signal", "success", exit_code=0, log="已保存: x.csv\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    assert _main_links(at) == [], _main_links(at)
    assert not any("任务控制台" in c.value for c in at.main.caption), \
        [c.value for c in at.main.caption]
    for job in PAGE_JOBS["信号"]:
        tip = at.button(f"bar_start_{job}").proto.help
        assert tip == _guide().BAR_START_HELP[job] and "任务控制台" in tip, tip


def test_the_scan_button_warns_it_is_the_full_scan_before_you_click(tmp_path):
    guide = _guide()
    tip = guide.BAR_START_HELP["market_scan"]
    assert "全量" in tip and guide.FACTS["scan_minutes"] in tip and guide.FACTS["scan_cold"] in tip
    assert f"「{guide.CONSOLE_TRIAL_LABEL}」" in tip, tip


def test_control_bar_points_to_the_console_while_something_runs(tmp_path):
    _fake_run(tmp_path, "daily_signal", "running", log="login success!\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    assert any("任务控制台" in label for label in _main_links(at)), _main_links(at)


def test_control_bar_offers_the_log_after_a_failed_run(tmp_path):
    _fake_run(tmp_path, "backtest", "failed", exit_code=1, log="Traceback\n")
    at = _page(tmp_path, "回测报告")
    assert not at.exception, at.exception
    assert any("上次的日志" in label for label in _main_links(at)), _main_links(at)


def _bar_notices(at: AppTest) -> list[str]:
    return [h for h in _htmls(at) if 'class="qd-notice"' in h and "上次没跑成" in h]


@pytest.mark.parametrize("page", READONLY_PAGES)
def test_control_bar_says_why_the_last_run_failed(page, tmp_path):
    job = PAGE_JOBS[page][0]
    _fake_run(tmp_path, job, "failed", exit_code=1,
              log="Traceback (most recent call last):\nModuleNotFoundError: No module named 'baostock'\n")
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    said = _bar_notices(at)
    assert len(said) == 1, said
    started = view.started_text(process.read_state(job, tmp_path / "output" / "runs"),
                                datetime.now().date())
    assert f"「{jobs.JOBS[job].label}」上次没跑成（{started}）：缺少运行组件 baostock" in said[0], said
    order = _htmls(at)
    assert order.index(said[0]) > max(i for i, h in enumerate(order) if 'class="qd-strip"' in h), \
        "原因要排在所有任务行之后，排在中间会把下面的开始按钮顶下去"


@pytest.mark.parametrize("status, code", [("success", 0), ("stopped", -15)])
def test_control_bar_gives_no_reason_when_nothing_went_wrong(tmp_path, status, code):
    _fake_run(tmp_path, "daily_signal", status, exit_code=code, log="login success!\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    assert _bar_notices(at) == []


def test_control_bar_start_passes_only_whitelisted_default_argv(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _page(tmp_path, "信号")
    at.button("bar_start_daily_signal").click().run()
    assert len(started) == 1, started
    job_name, argv, runs_dir = started[0]
    assert job_name == "daily_signal"
    assert argv == [sys.executable, "-u", jobs.JOBS["daily_signal"].script]
    assert Path(runs_dir) == tmp_path / "output" / "runs"


def test_the_scan_button_on_the_bar_starts_the_full_scan_and_nothing_else(tmp_path, monkeypatch):
    started: list[tuple] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: started.append(a))
    at = _page(tmp_path, "信号")
    at.button("bar_start_market_scan").click().run()
    assert [(a[0], a[1]) for a in started] == [
        ("market_scan", [sys.executable, "-u", jobs.JOBS["market_scan"].script])], started


def test_control_bar_start_requests_a_full_rerun(tmp_path, monkeypatch):
    import streamlit as st

    reruns: list[int] = []
    monkeypatch.setattr(process, "start", lambda *a, **k: None)
    at = _page(tmp_path, "信号")
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.button("bar_start_daily_signal").click().run()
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
    assert any("全市场扫描" in c.value and "正在运行" in c.value for c in at.main.caption), \
        [c.value for c in at.main.caption]
    assert "bar_stop_backtest" not in _bar_keys(at), "没在跑的任务不该有停止按钮"


def test_the_mutex_notice_is_said_once_for_two_rows(tmp_path):
    _fake_run(tmp_path, "backtest", "running", log="")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    said = [c.value for c in at.main.caption if "正在运行" in c.value]
    assert len(said) == 1 and "回测" in said[0], said
    assert all(at.button(f"bar_start_{job}").disabled for job in PAGE_JOBS["信号"])


def test_control_bar_stop_only_exists_for_the_running_job(tmp_path):
    _fake_run(tmp_path, "daily_signal", "running", log="login success!\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    assert "bar_stop_daily_signal" in _bar_keys(at)
    assert "bar_stop_market_scan" not in _bar_keys(at), "没在跑的任务不该能停"
    assert at.button("bar_stop_daily_signal").disabled is False
    assert at.button("bar_start_daily_signal").disabled is True


@pytest.mark.parametrize("finished", ["success", "failed", "stopped"])
def test_a_job_that_has_run_before_gets_no_stop_button_once_it_is_over(finished, tmp_path):
    _fake_run(tmp_path, "daily_signal", finished, exit_code=0 if finished == "success" else 1,
              log="login success!\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    assert not [k for k in _bar_keys(at) if k.startswith("bar_stop_")], _bar_keys(at)
    assert not at.main.get("progress") and not at.status, "结束了的任务不该还摊着进度"

    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG_HALFWAY)
    at = at.run()
    assert [k for k in _bar_keys(at) if k.startswith("bar_stop_")] == ["bar_stop_market_scan"]
    assert len(at.main.get("progress")) == 1, "只有正在跑的那一个有进度"


def test_a_running_job_shows_its_progress_on_the_bar(tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG_HALFWAY)
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    bars = at.main.get("progress")
    assert len(bars) == 1 and "1800/3010" in bars[0].proto.text, [b.proto.text for b in bars]
    guide = _guide()
    captions = [c.value for c in at.main.caption]
    assert any("已用" in c and "信号 58 条" in c for c in captions), captions
    assert not any("关掉浏览器" in c for c in captions), captions
    tip = at.button("bar_stop_market_scan").proto.help
    assert tip == guide.stop_help("market_scan") and tip.startswith(guide.CONSOLE_BACKGROUND_NOTE)
    assert "丢掉这趟已扫出的信号" in tip, "停掉一趟扫描会丢什么，得在停止按钮自己身上说"
    assert not any("正在运行" in c.value for c in at.main.caption), \
        [c.value for c in at.main.caption]


@pytest.mark.parametrize("running", ["daily_signal", "market_scan"])
def test_no_start_button_can_slide_under_the_stop_button(tmp_path, running):
    _fake_run(tmp_path, running, "running", log=SCAN_LOG_HALFWAY)
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    keys = _bar_keys(at)
    assert keys == ["bar_start_daily_signal", "bar_start_market_scan", f"bar_stop_{running}"], \
        f"「停止」那一行必须排在所有任务行之后: {keys}"
    stop_row = element_path(at, f"bar_stop_{running}")[-1]
    kinds = [getattr(e, "type", "") for e in stop_row.children.values()]
    assert kinds in (["progress", "button"], ["status", "button"]), kinds
    for job in PAGE_JOBS["信号"]:
        assert not [n for n in element_path(at, f"bar_start_{job}") if n is stop_row], \
            "「停止」不许与「开始」同一行"
    for key in (f"bar_stop_{running}", *(f"bar_start_{job}" for job in PAGE_JOBS["信号"])):
        assert sits_on_the_right(at, key), f"{key} 不在右边"



def test_an_indeterminate_job_spins_instead_of_drawing_a_fake_bar(tmp_path):
    _fake_run(tmp_path, "daily_signal", "running", log="login success!\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    assert not at.main.get("progress"), "数不出进度就不许画进度条"
    assert [s.state for s in at.status] == ["running"], [s.state for s in at.status]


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


@pytest.mark.parametrize("page", READONLY_PAGES)
def test_the_bar_refreshes_itself_only_while_a_job_runs(page, tmp_path, monkeypatch):
    seen = _auto_rerun_spy(monkeypatch)
    at = _page(tmp_path, page)
    seen.clear()
    at = at.run()
    assert not at.exception, at.exception
    assert seen == [], f"没有任务在跑，{page} 页却挂了定时重画: {seen}"

    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG_HALFWAY)
    seen.clear()
    at = at.run()
    assert not at.exception, at.exception
    assert seen == [2.0], f"有任务在跑，{page} 页的任务条应每 2 秒重画一次: {seen}"


def test_the_bar_requests_a_full_rerun_when_the_running_job_finishes(tmp_path, monkeypatch):
    import streamlit as st

    reruns: list[int] = []
    _fake_run(tmp_path, "daily_signal", "success", exit_code=0, log="已保存: x.csv\n")
    at = _page(tmp_path, "信号")
    real_any_running = process.any_running
    real_read_state = process.read_state
    entered_bar = {"yes": False}

    def read_state_probe(*a, **kw):
        # 任务条一开始就调 read_state，页头只调 any_running：拿它分开「整页快照」和「任务条再问」两个阶段。
        entered_bar["yes"] = True
        return real_read_state(*a, **kw)

    def any_running_that_just_finished(runs_dir):
        return real_any_running(runs_dir) if entered_bar["yes"] else "daily_signal"

    monkeypatch.setattr(process, "read_state", read_state_probe)
    monkeypatch.setattr(process, "any_running", any_running_that_just_finished)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.run()
    # AppTest 不模拟 fragment 局部重跑，只能断言重跑请求发出去了。
    assert reruns, "任务已经结束，任务条却没请求整页重跑——下面的表还是旧的，轮询也会一直空转"


def test_an_idle_bar_does_not_ask_for_reruns(tmp_path, monkeypatch):
    import streamlit as st

    reruns: list[int] = []
    _fake_run(tmp_path, "daily_signal", "success", exit_code=0, log="已保存: x.csv\n")
    at = _page(tmp_path, "信号")
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.run()
    assert reruns == []
    _fake_run(tmp_path, "market_scan", "running", log=SCAN_LOG_HALFWAY)
    at.run()
    assert reruns == [], "任务还在跑（状态没变），不该请求整页重跑"


def test_control_bar_stop_goes_through_runner_stop(tmp_path, monkeypatch):
    import streamlit as st

    stopped: list = []
    reruns: list[int] = []
    monkeypatch.setattr(process, "stop", lambda state, runs_dir: stopped.append(state))
    _fake_run(tmp_path, "market_scan", "running", log="[1800/3010] 信号 15 条\n")
    at = _page(tmp_path, "信号")
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at.button("bar_stop_market_scan").click().run()
    assert len(stopped) == 1 and stopped[0].script == "market_scan"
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


@pytest.mark.parametrize("page", ["信号", "任务控制台"])
@pytest.mark.parametrize("running", ["backtest", "daily_signal"])
def test_a_corrupt_state_file_next_to_a_running_job_does_not_spin_the_page(
        page, running, tmp_path, monkeypatch):
    _fake_run(tmp_path, running, "running", log="login success!\n")
    # 坏的必须是 market_scan：any_running 按文件名顺序读，读到在跑的就返回，碰不到排在后面的坏文件。
    (tmp_path / "output" / "runs" / "market_scan.json").write_text(
        '{"script": "market_scan", "pid":', encoding="utf-8")
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    reruns: list[int] = []
    monkeypatch.setattr(st, "rerun", lambda *a, **k: reruns.append(1))
    at = goto_page(at, page)
    assert not at.exception, at.exception
    assert reruns == [], f"{page} 页在原地打转：一轮渲染里请求了 {len(reruns)} 次整页重跑"
    assert any("损坏" in e.value for e in at.error), [e.value for e in at.error]
    if page == "信号":
        assert _bar_keys(at) == [], f"互斥状态不可知却给了按钮: {_bar_keys(at)}"
        assert at.info, "任务条读不出状态，下面的只读内容照常渲染"


@pytest.mark.parametrize("page", ["回测报告"])
def test_the_bar_fails_safe_when_the_mutex_becomes_unreadable_mid_poll(page, tmp_path, monkeypatch):
    import streamlit as st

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
    at = goto_page(at, page)
    assert not at.exception, at.exception
    assert any("损坏" in e.value for e in at.error), [e.value for e in at.error]
    assert _bar_keys(at) == [], f"互斥状态不可知却给了按钮: {_bar_keys(at)}"
    assert reruns == [], "读不出谁在跑不等于跑完了，不该请求整页重跑"


def test_a_corrupt_scan_record_does_not_take_the_bar_down(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    csv = scan / "2026-08-24.csv"
    csv.write_text("date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
                   "2026-08-24,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n", encoding="utf-8")
    scan_meta.meta_path(csv).write_text("{不是 json", encoding="utf-8")
    at = _page(tmp_path, "信号")
    assert not at.exception, f"坏的范围记录不该崩页: {at.exception}"
    assert any("损坏" in w.value for w in at.warning), [w.value for w in at.warning]
    strip = next(h for h in _htmls(at) if 'class="qd-strip"' in h and "全市场扫描" in h)
    assert "qd-strip-status" not in strip and steps.UNKNOWN not in strip, strip
    assert at.button("bar_start_market_scan").disabled is False


@pytest.mark.parametrize("page", ALL_PAGES)
def test_every_page_renders_while_a_job_is_running(page, tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log="[1800/3010] 信号 15 条\n")
    at = _page(tmp_path, page)
    assert not at.exception, f"页面 {page} 抛异常: {at.exception}"


def test_readonly_signal_content_survives_the_control_bar(tmp_path):
    sig = tmp_path / "output" / "signals"
    sig.mkdir(parents=True)
    (sig / "2026-08-24.csv").write_text(
        "symbol,date,strategy,signal,close\n000333,2026-08-24,ma_cross,buy,10.0\n",
        encoding="utf-8")
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-24.csv").write_text(
        "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
        "2026-08-24,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n", encoding="utf-8")
    _fake_run(tmp_path, "daily_signal", "success", exit_code=0, log="已保存: x.csv\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    assert [df.value["symbol"].tolist() for df in at.dataframe] == [["000333"], ["000020"]]


def test_bar_buttons_carry_the_console_labels_and_material_icons(tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log="[1800/3010] 信号 15 条\n")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    guide = _guide()
    for job in PAGE_JOBS["信号"]:
        b = at.button(f"bar_start_{job}")
        assert (b.label, b.proto.icon) == (guide.CONSOLE_START[job], ":material/play_arrow:"), \
            (b.label, b.proto.icon)
        assert b.proto.type == "secondary", b.proto.type
    stop = at.button("bar_stop_market_scan")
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
