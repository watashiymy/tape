import ast
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from quant.runner import jobs
from tests.conftest import APP_FILES, copy_app, goto_page

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "app" / "dashboard.py"
SOURCE = DASHBOARD.read_text(encoding="utf-8")
UI_SOURCE = (ROOT / "app" / "ui.py").read_text(encoding="utf-8")

GUIDE = "使用说明"
PAGES = ["市场概览", GUIDE, "读懂回测", "边界与安全",
         "任务控制台", "信号", "记账", "持仓与盈亏",
         "信号池", "回测报告", "个股K线"]

_SPEC = importlib.util.spec_from_file_location("qd_guide_ui", ROOT / "app" / "guide.py")
guide = importlib.util.module_from_spec(_SPEC)
sys.modules["qd_guide_ui"] = guide
_SPEC.loader.exec_module(guide)

_THEME_SPEC = importlib.util.spec_from_file_location("qd_theme_ui", ROOT / "app" / "theme.py")
theme = importlib.util.module_from_spec(_THEME_SPEC)
_THEME_SPEC.loader.exec_module(theme)

SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
TRADES_HEADER = "symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n"


def _page(tmp_path: Path, page: str = GUIDE) -> AppTest:
    return goto_page(
        AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), page)


def _htmls(at: AppTest) -> list[str]:
    """theme.inject() 的 <style> 也走 st.html：不滤掉的话，CSS 里的类名会让「页面上有某个类」的断言永远成立。"""
    return [b for e in at.get("html")
            if not (b := e.proto.body).lstrip().startswith("<style>")]


def _markdowns(at: AppTest) -> str:
    return "\n".join(m.value for m in at.main.markdown)


def _run_dir(root: Path, name: str = "ma_cross_20260826_112606", *,
             trades: str = "", skipped: str = "") -> Path:
    run = root / "output" / name
    run.mkdir(parents=True, exist_ok=True)
    (run / "metrics.json").write_text('{"n_trades": 243}', encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "trades.csv").write_text(TRADES_HEADER + trades, encoding="utf-8")
    if skipped:
        (run / "skipped.csv").write_text("date,symbol,reason\n" + skipped,
                                         encoding="utf-8")
    return run


def _fake_run(root: Path, job: str, status: str, *, log: str = "",
              exit_code=None) -> None:
    runs = root / "output" / "runs"
    (runs / "logs").mkdir(parents=True, exist_ok=True)
    log_path = runs / "logs" / f"{job}.log"
    log_path.write_text(log, encoding="utf-8")
    (runs / f"{job}.json").write_text(json.dumps({
        "script": job, "run_id": f"{job}_20260825_100000_000", "pid": os.getpid(),
        "argv": [sys.executable, "-u", jobs.JOBS[job].script],
        "log_path": str(log_path),
        "started_at": (datetime.now() - timedelta(minutes=3)).isoformat(
            timespec="seconds"),
        "status": status, "exit_code": exit_code,
        "finished_at": None if status == "running"
        else datetime.now().isoformat(timespec="seconds"),
    }, ensure_ascii=False), encoding="utf-8")


def test_the_guide_is_no_longer_the_landing_page(tmp_path):
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    heads = [h for h in _htmls(at) if 'class="qd-head"' in h]
    assert len(heads) == 1, heads
    assert f'class="qd-title">{GUIDE}<' not in heads[0], heads[0]
    at = goto_page(at, GUIDE)
    heads = [h for h in _htmls(at) if 'class="qd-head"' in h]
    assert f'class="qd-title">{GUIDE}<' in heads[0], heads[0]


def test_the_sidebar_carries_only_the_disclaimer(tmp_path):
    at = _page(tmp_path, "任务控制台")
    captions = [c.value for c in at.sidebar.caption]
    assert len(captions) == 1 and "投资建议" in captions[0], captions
    assert GUIDE not in captions[0]


def test_guide_page_renders_without_exception(tmp_path):
    at = _page(tmp_path)
    assert not at.exception, at.exception


def test_guide_page_has_a_page_head_like_every_other_page(tmp_path):
    at = _page(tmp_path)
    heads = [h for h in _htmls(at) if 'class="qd-head"' in h]
    assert len(heads) == 1, heads
    assert f'class="qd-title">{GUIDE}<' in heads[0], heads[0]


def test_every_section_of_the_guide_gets_a_serif_heading(tmp_path):
    seen = []
    for page in guide.GUIDE_PAGES:
        at = _page(tmp_path, page.title)
        titles = [h for h in _htmls(at) if 'class="qd-section"' in h]
        seen += titles
    assert len(seen) == len(guide.SECTIONS), \
        f"三页加起来应有 {len(guide.SECTIONS)} 个小标题，实际 {len(seen)}"
    for html, sec in zip(seen, guide.SECTIONS):
        assert sec.title in html, f"小标题错位: {html} vs {sec.title}"


