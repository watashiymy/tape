"""每页右上角的状态和“更新”。后台依次跑的那一串由 test_update_chain 核对，这里看到的任务都是假的。"""
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from streamlit.runtime.scriptrunner_utils.script_run_context import ScriptRunContext
from streamlit.testing.v1 import AppTest

from quant import market
from quant.journal import store
from quant.market.breadth import COLUMNS
from quant.market.store import MarketStore
from quant.runner import autorun, process
from tests.conftest import (APP_DIR, PAGE_URL_PATHS, app_module, copy_app, element_path, goto_page,
                            path_to_element, sits_on_the_right)
from tests.test_autorun import _hold
from tests.test_dashboard_console import _fake_run

HOME, ENTRY, CONSOLE = "市场概览", "记账", "任务控制台"
WED, THU, FRI = date(2026, 9, 16), date(2026, 9, 17), date(2026, 9, 18)
EVENING = datetime(2026, 9, 18, 19, 0)
# 前 20 行正好截到 [1800/3010]
HALFWAY = "\n".join((Path(__file__).parent / "fixtures" / "market_scan_sample.log")
                    .read_text(encoding="utf-8").splitlines()[:20])
SCAN_DOWN = autorun.Failure("market_scan", "连不上数据源。")


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(market, "now", lambda: EVENING)
    days = [date(2026, 8, 3) + timedelta(days=i) for i in range(90)]
    _market(tmp_path).save_calendar(days, [d for d in days if d.weekday() < 5])
    return tmp_path


@pytest.fixture
def update_ui(monkeypatch):
    monkeypatch.syspath_prepend(str(APP_DIR))
    import update_ui
    return update_ui


def _market(root: Path) -> MarketStore:
    return MarketStore(root / "data" / "market")


def _runs(root: Path) -> Path:
    return root / "output" / "runs"


def _results(root: Path, *, signals: date | None = None, scan: date | None = None,
             closes: date | None = None, without: tuple[date, ...] = ()) -> None:
    for folder, day in (("signals", signals), ("scan", scan)):
        if day is not None:
            path = root / "output" / folder / f"{day}.csv"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("date,symbol,name,strategy,action,close,pct_chg,amount,amount_ratio_20d\n")
    if closes is not None:
        data = _market(root)
        have = [d for d in sorted(data.load_calendar().trading) if d <= closes and d not in without]
        data.daily_dir.mkdir(parents=True, exist_ok=True)
        for d in have:
            data.snapshot_path(d).touch()
        data.save_breadth(pd.DataFrame([dict.fromkeys(COLUMNS, 0) | {"date": d} for d in have]))


def _all(root: Path, day: date) -> None:
    _results(root, signals=day, scan=day, closes=day)


def _record(root: Path, status: str, *failures: autorun.Failure, name: str = autorun.MANUAL) -> None:
    autorun.save_record(root, EVENING, autorun.Run(
        str(FRI), f"{FRI}T18:40:00", status, pid=1, failures=failures), name)


def _open(root: Path, page: str = HOME) -> AppTest:
    at = goto_page(AppTest.from_file(str(copy_app(root)), default_timeout=30), page)
    assert not at.exception, at.exception
    return at


def _htmls(at: AppTest) -> list[str]:
    return [b for e in at.get("html") if not (b := e.proto.body).lstrip().startswith("<style>")]


def _status(at: AppTest) -> str:
    found = [h for h in _htmls(at) if 'class="qd-head-status"' in h]
    assert len(found) == 1, found
    return found[0]


def _notices(at: AppTest) -> str:
    return "\n".join(h for h in _htmls(at) if 'class="qd-notice"' in h)


def _keys(at: AppTest) -> set[str]:
    return {b.key for b in at.button}


def _title_row(at: AppTest, key: str) -> list[str]:
    row = element_path(at, key)[-1]
    return [getattr(c, "key", None) or (re.search(r'class="(qd-[\w-]+)"', c.proto.body)[1]
                                        if c.type == "html" else c.type)
            for c in row.children.values()]


