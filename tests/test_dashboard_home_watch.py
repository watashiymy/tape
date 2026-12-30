import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from quant import filelock, watch
from quant.market.store import MarketStore
from quant.watch import alerts, hold, keeper
from quant.watch import state as day_state
from quant.watch.alerts import Alert
from quant.watch.state import DayState
from tests.conftest import app_module, copy_app, element_path, path_to_element, sits_on_the_right

TODAY = date(2026, 12, 30)
MORNING = datetime(2026, 12, 30, 10, 30)
TITLE = "盘中提醒"
START_HINT = "面板这次不会自动启动它，要盯就按“启动”。"
HELD_HINT = "今天手动停了，面板不再自动启动它；明天照常。"
LOG = "output/watch/logs/2026-12-30.log"


@pytest.fixture
def at_time(monkeypatch):
    def set_to(when: datetime) -> None:
        monkeypatch.setattr(watch, "now", lambda: when)

    set_to(MORNING)
    return set_to


def _state(root: Path, *, day: date = TODAY, alive: datetime = MORNING, **fields) -> None:
    day_state.save(root, DayState(day=day.isoformat(), alive=alive.isoformat(timespec="seconds"),
                                  **fields))


def _log(root: Path, *rows: tuple[str, str, str], day: date = TODAY) -> None:
    path = alerts.log_path(root, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for at, kind, text in rows:
            f.write(alerts.line(Alert(kind, text), datetime.fromisoformat(f"{day}T{at}")) + "\n")


def _open(root: Path) -> AppTest:
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    assert not at.exception, at.exception
    return at


def _htmls(at: AppTest) -> list[str]:
    return [b for e in at.get("html") if not (b := e.proto.body).lstrip().startswith("<style>")]


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _head(at: AppTest) -> str | None:
    heads = [h for h in _htmls(at) if h.startswith(f'<div class="qd-section qd-section-bare">{TITLE}')]
    assert len(heads) <= 1
    return heads[0] if heads else None


def _pill(at: AppTest) -> tuple[str, str]:
    kind, text = re.search(r'qd-pill qd-pill-(\w+)"[^>]*>([^<]*)<', _head(at)).groups()
    return text, kind


def _rows(at: AppTest) -> list[str]:
    """提醒那几行，从上到下。首页“我的持仓与信号”也用同一种行，它们没有时刻那一格。"""
    return [_text(h) for h in _htmls(at)
            if h.startswith('<div class="qd-facts') and re.search(r'qd-facts-label">\d\d:\d\d:\d\d<', h)]


def _notices(at: AppTest) -> list[str]:
    return [_text(h) for h in _htmls(at) if h.startswith('<div class="qd-notice')]


def _head_element(at: AppTest):
    return next(e for e in at.get("html") if e.proto.body == _head(at))


def _buttons(at: AppTest) -> list[str]:
    return [b.key for b in at.button if b.key in ("watch_stop", "watch_start")]


def _starts(root: Path, *times: str) -> None:
    day_state.write_json(root / "output" / "watch" / "starts.json",
                         {"day": TODAY.isoformat(), "at": [f"{TODAY}T{at}" for at in times]})


def _run_log(root: Path, text: str) -> None:
    path = keeper.log_path(root, TODAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def kept(monkeypatch):
    """假装面板那条看着盯盘程序的线程在。"""
    monkeypatch.setattr(keeper, "alive", lambda: True)


@pytest.fixture
def spawned(monkeypatch):
    calls = []
    monkeypatch.setattr(keeper, "_spawn", lambda root, log: calls.append((root, log)))
    return calls


class Running:
    def __init__(self, root: Path) -> None:
        self._path = day_state.lock_path(root)

    def __enter__(self) -> None:
        self._fd = filelock.take(self._path)

    def __exit__(self, *exc) -> None:
        os.close(self._fd)


def test_a_home_page_that_never_ran_the_watch_says_nothing_about_it(tmp_path, at_time):
    assert _head(_open(tmp_path)) is None


def test_while_it_runs_the_block_shows_the_phase_and_todays_lines_newest_first(tmp_path, at_time):
    at_time(datetime(2026, 12, 30, 14, 45, 30))
    _state(tmp_path, alive=datetime(2026, 12, 30, 14, 45, 27), phase="盯盘中", done=["open", "tail"])
    _log(tmp_path,
         ("09:26:00", alerts.OPEN, "今天盯持仓 1 只（1 只设了止损价）、信号池 2 只。行情正常。"),
         ("10:32:09", alerts.TOUCH, "美的集团 000333 现价 9.40，计划止损价 9.50，低 1.1%。"),
         ("14:45:00", alerts.TAIL, "按现价收盘，信号池会出 1 个信号。"),
         ("14:45:00", alerts.TAIL, "买入 贵州茅台 600519 双均线交叉：现价 10.20。"))
    with Running(tmp_path):
        at = _open(tmp_path)
        assert app_module("watch_ui").look(watch.now()).pace == "fast"
    assert _pill(at) == ("盯盘中", "running") and _buttons(at) == ["watch_stop"]
    assert "今天 4 条" in _text(_head(at))
    assert _rows(at) == [
        "尾盘预判 14:45:00 按现价收盘，信号池会出 1 个信号。",
        "尾盘预判 14:45:00 买入 贵州茅台 600519 双均线交叉：现价 10.20。",
        "触及止损 10:32:09 美的集团 000333 现价 9.40，计划止损价 9.50，低 1.1%。",
        "开盘前 09:26:00 今天盯持仓 1 只（1 只设了止损价）、信号池 2 只。行情正常。"]
    assert _notices(at) == []


def test_running_with_nothing_written_yet_says_so(tmp_path, at_time):
    at_time(datetime(2026, 12, 30, 9, 10))
    _state(tmp_path, alive=datetime(2026, 12, 30, 9, 9, 40), phase="等开盘")
    with Running(tmp_path):
        at = _open(tmp_path)
    assert _pill(at) == ("等开盘", "running")
    assert "今天还没有提醒" in [c.value for c in at.caption]
    assert _rows(at) == [] and "条" not in _text(_head(at))


def test_a_program_that_just_started_reads_as_running_before_it_has_said_anything(tmp_path, at_time):
    _state(tmp_path, day=date(2026, 12, 29), phase="已收盘", done=["open", "tail", "close"])
    with Running(tmp_path):
        at = _open(tmp_path)
    assert _pill(at) == ("运行中", "running")


def test_lost_quotes_and_a_silent_program_are_flagged(tmp_path, at_time):
    _state(tmp_path, phase="盯盘中", lost_since="2026-12-30T10:28:00")
    with Running(tmp_path):
        assert _pill(_open(tmp_path)) == ("取不到行情", "failed")

    other = tmp_path / "other"
    _state(other, alive=MORNING - timedelta(minutes=5), phase="盯盘中")
    with Running(other):
        assert _pill(_open(other)) == ("没有响应", "failed")


def test_a_day_watched_to_the_end_reads_done_and_keeps_its_lines(tmp_path, at_time):
    at_time(datetime(2026, 12, 30, 20, 0))
    _state(tmp_path, alive=datetime(2026, 12, 30, 15, 5), phase="已收盘", done=["open", "tail", "close"])
    _log(tmp_path, ("15:05:00", alerts.CLOSE, "信号池：按收盘价没有新信号，和 14:45 的预判一样。"))
    at = _open(tmp_path)
    assert _pill(at) == ("今天已盯完", "idle") and _buttons(at) == []
    assert _rows(at) == ["收盘确认 15:05:00 信号池：按收盘价没有新信号，和 14:45 的预判一样。"]
    assert _notices(at) == []
    assert app_module("watch_ui").look(watch.now()).pace == "still"


def test_a_watch_that_stopped_midway_is_flagged_with_what_restarting_does(tmp_path, at_time):
    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 2), phase="盯盘中", done=["open"])
    _log(tmp_path, ("09:26:00", alerts.OPEN, "今天没有持仓，信号池 2 只。行情正常。"))
    at = _open(tmp_path)
    assert _pill(at) == ("中途停了", "failed") and _buttons(at) == ["watch_start"]
    assert _notices(at) == ["盯盘程序中途停了。重新启动就接着盯，记过的提醒不会再记一遍。"]
    assert len(_rows(at)) == 1
    assert app_module("watch_ui").look(watch.now()).pace == "slow"

    at_time(datetime(2026, 12, 30, 16, 0))
    late = _open(tmp_path)
    assert _pill(late) == ("中途停了", "failed") and _buttons(late) == ["watch_start"]
    assert _notices(late) == ["盯盘程序今天中途停了，收盘确认没记。现在启动会补上。"]