def test_every_section_body_is_on_some_guide_page(tmp_path):
    blob = ""
    for page in guide.GUIDE_PAGES:
        at = _page(tmp_path, page.title)
        blob += _markdowns(at) + "\n" + " ".join(w.value for w in at.main.warning) + "\n"
    for sec in guide.SECTIONS:
        head = sec.body.strip().splitlines()[0]
        assert head in blob, f"「{sec.title}」的正文在三页里都没渲染出来: {head!r}"


@pytest.mark.parametrize("key", [p.key for p in guide.GUIDE_PAGES])
def test_each_manual_page_has_the_manual_nav_and_no_help_center(tmp_path, key):
    page = guide.guide_page(key)
    at = _page(tmp_path, page.title)
    assert not at.exception, at.exception
    links = [el.proto for el in at.get("page_link")]
    assert "帮助中心" not in [pb.label for pb in links], links
    nav = links
    assert [pb.label for pb in nav] == [p.title for p in guide.GUIDE_PAGES], nav
    assert [pb.page for pb in nav] == [p.url_path for p in guide.GUIDE_PAGES], nav
    assert [pb.disabled for pb in nav] == [p.key == key for p in guide.GUIDE_PAGES], nav
    assert [pb.help for pb in nav] == [p.lead for p in guide.GUIDE_PAGES], nav
    assert not [h for h in _htmls(at) if "更多说明" in h], "页尾目录已换成页头下的导航行"


def test_the_closed_loop_diagram_is_rendered(tmp_path):
    at = _page(tmp_path)
    flows = [h for h in _htmls(at) if 'class="qd-flow"' in h]
    assert len(flows) == 1, f"应有一张闭环图，实际 {len(flows)}"
    for step in guide.section("tasks").flow:
        assert step in flows[0], f"闭环图缺一步「{step}」: {flows[0]}"


def test_the_safety_block_is_a_warning_not_plain_text(tmp_path):
    at = _page(tmp_path, guide.guide_page("guide_limits").title)
    warnings = [w.value for w in at.main.warning]
    assert len(warnings) == 1, f"该页应恰好一个警告块，实际 {len(warnings)}"
    assert "局域网" in warnings[0], warnings[0]


@pytest.mark.parametrize("page", [p.title for p in guide.GUIDE_PAGES])
def test_only_the_safety_section_is_ever_a_warning(tmp_path, page):
    at = _page(tmp_path, page)
    expected = 1 if page == guide.guide_page("guide_limits").title else 0
    assert len(at.main.warning) == expected, \
        f"{page} 页的警告块数应为 {expected}，实际 {len(at.main.warning)}"


@pytest.mark.parametrize("page", [p.title for p in guide.GUIDE_PAGES])
def test_no_guide_page_has_start_buttons(tmp_path, page):
    at = _page(tmp_path, page)
    assert at.main.button == [], [b.label for b in at.main.button]


def test_opening_the_guide_page_starts_no_process(tmp_path, monkeypatch):
    from quant.runner import process
    calls = []
    monkeypatch.setattr(process, "start", lambda *a, **k: calls.append(a))
    _page(tmp_path)
    assert calls == []


def test_the_guide_page_needs_no_output_at_all(tmp_path):
    at = _page(tmp_path)
    assert not at.exception, at.exception
    assert at.main.error == [], [e.value for e in at.main.error]


@pytest.mark.parametrize("page", PAGES)
def test_all_six_pages_render_without_exception(tmp_path, page):
    at = _page(tmp_path, page)
    assert not at.exception, f"页面 {page} 抛异常: {at.exception}"


@pytest.mark.parametrize("page", PAGES)
def test_all_six_pages_render_while_a_job_is_running(tmp_path, page):
    _fake_run(tmp_path, "market_scan", "running", log="[1800/3010] 信号 58 条\n")
    at = _page(tmp_path, page)
    assert not at.exception, f"页面 {page} 在有任务运行时抛异常: {at.exception}"


@pytest.mark.parametrize("page", PAGES)
def test_all_six_pages_survive_a_corrupt_state_file(tmp_path, page):
    runs = tmp_path / "output" / "runs"
    runs.mkdir(parents=True)
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":',
                                        encoding="utf-8")
    at = _page(tmp_path, page)
    assert not at.exception, f"页面 {page} 被损坏状态文件崩了: {at.exception}"