@pytest.mark.parametrize("have, said, time", [
    (dict(signals=THU, scan=THU, closes=THU), "数据截至 09-17", "约 20 分钟"),
    (dict(signals=WED, scan=THU, closes=FRI), "数据截至 09-16", "约 20 分钟"),
    (dict(signals=FRI, scan=WED, closes=FRI), "扫描截至 09-16", "约 20 分钟"),
    (dict(signals=FRI, scan=FRI, closes=WED), "收盘数据截至 09-16", "不到 1 分钟"),
    (dict(signals=FRI, closes=FRI), "还缺扫描", "约 0.5–2 小时"),
    (dict(signals=THU), "还缺扫描、收盘数据", None),
    ({}, "还没有数据", None),
])
def test_what_is_behind_is_said_in_one_phrase_and_how_long_it_takes_when_the_button_is_pointed_at(
        root, update_ui, have, said, time):
    _results(root, **have)
    look = update_ui.read(root)
    assert f"qd-pill-stale\">{said}<" in look.pill, look.pill
    assert look.start.startswith(time + "。" if time else "约 "), look.start
    assert look.start.endswith("。可以换页、关掉浏览器，后台照跑；电脑要开着。"), look.start
    assert not look.busy and not look.stop and look.trouble == ()
    assert look.tip.startswith("- ") and look.tip.count("\n") == 2, "“？”里只有三件各到哪天"
    assert "补到" not in look.tip, "三行里已经写着各到哪天，不用再说一遍要补到哪天"


def test_the_first_time_says_it_takes_hours_before_the_click(tmp_path, update_ui, monkeypatch):
    monkeypatch.setattr(market, "now", lambda: EVENING)
    look = update_ui.read(tmp_path)
    assert look.start.startswith("约 2.5–4 小时。") and look.tip.count("还没有结果") == 3, look


def test_up_to_date_offers_nothing_to_click_and_keeps_the_three_days_in_the_dot(root, update_ui):
    _all(root, FRI)
    look = update_ui.read(root)
    assert "qd-pill-success\">已是最新 · 09-18<" in look.pill, look.pill
    assert look.start == "" and not look.stop
    for line in ("**信号跟踪**：到 09-18", "**全市场扫描**：到 09-18", "**收盘数据**：到 09-18"):
        assert line in look.tip, look.tip


def test_a_day_missing_in_the_middle_is_not_up_to_date(root, update_ui):
    _results(root, signals=FRI, scan=FRI, closes=FRI, without=(WED,))
    look = update_ui.read(root)
    assert "收盘数据还差 1 天" in look.pill and look.start, look
    assert "**收盘数据**：到 09-18，还差 1 个交易日" in look.tip


def test_a_stock_added_later_brings_the_button_back(root, update_ui):
    _all(root, FRI)
    _hold(root, "000333", "某某股份", 75.0, 74.0, until=THU)
    os.utime(root / store.TRADES_PATH, (time.time() + 5,) * 2)
    look = update_ui.read(root)
    assert "qd-pill-stale\">新加的 1 只还没更新<" in look.pill and look.start.startswith("不到 1 分钟。"), look
    assert "**信号跟踪**：到 09-18，之后加进信号池、记进账本的 1 只还没更新" in look.tip, look.tip
    (root / "output" / "scan" / f"{FRI}.csv").unlink()
    _results(root, scan=THU)
    assert "数据截至 09-17<" in update_ui.read(root).pill, "扫描也没到，说落后得最多的那个日期"


def test_an_unreadable_breadth_table_does_not_take_the_page_head_down(root, update_ui):
    _all(root, FRI)
    _market(root).breadth_path.write_bytes(b"not a table")
    assert update_ui.read(root).start