def test_once_used_a_trading_morning_without_it_says_it_is_not_running(tmp_path, at_time):
    _state(tmp_path, day=date(2026, 12, 29), phase="已收盘", done=["open", "tail", "close"])
    at = _open(tmp_path)
    assert _pill(at) == ("没在跑", "idle") and _buttons(at) == ["watch_start"]
    assert _notices(at) == [START_HINT]
    assert _rows(at) == []


@pytest.mark.parametrize("when", [datetime(2026, 12, 30, 8, 30), datetime(2026, 12, 30, 20, 0),
                                  datetime(2026, 12, 26, 10, 30)])
def test_outside_trading_hours_an_idle_watch_takes_no_room(tmp_path, at_time, when):
    at_time(when)
    _state(tmp_path, day=date(2026, 12, 25), phase="已收盘", done=["open", "tail", "close"])
    assert _head(_open(tmp_path)) is None


def test_a_holiday_by_the_calendar_takes_no_room_either(tmp_path, at_time):
    _state(tmp_path, day=date(2026, 12, 29), phase="已收盘", done=["open", "tail", "close"])
    days = [TODAY - timedelta(days=n) for n in range(40, -10, -1)]
    MarketStore(tmp_path / "data" / "market").save_calendar(
        days, [d for d in days if d.weekday() < 5 and d != TODAY])
    assert _head(_open(tmp_path)) is None