def test_page_intro_covers_every_page(tmp_path):
    tree = ast.parse(UI_SOURCE)
    intro = next(n for n in ast.walk(tree)
                 if isinstance(n, ast.Assign)
                 and any(getattr(t, "id", "") == "PAGE_INTRO" for t in n.targets))
    keys = [k.value for k in intro.value.keys]
    assert keys == PAGES, f"PAGE_INTRO 的键必须与侧栏页表一致: {keys}"


CONSOLE_CARDS = tuple(n for n in jobs.JOBS if n != "market_breadth")


def _card_section(at: AppTest, name: str) -> str:
    """要连 class 一起匹配：帮助文字里也有 >{label}<，只查它的话标题丢了也照样通过。"""
    anchor = f'class="qd-task-title">{jobs.JOBS[name].label}<'
    hits = [h for h in _htmls(at) if anchor in h]
    assert len(hits) == 1, (name, hits)
    return hits[0]


def test_console_has_no_popover(tmp_path):
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    assert at.get("popover") == []


@pytest.mark.parametrize("corrupt", [False, True], ids=["normal", "corrupt-state"])
def test_each_card_title_carries_its_own_job_help(tmp_path, corrupt):
    if corrupt:
        runs = tmp_path / "output" / "runs"
        runs.mkdir(parents=True)
        (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    for name in CONSOLE_CARDS:
        want = theme.help_dot(guide.JOB_HELP[name], align="start", wide=True)
        assert want in _card_section(at, name), name


def test_control_bar_pages_have_no_help_dot_or_popover(tmp_path):
    for page in ("回测报告", "个股K线", "信号"):
        at = _page(tmp_path, page)
        assert at.get("popover") == [], f"{page} 的任务条不该有弹出框"
        strips = [h for h in _htmls(at) if 'class="qd-strip"' in h]
        assert strips, f"{page} 页没找到任务条那几行，这条测试在空跑"
        blocks = strips + [h for h in _htmls(at) if 'class="qd-section"' in h]
        assert not [b for b in blocks if "qd-help-dot" in b], f"{page} 的任务条不该有帮助圆点"


def test_every_param_widget_carries_its_tooltip(tmp_path):
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    seen: dict[str, str] = {}
    for kind in ("number_input", "date_input", "selectbox", "checkbox"):
        for el in at.get(kind):
            if el.proto.help:
                seen[el.proto.help] = kind
    for (job_name, param), text in guide.PARAM_HELP.items():
        assert text in seen, f"{job_name}.{param} 的控件没挂上 tooltip: {text!r}"


def test_no_param_widget_is_left_without_help(tmp_path):
    at = _page(tmp_path, "任务控制台")
    widgets = [el for kind in ("number_input", "date_input", "checkbox")
               for el in at.get(kind)]
    for el in widgets:
        assert el.proto.help.strip(), f"控件 {el.proto.label!r} 没有 help"


def _section_with_hint(at: AppTest, title: str) -> str:
    heads = [h for h in _htmls(at) if f'class="qd-section">{title}' in h]
    assert len(heads) == 1, f"「{title}」小标题应恰有一个: {heads}"
    return heads[0]


def _hint_texts(at: AppTest) -> list[str]:
    return [c.value for c in at.main.caption]


def test_trades_table_explains_itself_in_the_dot_after_its_title(tmp_path):
    _run_dir(tmp_path, trades="000333,buy,2016-04-05,10.0,100,5.0,0.0,,\n")
    at = _page(tmp_path, "回测报告")
    assert theme.help_dot(guide.TABLE_HINTS["trades"]) in _section_with_hint(at, "交易明细")
    assert guide.TABLE_HINTS["trades"] not in _hint_texts(at), "读表说明又常驻在表格上方了"


def test_skipped_table_has_its_own_hint(tmp_path):
    _run_dir(tmp_path, trades="000333,buy,2016-04-05,10.0,100,5.0,0.0,,\n",
             skipped="2016-04-05,000001,涨停无法买入\n")
    at = _page(tmp_path, "回测报告")
    head = _section_with_hint(at, "被跳过的订单")
    assert head.startswith('<div class="qd-section">被跳过的订单<span class="qd-help-dot'), head
    assert theme.help_dot(guide.TABLE_HINTS["skipped"]) in head
    assert guide.TABLE_HINTS["skipped"] not in _hint_texts(at)


def test_scan_table_has_the_volume_ratio_hint(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-25.csv").write_text(
        SCAN_HEADER + "2026-08-25,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n",
        encoding="utf-8")
    at = _page(tmp_path, "信号")
    head = _section_with_hint(at, "全市场扫描")
    assert theme.help_dot(guide.TABLE_HINTS["scan"]) in head
    assert head.index("qd-help-dot") < head.index("qd-section-pill"), "圆点紧跟标题，在范围徽标之前"
    assert guide.TABLE_HINTS["scan"] not in _hint_texts(at)


def test_signal_table_has_its_own_hint(tmp_path):
    sig = tmp_path / "output" / "signals"
    sig.mkdir(parents=True)
    (sig / "2026-08-25.csv").write_text(
        "date,symbol,strategy,action,close\n2026-08-25,000333,ma_cross,buy,10.0\n",
        encoding="utf-8")
    at = _page(tmp_path, "信号")
    assert theme.help_dot(guide.TABLE_HINTS["signal"]) in _section_with_hint(at, "最新信号")
    assert guide.TABLE_HINTS["signal"] not in _hint_texts(at)


def test_runs_overview_gets_a_short_help_line_above_it(tmp_path):
    _run_dir(tmp_path, trades="000333,buy,2016-04-05,10.0,100,5.0,0.0,,\n")
    at = _page(tmp_path, "回测报告")
    lines = [h for h in _htmls(at) if 'class="qd-help-line"' in h]
    assert lines == [theme.help_line(guide.TABLE_HELP_LABEL, guide.TABLE_HINTS["runs"])], lines
    assert "不是「当时关着」" in guide.TABLE_HINTS["runs"] and "标的数" in guide.TABLE_HINTS["runs"]
    assert guide.TABLE_HINTS["runs"] not in _hint_texts(at)


@pytest.mark.parametrize("page", ["信号", "回测报告", "个股K线", "信号池", "记账", "持仓与盈亏"])
def test_no_table_hint_is_spelled_out_on_the_page_any_more(tmp_path, page):
    # 没有回测的话，「回测报告」停在空态、一张表都不画，这条断言就是空跑。
    _run_dir(tmp_path)
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    shown = "\n".join(_hint_texts(at))
    for kind, hint in guide.TABLE_HINTS.items():
        assert hint not in shown, f"{page} 页上常驻着 {kind} 表的读表说明"


def test_backtest_empty_state_guides_instead_of_just_reporting(tmp_path):
    at = _page(tmp_path, "回测报告")
    infos = [i.value for i in at.main.info]
    assert guide.EMPTY_STATES["backtest"] in infos, infos


def test_kline_empty_state_reuses_the_same_wording(tmp_path):
    at = _page(tmp_path, "个股K线")
    infos = [i.value for i in at.main.info]
    assert guide.EMPTY_STATES["backtest"] in infos, infos


def test_signal_empty_state_points_at_the_button_that_knows_the_close_time(tmp_path):
    at = _page(tmp_path, "信号")
    infos = [i.value for i in at.main.info]
    assert guide.EMPTY_STATES["signal"] in infos, infos
    assert not any(guide.FACTS["data_ready"] in i for i in infos), infos
    assert guide.FACTS["data_ready"] in at.button("bar_start_daily_signal").proto.help


def test_scan_start_button_warns_how_long_a_full_run_takes(tmp_path):
    at = _page(tmp_path, "信号")
    infos = [i.value for i in at.main.info]
    assert guide.EMPTY_STATES["scan"] in infos, infos
    tip = at.button("bar_start_market_scan").proto.help
    assert guide.FACTS["scan_minutes"] in tip and guide.FACTS["scan_cold"] in tip, tip


def test_empty_states_are_not_hardcoded_in_the_dashboard(tmp_path):
    literals = [n.value
                for p in APP_FILES if p.name != "guide.py"
                for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
                if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    for phrase in ("暂无回测结果", "暂无信号记录", "暂无全市场扫描结果"):
        hits = [s for s in literals if phrase in s]
        assert hits == [], f"空态文案「{phrase}」应下沉到 app/guide.py: {hits}"


def test_half_written_run_dir_still_gets_the_friendly_hint(tmp_path):
    run = tmp_path / "output" / "ma_cross_20260824_151600"
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"n_trades": 1}', encoding="utf-8")
    for page in ("回测报告", "个股K线"):
        at = _page(tmp_path, page)
        assert not at.exception, f"{page}: {at.exception}"
        assert at.main.info, f"{page} 应显示空态提示"


def test_stopped_run_still_shows_no_eta(tmp_path):
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15,
              log="扫描池 3010 只\n[1800/3010] 信号 58 条，失败 0 只，耗时 900s\n")
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    everything = " ".join([b.proto.text for b in at.get("progress")]
                          + [c.value for c in at.main.caption])
    assert "预计剩余" not in everything, everything
    assert "扫描中" not in everything, everything