def test_a_run_says_which_one_of_how_many_and_how_far(root, update_ui, chain_elsewhere):
    chain_elsewhere(_runs(root), "market_scan", 2, 3)
    _fake_run(root, "market_scan", "running", log=HALFWAY)
    look = update_ui.read(root)
    assert "第 2/3 件 · 全市场扫描 60%" in look.pill and "background-size: 60%" in look.pill, look.pill
    assert "丢掉这趟已扫出的信号" in look.stop and not look.start
    assert "**全市场扫描**：正在跑" in look.tip and "关掉浏览器，后台照跑" in look.tip


def test_a_run_of_a_single_job_does_not_count_to_one(root, update_ui, chain_elsewhere):
    chain_elsewhere(_runs(root), "market_scan", 1, 1)
    _fake_run(root, "market_scan", "running", log=HALFWAY)
    assert "qd-pill-progress\" style=\"background-size: 60% 2px\">全市场扫描 60%<" in update_ui.read(root).pill


def test_between_two_jobs_it_still_counts_as_running(root, update_ui, chain_elsewhere):
    chain_elsewhere(_runs(root), "market_breadth", 3, 3)
    look = update_ui.read(root)
    assert "第 3/3 件 · 收盘数据<" in look.pill and look.stop and not look.start, look


def test_a_run_waiting_for_another_job_names_it_and_can_be_stopped(root, update_ui, chain_elsewhere):
    chain_elsewhere(_runs(root), "daily_signal", 1, 3)
    _fake_run(root, "backtest", "running")
    look = update_ui.read(root)
    assert "等“回测”跑完" in look.pill and "“回测”不受影响" in look.stop and not look.start, look


def test_another_job_on_its_own_does_not_take_the_button_away(root, update_ui):
    _all(root, THU)
    _fake_run(root, "backtest", "running")
    look = update_ui.read(root)
    assert "回测 运行中" in look.pill and look.start == "会等“回测”跑完再开始。" and not look.stop, look
    assert "会等" not in look.tip and "后台照跑" in look.tip, "排队那句只写在“更新”上"
    _all(root, FRI)
    assert update_ui.read(root).start == "", "都到了，就没有什么要排队的"