def test_a_day_the_program_itself_found_to_be_a_holiday_takes_no_room(tmp_path, at_time):
    _state(tmp_path, alive=datetime(2026, 12, 30, 9, 45), phase="休市")
    assert _head(_open(tmp_path)) is None


def _looker(root: Path):
    """先开一遍首页，把面板钉在 root 上，再直接问它某一刻该显示什么。"""
    _open(root)
    return app_module("watch_ui").look


def test_the_reminder_to_start_it_runs_from_nine_to_half_past_three(tmp_path, at_time):
    _state(tmp_path, day=date(2026, 12, 29), phase="已收盘", done=["open", "tail", "close"])
    look = _looker(tmp_path)
    assert look(datetime(2026, 12, 30, 8, 59, 59)) is None
    for when in (datetime(2026, 12, 30, 9, 0), datetime(2026, 12, 30, 15, 29, 59)):
        seen = look(when)
        assert (seen.pill, seen.hint, seen.urgent, seen.pace) == (("没在跑", "idle"), START_HINT, False, "slow")
        assert seen.action == "start"
    assert look(datetime(2026, 12, 30, 15, 30)) is None


def test_a_watch_that_stopped_midway_is_urgent_and_its_hint_changes_at_the_close(tmp_path, at_time):
    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 2), phase="盯盘中", done=["open"])
    look = _looker(tmp_path)
    before, after = look(datetime(2026, 12, 30, 14, 59, 59)), look(datetime(2026, 12, 30, 15, 0))
    assert before.urgent and after.urgent
    assert before.hint == "盯盘程序中途停了。重新启动就接着盯，记过的提醒不会再记一遍。"
    assert after.hint == "盯盘程序今天中途停了，收盘确认没记。现在启动会补上。"
    assert (before.pace, after.pace, look(datetime(2026, 12, 30, 15, 30)).pace) == ("slow", "slow", "still")


def test_a_running_program_reads_silent_after_a_minute_and_a_half_without_a_round(tmp_path, at_time):
    _state(tmp_path, phase="盯盘中", lost_since="2026-12-30T10:28:00")
    look = _looker(tmp_path)
    with Running(tmp_path):
        assert look(MORNING + timedelta(seconds=90)).pill == ("取不到行情", "failed")
        assert look(MORNING + timedelta(seconds=91)).pill == ("没有响应", "failed")


def test_todays_lines_show_without_a_state_file_and_nobody_is_told_to_start_it_after_hours(tmp_path, at_time):
    _log(tmp_path, ("09:26:00", alerts.OPEN, "今天没有持仓，信号池 2 只。行情正常。"))
    look = _looker(tmp_path)
    day, night = look(MORNING), look(datetime(2026, 12, 30, 20, 0))
    assert (day.pill, len(day.entries), day.hint, day.pace) == (("没在跑", "idle"), 1, START_HINT, "slow")
    assert (night.pill, len(night.entries), night.hint, night.pace) == (("没在跑", "idle"), 1, "", "still")
    assert (day.action, night.action) == ("start", "")


def test_the_block_is_drawn_at_the_pace_its_state_calls_for(tmp_path, at_time, monkeypatch):
    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 2), phase="盯盘中", done=["open"])
    _open(tmp_path)
    watch_ui = app_module("watch_ui")
    drawn = []
    for name in ("_fast", "_slow", "_draw"):
        monkeypatch.setattr(watch_ui, name, lambda *args, name=name: drawn.append(name))
    watch_ui.section()
    with Running(tmp_path):
        watch_ui.section()
    at_time(datetime(2026, 12, 30, 20, 0))
    watch_ui.section()
    assert drawn == ["_slow", "_fast", "_draw"]


def test_a_block_whose_pace_no_longer_fits_has_the_whole_page_drawn_again(tmp_path, at_time, monkeypatch):
    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 2), phase="盯盘中", done=["open"])
    _open(tmp_path)
    watch_ui = app_module("watch_ui")
    calls = []
    monkeypatch.setattr(watch_ui.st, "rerun", lambda: calls.append("rerun"))
    monkeypatch.setattr(watch_ui, "_draw", lambda seen: calls.append(seen.pace))
    watch_ui._body("slow")
    assert calls == ["slow"]
    watch_ui._body("fast")
    assert calls == ["slow", "rerun", "slow"]


def test_lines_from_another_day_are_not_todays(tmp_path, at_time):
    _state(tmp_path, day=date(2026, 12, 29), phase="已收盘", done=["open", "tail", "close"])
    _log(tmp_path, ("15:05:00", alerts.CLOSE, "信号池：按收盘价没有新信号。"), day=date(2026, 12, 29))
    at = _open(tmp_path)
    assert _rows(at) == [] and "条" not in _text(_head(at))


def test_a_long_day_scrolls_inside_a_fixed_box_and_a_short_one_does_not(tmp_path, at_time):
    watch_ui = None
    for n, root in ((8, tmp_path / "short"), (9, tmp_path / "long")):
        _state(root, phase="盯盘中", done=["open"])
        _log(root, *[(f"10:{i:02d}:00", alerts.TOUCH, f"第 {i} 条") for i in range(n)])
        at = _open(root)
        watch_ui = app_module("watch_ui")
        assert len(_rows(at)) == n
        heights = [h.pixel_height for b in _blocks(at.main)
                   if (h := getattr(b.proto, "height_config", None)) is not None and h.pixel_height]
        assert heights == ([watch_ui.SCROLL_HEIGHT] if n > watch_ui.SCROLL_OVER else [])
    assert watch_ui.SCROLL_OVER == 8


def _blocks(node):
    for child in getattr(node, "children", {}).values():
        if hasattr(child, "children"):
            yield child
            yield from _blocks(child)


def test_stop_sits_on_the_right_of_the_title_line_and_pressing_it_stops_for_the_day(tmp_path, at_time):
    _state(tmp_path, phase="盯盘中", done=["open"])
    with Running(tmp_path):
        at = _open(tmp_path)
        htmls = _htmls(at)
        assert htmls[htmls.index(_head(at)) + 1] == '<div class="qd-section-rule"></div>'
        assert htmls.count('<div class="qd-section-rule"></div>') == 1
        assert element_path(at, "watch_stop")[-1] is path_to_element(at, _head_element(at))[-2]
        stop = at.button(key="watch_stop")
        assert stop.label == "停止" and stop.proto.help == "今天不再盯，面板也不再自动启动它；明天照常。"
        assert sits_on_the_right(at, "watch_stop")
        at = stop.click().run()
        assert not at.exception
        assert hold.on(tmp_path, TODAY)
        assert _pill(at) == ("正在停止", "idle") and _buttons(at) == [] and _notices(at) == []
        assert app_module("watch_ui").look(watch.now()).pace == "fast"
    after = _open(tmp_path)
    assert _pill(after) == ("已停止", "idle") and _notices(after) == [HELD_HINT]
    assert _buttons(after) == ["watch_start"]
    assert not app_module("watch_ui").look(watch.now()).urgent