def test_a_broken_state_file_is_called_unknown_with_nothing_to_click(root, update_ui):
    _runs(root).mkdir(parents=True)
    (_runs(root) / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    look = update_ui.read(root)
    assert "未知" in look.pill and not look.start and not look.stop
    assert "任务控制台" in look.tip


def test_a_failure_is_told_until_that_job_is_made_up_or_a_new_day_comes(root, update_ui, monkeypatch):
    _results(root, signals=FRI, scan=THU, closes=THU)
    _record(root, process.FAILED, SCAN_DOWN)
    assert update_ui.read(root).trouble == ("全市场扫描没跑成：连不上数据源。",)
    _results(root, scan=FRI)
    assert update_ui.read(root).trouble == ()
    (root / "output" / "scan" / f"{FRI}.csv").unlink()
    monkeypatch.setattr(market, "now", lambda: datetime(2026, 9, 21, 19, 0))
    assert update_ui.read(root).trouble == ()


@pytest.mark.parametrize("status, said", [(process.RUNNING, "上次更新跑到一半断了"), (process.STOPPED, "")])
def test_a_run_cut_off_is_told_and_one_stopped_by_hand_is_not(root, update_ui, status, said):
    _all(root, THU)
    _record(root, status)
    trouble = "".join(update_ui.read(root).trouble)
    assert trouble.startswith(said) and bool(trouble) is bool(said)


def test_a_share_tools_offer_updates_and_research_pages_switch_source(root):
    _all(root, THU)
    at = _open(root)
    for page in PAGE_URL_PATHS:
        goto_page(at, page)
        assert not at.exception, at.exception
        if page in {"研究工作台", "数据中心", "因子研究", "组合回测", "实验记录", "模拟跟踪"}:
            assert not any(b.key == "update_start" for b in at.button)
            assert any(b.key == "research_source" for b in at.get("button_group"))
            continue
        button = at.button("update_start")
        assert button.label == "更新" and button.help.startswith("约 20 分钟。"), (page, button.label, button.help)
        assert "数据截至 09-17" in _status(at) and sits_on_the_right(at, "update_start"), page
        assert _title_row(at, "update_start")[:4] == ["qd-head", "empty", "qd-head-status", "update_start"], page


def test_what_replaces_a_clicked_button_never_shows_up_under_the_cursor(root, chain_elsewhere):
    _all(root, THU)
    assert _title_row(_open(root), "update_start") == ["qd-head", "empty", "qd-head-status", "update_start",
                                                       "page_link"]
    chain_elsewhere(_runs(root), "market_scan")
    _fake_run(root, "market_scan", "running", log=HALFWAY)
    at = _open(root)
    assert _title_row(at, "update_stop") == ["qd-head", "update_stop", "qd-head-status", "empty", "page_link"]
    assert "update_start" not in _keys(at)


def test_the_help_link_keeps_its_place_when_there_is_no_button(root):
    """一挪位，整页重跑时旧的还没撤，会闪出两个“帮助中心”。"""
    _all(root, FRI)
    at = _open(root)
    link = next(e for e in at.get("page_link") if e.proto.label == "帮助中心")
    row = path_to_element(at, link)[-1]
    assert [i for i, e in row.children.items() if e is link] == [4], list(row.children.values())
    assert not _keys(at) & {"update_start", "update_stop"}


@pytest.mark.parametrize("page, idle, busy", [(HOME, 30.0, 2.0), (ENTRY, 5.0, 5.0)])
def test_the_head_refreshes_itself(root, monkeypatch, chain_elsewhere, page, idle, busy):
    seen = []
    real = ScriptRunContext.enqueue

    def spy(self, msg):
        if msg.WhichOneof("type") == "auto_rerun":
            seen.append(msg.auto_rerun.interval)
        return real(self, msg)
    at = _open(root, page)
    monkeypatch.setattr(ScriptRunContext, "enqueue", spy)
    at.run()
    assert idle in seen and busy not in set(seen) - {idle}, seen
    seen.clear()
    chain_elsewhere(_runs(root), "market_scan")
    at.run()
    assert busy in seen, seen


def _reads_when(at: AppTest, monkeypatch, happens) -> int:
    """页头刷新的那一刻正好出了新情况：数它一共读了几次，整页重跑过就会多出两次。"""
    module, count = app_module("update_ui"), []
    real = module.read

    def read(root):
        count.append(1)
        if len(count) == 2:
            happens()
        return real(root)
    monkeypatch.setattr(module, "read", read)
    at.run()
    assert not at.exception, at.exception
    return len(count)


@pytest.mark.parametrize("page, reads", [(HOME, 4), ("信号", 4), (ENTRY, 2)])
def test_new_results_reload_the_page_but_never_the_journal_form(root, monkeypatch, page, reads):
    _all(root, THU)
    at = _open(root, page)
    assert _reads_when(at, monkeypatch, lambda: _results(root, signals=FRI)) == reads
    assert "**信号跟踪**：到 09-18" in _status(at).replace("<b>", "**").replace("</b>", "**")


def test_a_job_starting_or_ending_reloads_the_page_too(root, monkeypatch, chain_elsewhere):
    _all(root, THU)
    at = _open(root, CONSOLE)
    assert _reads_when(at, monkeypatch, lambda: chain_elsewhere(_runs(root), "market_scan")) == 4
    assert at.button("start_backtest").disabled


def test_a_state_file_caught_half_written_does_not_reload_the_page(root, monkeypatch):
    _all(root, THU)
    at = _open(root)

    def broken():
        _runs(root).mkdir(parents=True, exist_ok=True)
        (_runs(root) / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    assert _reads_when(at, monkeypatch, broken) == 2
    assert "未知" in _status(at)


def test_a_failure_is_a_line_with_a_way_there_except_where_it_would_be_in_the_way(root):
    _results(root, signals=FRI, scan=THU, closes=FRI)
    _record(root, process.FAILED, SCAN_DOWN)
    said = "全市场扫描没跑成：连不上数据源。"
    at = _open(root)
    links = [e.proto.page for e in at.get("page_link") if e.proto.label == app_module("guide").UPDATE_LINK]
    assert said in _notices(at) and links == ["console"]
    goto_page(at, ENTRY)
    assert said not in _notices(at) and said in _status(at), "自己冒出来的一行会把正在填的表单往下顶"
    goto_page(at, CONSOLE)
    assert said not in _notices(at), "控制台的卡片上已经写着了"


@pytest.mark.parametrize("name, told", [(autorun.MANUAL, True), (autorun.LAST, False)])
def test_a_run_cut_off_is_told_on_the_console_unless_a_card_does(root, name, told):
    _all(root, THU)
    _record(root, process.RUNNING, name=name)
    at = _open(root)
    assert "上次更新跑到一半断了" in _notices(at)
    assert ("上次更新跑到一半断了" in _notices(goto_page(at, CONSOLE))) is told


def test_the_buttons_start_and_stop_the_run(root, monkeypatch, chain_elsewhere):
    _all(root, THU)
    calls = []
    monkeypatch.setattr(autorun, "start_now", lambda r: calls.append(("start", r.resolve())))
    monkeypatch.setattr(autorun, "stop_now", lambda r: calls.append(("stop", r.resolve())))
    at = _open(root)
    at.button("update_start").click().run()
    chain_elsewhere(_runs(root), "market_scan")
    at.run()
    at.button("update_stop").click().run()
    assert calls == [("start", root.resolve()), ("stop", root.resolve())]


@pytest.mark.parametrize("page", [HOME, ENTRY, CONSOLE])
def test_a_run_that_cannot_start_says_why_until_one_does(root, monkeypatch, chain_elsewhere, page):
    def refuse(_):
        raise RuntimeError("缺少运行组件")
    _all(root, THU)
    monkeypatch.setattr(autorun, "start_now", refuse)
    at = _open(root, page)
    at.button("update_start").click().run()
    assert "没能开始更新：缺少运行组件" in _notices(at)
    chain_elsewhere(_runs(root), "market_scan")
    at.run()
    assert "没能开始更新" not in _notices(at)


def test_nothing_else_can_be_started_between_two_jobs(root, chain_elsewhere):
    chain_elsewhere(_runs(root), "market_breadth")
    at = _open(root, CONSOLE)
    starts = {b.key: b.disabled for b in at.button if b.key.startswith(("start_", "trial_", "rerun_"))}
    assert len(starts) == 8 and all(starts.values()), starts
    assert goto_page(at, "回测报告").button("bar_start_backtest").disabled


@pytest.mark.parametrize("have, now, late", [
    (THU, datetime(2026, 9, 18, 12, 0), False),
    (THU, datetime(2026, 9, 18, 17, 29), False),
    (THU, datetime(2026, 9, 18, 17, 30), True),
    (THU, datetime(2026, 9, 20, 12, 0), True),
    (FRI, datetime(2026, 9, 19, 12, 0), False),
    (FRI, datetime(2026, 9, 21, 17, 29), False),
    (FRI, datetime(2026, 9, 21, 17, 30), True),
])
def test_every_page_agrees_on_whether_the_results_are_old(root, monkeypatch, have, now, late):
    monkeypatch.setattr(market, "now", lambda: now)
    _all(root, have)
    at = _open(root)
    assert ("update_start" in _keys(at)) is late and ("已是最新" in _status(at)) is not late
    trend = [h for h in _htmls(at) if f"收盘数据截至 {have}" in h]
    assert trend and ("落后 1 个交易日" in "".join(trend)) is late, trend
    cards = [h for h in _htmls(goto_page(at, CONSOLE)) if 'class="qd-task-status"' in h]
    dated = [h for h in cards if str(have) in h]
    assert len(dated) == 3, cards
    for card in dated:
        assert ("落后 1 个交易日" in card or "还差 1 个交易日" in card) is late, card
    assert "不是今天的" not in "".join(cards)