def test_a_program_told_to_stop_that_no_longer_answers_is_not_called_stopping(tmp_path, at_time):
    _state(tmp_path, alive=MORNING - timedelta(minutes=5), phase="盯盘中")
    hold.put(tmp_path, MORNING)
    with Running(tmp_path):
        at = _open(tmp_path)
    assert _pill(at) == ("没有响应", "failed") and _buttons(at) == []


def test_start_on_a_stopped_day_clears_the_stop_and_starts_it(tmp_path, at_time, spawned):
    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 2), phase="盯盘中", done=["open"])
    hold.put(tmp_path, datetime(2026, 12, 30, 10, 2, 5))
    at = _open(tmp_path)
    start = at.button(key="watch_start")
    assert start.label == "启动" and sits_on_the_right(at, "watch_start")
    at = start.click().run()
    assert not at.exception
    assert [(root.resolve(), log.resolve()) for root, log in spawned] == [
        (tmp_path.resolve(), keeper.log_path(tmp_path, TODAY).resolve())]
    assert not hold.on(tmp_path, TODAY)
    assert keeper.log_path(tmp_path, TODAY).read_text(encoding="utf-8") == "10:30:00 在面板上按了“启动”。\n"
    assert _pill(at) == ("正在启动", "running") and _buttons(at) == [] and _notices(at) == []
    assert app_module("watch_ui").look(watch.now()).pace == "fast"


def test_a_stopped_day_keeps_its_start_after_hours_and_takes_no_room_when_there_is_nothing_else(tmp_path, at_time):
    hold.put(tmp_path, MORNING)
    look = _looker(tmp_path)
    assert look(MORNING).pill == ("已停止", "idle") and look(MORNING).pace == "slow"
    assert look(datetime(2026, 12, 30, 16, 0)) is None

    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 2), phase="盯盘中", done=["open"])
    late = look(datetime(2026, 12, 30, 16, 0))
    assert (late.pill, late.hint, late.action, late.pace) == (("已停止", "idle"), HELD_HINT, "start", "still")


def test_a_day_watched_to_the_end_reads_done_even_if_it_was_stopped_on_the_way(tmp_path, at_time):
    _state(tmp_path, alive=datetime(2026, 12, 30, 15, 5), phase="已收盘", done=["open", "tail", "close"])
    hold.put(tmp_path, datetime(2026, 12, 30, 11, 0))
    seen = _looker(tmp_path)(datetime(2026, 12, 30, 15, 10))
    assert (seen.pill, seen.action, seen.hint) == (("今天已盯完", "idle"), "", "")


def test_with_the_panel_keeping_watch_a_trading_morning_reads_starting(tmp_path, at_time, kept):
    at = _open(tmp_path)
    assert _pill(at) == ("正在启动", "running") and _notices(at) == [] and _buttons(at) == []
    look = app_module("watch_ui").look
    assert look(watch.now()).pace == "fast"
    assert look(datetime(2026, 12, 30, 8, 59, 59)) is None and look(datetime(2026, 12, 30, 15, 30)) is None
    assert look(datetime(2026, 12, 26, 10, 30)) is None


def test_with_the_panel_keeping_watch_a_watch_that_died_reads_starting_until_half_past_three(tmp_path, at_time, kept):
    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 2), phase="盯盘中", done=["open"])
    look = _looker(tmp_path)
    seen = look(MORNING)
    assert (seen.pill, seen.hint, seen.action, seen.urgent) == (("正在启动", "running"), "", "", False)
    late = look(datetime(2026, 12, 30, 15, 30))
    assert (late.pill, late.action) == (("中途停了", "failed"), "start")
    assert late.hint == "盯盘程序今天中途停了，收盘确认没记。现在启动会补上。"


def test_three_tries_that_never_ran_read_as_cannot_start_with_the_last_line_it_said(tmp_path, at_time, kept):
    _run_log(tmp_path, "10:29:40 面板自动启动盯盘程序。\nTraceback (most recent call last):\nRuntimeError: boom\n\n")
    look = _looker(tmp_path)
    _starts(tmp_path, "10:28:40", "10:29:00")
    assert look(MORNING).pill == ("正在启动", "running")
    _starts(tmp_path, "10:28:40", "10:29:00", "10:29:41")
    assert look(MORNING).pill == ("正在启动", "running")
    _starts(tmp_path, "10:28:40", "10:29:00", "10:29:40")
    seen = look(MORNING)
    assert (seen.pill, seen.urgent, seen.action, seen.pace) == (("启动不了", "failed"), True, "stop", "slow")
    assert seen.hint == f"盯盘程序启动了 3 次都没跑起来。面板每 5 分钟再试一次。运行日志 {LOG} 的最后一行：RuntimeError: boom"

    at = _open(tmp_path)
    assert _pill(at) == ("启动不了", "failed") and _notices(at) == [seen.hint]
    assert _buttons(at) == ["watch_stop"]
    at = at.button(key="watch_stop").click().run()
    assert hold.on(tmp_path, TODAY) and _pill(at) == ("已停止", "idle") and _buttons(at) == ["watch_start"]


def test_without_the_keeper_one_try_that_never_ran_is_said_and_can_be_tried_again(tmp_path, at_time):
    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 2), phase="盯盘中", done=["open"])
    _starts(tmp_path, "10:29:40")
    look = _looker(tmp_path)
    assert look(datetime(2026, 12, 30, 10, 29, 59)).pill == ("正在启动", "running")
    seen = look(MORNING)
    assert (seen.pill, seen.urgent, seen.action) == (("启动不了", "failed"), True, "start")
    assert seen.hint == f"盯盘程序启动了，没跑起来。运行日志在 {LOG}。"
    _run_log(tmp_path, "10:29:40 在面板上按了“启动”。\nRuntimeError: boom\n")
    assert look(MORNING).hint == f"盯盘程序启动了，没跑起来。运行日志 {LOG} 的最后一行：RuntimeError: boom"


def test_tries_before_its_last_round_are_tries_that_worked(tmp_path, at_time, monkeypatch):
    _state(tmp_path, alive=datetime(2026, 12, 30, 10, 20), phase="盯盘中", done=["open"])
    _starts(tmp_path, "09:00:03", "10:00:00", "10:00:30", "10:01:00")
    look = _looker(tmp_path)
    seen = look(MORNING)
    assert (seen.pill, seen.action) == (("中途停了", "failed"), "start")
    monkeypatch.setattr(keeper, "alive", lambda: True)
    assert look(MORNING).pill == ("正在启动", "running")


def test_the_stuck_line_is_cut_when_the_program_said_something_very_long(tmp_path, at_time):
    _open(tmp_path)
    guide = app_module("guide")
    text = guide.watch_stuck(2, "x" * 121, LOG, None)
    assert text == f"盯盘程序启动了 2 次都没跑起来。运行日志 {LOG} 的最后一行：{'x' * 120}…"
    assert guide.watch_stuck(2, "x" * 120, LOG, None).endswith("x" * 120)


def test_before_nine_an_empty_block_keeps_looking_only_when_the_panel_will_start_it(tmp_path, at_time, monkeypatch):
    _open(tmp_path)
    watch_ui = app_module("watch_ui")
    early = datetime(2026, 12, 30, 8, 30)
    assert watch_ui.look(early) is None and watch_ui._pace(None, early) == "still"
    monkeypatch.setattr(keeper, "alive", lambda: True)
    assert watch_ui.look(early) is None and watch_ui._pace(None, early) == "slow"
    assert watch_ui._pace(None, datetime(2026, 12, 26, 8, 30)) == "still"
    assert watch_ui._pace(None, datetime(2026, 12, 30, 9, 0)) == "still"
    assert watch_ui._pace(None, datetime(2026, 12, 30, 16, 0)) == "still"

    drawn, calls = [], []
    for name in ("_fast", "_slow", "_draw"):
        monkeypatch.setattr(watch_ui, name, lambda *args, name=name: drawn.append(name))
    monkeypatch.setattr(watch_ui.st, "rerun", lambda: calls.append("rerun"))
    at_time(early)
    watch_ui.section()
    watch_ui._body("slow")
    assert drawn == ["_slow"] and calls == []
    watch_ui._body("fast")
    assert calls == ["rerun"]


def test_a_watch_cut_before_nine_is_looked_at_again_when_the_panel_will_start_it(tmp_path, at_time, monkeypatch):
    early = datetime(2026, 12, 30, 8, 30)
    _state(tmp_path, alive=datetime(2026, 12, 30, 8, 10), phase="等开盘")
    look = _looker(tmp_path)
    assert (look(early).pill, look(early).pace, look(early).action) == (("中途停了", "failed"), "still", "start")
    monkeypatch.setattr(keeper, "alive", lambda: True)
    assert look(early).pace == "slow"
