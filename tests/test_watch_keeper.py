import json
import os
import signal
import subprocess
import sys
import threading
import time as stopwatch
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from quant import filelock
from quant.market.store import MarketStore
from quant.watch import hold, keeper
from quant.watch import state as day_state
from quant.watch.state import DayState

# conftest 把这两个换成了不会真动手的；这里留着原来的，测它们自己的时候用。
KEEP, SPAWN = keeper.keep, keeper._spawn
TODAY = date(2026, 12, 30)
MORNING = datetime(2026, 12, 30, 10, 30)


@pytest.fixture
def spawned(monkeypatch):
    calls = []
    monkeypatch.setattr(keeper, "_spawn", lambda root, log: calls.append((root, log)))
    return calls


def _state(root: Path, *, day: date = TODAY, **fields) -> None:
    day_state.save(root, DayState(day=day.isoformat(), **fields))


def _log(root: Path, day: date = TODAY) -> list[str]:
    path = keeper.log_path(root, day)
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


class Running:
    def __init__(self, root: Path) -> None:
        self._path = day_state.lock_path(root)

    def __enter__(self) -> None:
        self._fd = filelock.take(self._path)

    def __exit__(self, *exc) -> None:
        os.close(self._fd)


def test_no_test_can_start_a_real_watch_or_leave_a_keeper_behind(tmp_path):
    with pytest.raises(AssertionError):
        keeper._spawn(tmp_path, tmp_path / "run.log")
    assert keeper.keep(tmp_path) is False and not keeper.alive()


def test_a_stop_holds_for_the_day_it_was_pressed_and_no_longer(tmp_path):
    assert not hold.on(tmp_path, TODAY)
    hold.put(tmp_path, MORNING)
    assert hold.on(tmp_path, TODAY)
    assert not hold.on(tmp_path, TODAY + timedelta(days=1)) and not hold.on(tmp_path, TODAY - timedelta(days=1))
    hold.lift(tmp_path)
    assert not hold.on(tmp_path, TODAY)
    hold.lift(tmp_path)


@pytest.mark.parametrize("text", ["", "not json", "[]", '"2026-12-30"', '{"day": 20261230}', '{"at": "2026-12-30"}'])
def test_a_hold_file_that_is_not_ours_holds_nothing(tmp_path, text):
    hold.path(tmp_path).parent.mkdir(parents=True)
    hold.path(tmp_path).write_text(text, encoding="utf-8")
    assert not hold.on(tmp_path, TODAY)


def test_it_is_due_from_nine_to_half_past_three_on_a_weekday(tmp_path):
    at = lambda text: datetime.fromisoformat(f"2026-12-30T{text}")
    assert [keeper.due(tmp_path, at(text)) for text in ("08:59:59", "09:00:00", "15:29:59", "15:30:00")] == [
        False, True, True, False]
    assert not keeper.due(tmp_path, datetime(2026, 12, 26, 10, 30))
    assert keeper.open_day(tmp_path, at("08:00:00")) and not keeper.open_day(tmp_path, datetime(2026, 12, 26, 8))


def test_a_holiday_by_the_calendar_is_not_due_and_an_unreadable_calendar_counts_as_open(tmp_path):
    days = [TODAY - timedelta(days=n) for n in range(40, -10, -1)]
    store = MarketStore(tmp_path / "data" / "market")
    store.save_calendar(days, [d for d in days if d.weekday() < 5 and d != TODAY])
    assert not keeper.due(tmp_path, MORNING) and not keeper.open_day(tmp_path, MORNING)
    assert keeper.due(tmp_path, MORNING - timedelta(days=1))

    (tmp_path / "data" / "market" / "calendar.parquet").write_bytes(b"not a parquet file")
    assert keeper.due(tmp_path, MORNING)


def test_it_is_wanted_until_the_day_is_stopped_finished_or_found_closed(tmp_path):
    assert keeper.wanted(tmp_path, MORNING)
    assert not keeper.wanted(tmp_path, datetime(2026, 12, 30, 16, 0))

    _state(tmp_path, phase="盯盘中", done=["open"])
    assert keeper.wanted(tmp_path, MORNING)
    _state(tmp_path, phase="已收盘", done=["open", "tail", "close"])
    assert not keeper.wanted(tmp_path, MORNING)
    _state(tmp_path, phase="休市")
    assert not keeper.wanted(tmp_path, MORNING)
    _state(tmp_path, day=date(2026, 12, 29), phase="已收盘", done=["open", "tail", "close"])
    assert keeper.wanted(tmp_path, MORNING)

    hold.put(tmp_path, MORNING)
    assert not keeper.wanted(tmp_path, MORNING)
    assert keeper.wanted(tmp_path, MORNING + timedelta(days=1))


def test_starting_it_notes_the_time_writes_a_line_in_the_run_log_and_hands_over_that_log(tmp_path, spawned):
    assert keeper.start(tmp_path, MORNING)
    log = tmp_path / "output" / "watch" / "logs" / "2026-12-30.log"
    assert spawned == [(tmp_path, log)]
    assert _log(tmp_path) == ["10:30:00 面板自动启动盯盘程序。"]
    assert keeper.starts(tmp_path, TODAY) == [MORNING]
    assert keeper.starts(tmp_path, TODAY + timedelta(days=1)) == []


def test_the_first_tries_come_quickly_and_later_ones_five_minutes_apart(tmp_path, spawned):
    tried = []
    for seconds in (0, 19, 20, 39, 40, 60, 339, 340, 400, 639, 640):
        if keeper.start(tmp_path, MORNING + timedelta(seconds=seconds)):
            tried.append(seconds)
    assert tried == [0, 20, 40, 340, 640]
    assert len(spawned) == 5 and len(_log(tmp_path)) == 5
    assert (keeper.QUICK, keeper.SETTLE_S, keeper.SLOW_S) == (3, 20.0, 300.0)


def test_tries_that_worked_do_not_use_up_the_quick_ones(tmp_path, spawned):
    for seconds in (0, 20, 40):
        assert keeper.start(tmp_path, MORNING + timedelta(seconds=seconds))
    assert keeper.failed_starts(tmp_path, MORNING + timedelta(seconds=50)) == [
        MORNING + timedelta(seconds=seconds) for seconds in (0, 20, 40)]

    _state(tmp_path, alive=(MORNING + timedelta(seconds=41)).isoformat(), phase="盯盘中")
    assert keeper.failed_starts(tmp_path, MORNING + timedelta(seconds=50)) == []
    tried = [seconds for seconds in (50, 69, 70, 90, 110, 389, 390)
             if keeper.start(tmp_path, MORNING + timedelta(seconds=seconds))]
    assert tried == [50, 70, 90, 390]

    _state(tmp_path, day=date(2026, 12, 29), alive="2026-12-29T15:05:00", phase="已收盘")
    assert len(keeper.failed_starts(tmp_path, MORNING + timedelta(minutes=10))) == 7


def test_a_start_in_the_same_second_as_its_first_round_counts_as_one_that_worked(tmp_path, spawned):
    keeper.start(tmp_path, MORNING)
    _state(tmp_path, alive=MORNING.isoformat(), phase="盯盘中")
    assert keeper.failed_starts(tmp_path, MORNING + timedelta(seconds=30)) == []


def test_a_forced_start_does_not_wait_and_says_who_asked(tmp_path, spawned):
    assert keeper.start(tmp_path, MORNING)
    assert not keeper.start(tmp_path, MORNING + timedelta(seconds=1))
    assert keeper.start(tmp_path, MORNING + timedelta(seconds=2), keeper.ASKED, force=True)
    assert _log(tmp_path) == ["10:30:00 面板自动启动盯盘程序。", "10:30:02 在面板上按了“启动”。"]


def test_a_running_watch_is_not_started_again(tmp_path, spawned):
    with Running(tmp_path):
        assert keeper.running(tmp_path)
        assert not keeper.start(tmp_path, MORNING) and not keeper.start(tmp_path, MORNING, force=True)
    assert not keeper.running(tmp_path)
    assert spawned == [] and keeper.starts(tmp_path, TODAY) == [] and _log(tmp_path) == []


def test_yesterdays_tries_do_not_slow_todays(tmp_path, spawned):
    for seconds in (0, 20, 40):
        keeper.start(tmp_path, MORNING - timedelta(days=1) + timedelta(seconds=seconds))
    assert keeper.start(tmp_path, MORNING)
    assert keeper.starts(tmp_path, TODAY) == [MORNING]
    assert keeper.starts(tmp_path, TODAY - timedelta(days=1)) == []


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"day": "2026-12-30"}', '{"day": "2026-12-30", "at": 3}'])
def test_a_list_of_tries_that_is_not_ours_counts_as_none(tmp_path, spawned, text):
    path = tmp_path / "output" / "watch" / "starts.json"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    assert keeper.starts(tmp_path, TODAY) == []
    assert keeper.start(tmp_path, MORNING) and keeper.starts(tmp_path, TODAY) == [MORNING]


def test_entries_that_are_not_times_are_skipped(tmp_path):
    path = tmp_path / "output" / "watch" / "starts.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"day": "2026-12-30", "at": ["2026-12-30T09:00:03", 7, "soon"]}), encoding="utf-8")
    assert keeper.starts(tmp_path, TODAY) == [datetime(2026, 12, 30, 9, 0, 3)]


def test_a_try_that_could_not_even_be_launched_is_still_counted(tmp_path, monkeypatch):
    def broken(root, log):
        raise OSError("no such interpreter")

    monkeypatch.setattr(keeper, "_spawn", broken)
    with pytest.raises(OSError):
        keeper.start(tmp_path, MORNING)
    assert keeper.starts(tmp_path, TODAY) == [MORNING]
    assert not filelock.is_taken(filelock.lock_path(tmp_path / "output" / "watch" / "starts.json"))


def test_a_tick_starts_it_only_when_it_is_wanted_and_not_running(tmp_path, spawned):
    assert not keeper.tick(tmp_path, datetime(2026, 12, 30, 8, 0)) and spawned == []
    with Running(tmp_path):
        assert not keeper.tick(tmp_path, MORNING) and spawned == []
    assert keeper.tick(tmp_path, MORNING) and len(spawned) == 1


def test_stop_keeps_the_ticks_from_starting_it_and_resume_starts_it_at_once(tmp_path, spawned):
    keeper.tick(tmp_path, MORNING)
    keeper.stop(tmp_path, MORNING + timedelta(seconds=5))
    assert hold.on(tmp_path, TODAY)
    assert not keeper.tick(tmp_path, MORNING + timedelta(minutes=30)) and len(spawned) == 1

    assert keeper.resume(tmp_path, MORNING + timedelta(minutes=30, seconds=1))
    assert not hold.on(tmp_path, TODAY) and len(spawned) == 2
    assert _log(tmp_path)[-1] == "11:00:01 在面板上按了“启动”。"


def test_resume_does_not_wait_out_the_tries_that_failed(tmp_path, spawned):
    for seconds in (0, 20, 40):
        keeper.start(tmp_path, MORNING + timedelta(seconds=seconds))
    assert not keeper.start(tmp_path, MORNING + timedelta(seconds=41))
    assert keeper.resume(tmp_path, MORNING + timedelta(seconds=41)) and len(spawned) == 4


def test_resume_while_it_is_running_only_clears_the_stop(tmp_path, spawned):
    keeper.stop(tmp_path, MORNING)
    with Running(tmp_path):
        assert not keeper.resume(tmp_path, MORNING)
    assert not hold.on(tmp_path, TODAY) and spawned == []


def test_last_words_are_the_last_line_that_says_something(tmp_path):
    assert keeper.last_words(tmp_path, TODAY) == ""
    path = keeper.log_path(tmp_path, TODAY)
    path.parent.mkdir(parents=True)
    path.write_text("10:30:00 面板自动启动盯盘程序。\nTraceback (most recent call last):\n"
                    "  ModuleNotFoundError: No module named 'nope'  \n\n   \n", encoding="utf-8")
    assert keeper.last_words(tmp_path, TODAY) == "ModuleNotFoundError: No module named 'nope'"
    assert keeper.last_words(tmp_path, TODAY - timedelta(days=1)) == ""


def test_the_keeper_looks_every_half_minute(tmp_path, monkeypatch):
    looked, naps = [], []
    clock = iter(MORNING + timedelta(seconds=30 * n) for n in range(10))
    monkeypatch.setattr(keeper, "tick", lambda root, now: looked.append((root, now)))
    keeper._work(tmp_path, clock=lambda: next(clock), sleep=naps.append, turns=3)
    assert looked == [(tmp_path, MORNING + timedelta(seconds=30 * n)) for n in range(3)]
    assert naps == [30.0, 30.0, 30.0]


def test_the_keeper_reads_the_clock_at_each_look_not_the_one_from_when_it_was_loaded(tmp_path, monkeypatch):
    from quant import watch
    looked = []
    monkeypatch.setattr(keeper, "tick", lambda root, now: looked.append(now))
    for when in (MORNING, MORNING + timedelta(hours=1)):
        monkeypatch.setattr(watch, "now", lambda when=when: when)
        keeper._work(tmp_path, sleep=lambda seconds: None, turns=1)
    assert looked == [MORNING, MORNING + timedelta(hours=1)]
    assert keeper._work.__kwdefaults__["clock"] is None


def test_a_look_that_blows_up_does_not_end_the_keeper_and_is_said_once(tmp_path, monkeypatch, capsys):
    errors = iter([RuntimeError("boom"), RuntimeError("boom"), None, RuntimeError("boom"), ValueError("other")])
    looked = []

    def tick(root, now):
        looked.append(now)
        error = next(errors)
        if error is not None:
            raise error

    monkeypatch.setattr(keeper, "tick", tick)
    keeper._work(tmp_path, clock=lambda: MORNING, sleep=lambda seconds: None, turns=5)
    said = capsys.readouterr().err
    assert len(looked) == 5
    assert said.count("RuntimeError: boom") == 2 and said.count("ValueError: other") == 1


def test_one_process_keeps_only_one_keeper(tmp_path, monkeypatch):
    release, entered, roots = threading.Event(), threading.Event(), []

    def work(root):
        roots.append(root)
        entered.set()
        release.wait(10)

    monkeypatch.setattr(keeper, "_work", work)
    assert not keeper.alive()
    try:
        assert KEEP(tmp_path) and entered.wait(10)
        assert keeper.alive()
        assert not KEEP(tmp_path / "other")
        mine = [t for t in threading.enumerate() if t.name == keeper.THREAD]
        assert len(mine) == 1 and mine[0].daemon
    finally:
        release.set()
    mine[0].join(10)
    assert not keeper.alive() and roots == [tmp_path]


STAND_IN = """\
import json, os, sys, time
print("stand-in up", flush=True)
with open("seen.json.tmp", "w") as f:
    json.dump({"pid": os.getpid(), "sid": os.getsid(0), "argv": sys.argv[1:], "cwd": os.getcwd(),
               "color": os.environ.get("NO_COLOR", ""), "forced": os.environ.get("FORCE_COLOR", ""),
               "unbuffered": os.environ.get("PYTHONUNBUFFERED", ""), "stdin_tty": sys.stdin.isatty()}, f)
os.replace("seen.json.tmp", "seen.json")
time.sleep(60)
"""


def _wait(what, seconds=15.0):
    until = stopwatch.monotonic() + seconds
    while stopwatch.monotonic() < until:
        found = what()
        if found:
            return found
        stopwatch.sleep(0.05)
    return what()


def _parent(pid: int) -> int:
    out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout
    return int(out.strip() or 0)


def _descendants(top: int) -> set[int]:
    """照 PyCharm 的“停止”找进程的办法：从 ps 里顺着父子关系往下找。"""
    rows = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout.split("\n")
    kids: dict[int, list[int]] = {}
    for row in rows:
        if row.split():
            pid, ppid = map(int, row.split())
            kids.setdefault(ppid, []).append(pid)
    found, todo = set(), [top]
    while todo:
        for kid in kids.get(todo.pop(), []):
            if kid not in found:
                found.add(kid)
                todo.append(kid)
    return found


@pytest.mark.skipif(sys.platform == "win32", reason="盯盘程序只在 macOS 和 Linux 上跑")
def test_what_it_starts_is_no_child_of_ours_and_writes_to_the_run_log(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    (root / "scripts").mkdir()
    (root / "scripts" / "run_watch.py").write_text(STAND_IN, encoding="utf-8")
    log = root / "run.log"
    log.write_text("先前的一行\n", encoding="utf-8")
    monkeypatch.setenv("FORCE_COLOR", "1")
    SPAWN(root, log)
    seen = _wait(lambda: json.loads((root / "seen.json").read_text()) if (root / "seen.json").exists() else None)
    assert seen, log.read_text(encoding="utf-8")
    pid = seen["pid"]
    try:
        assert seen["argv"] == ["--by-panel"] and seen["cwd"] == str(root)
        assert (seen["color"], seen["forced"], seen["unbuffered"], seen["stdin_tty"]) == ("1", "", "1", False)
        assert seen["sid"] != os.getsid(0)
        assert _wait(lambda: _parent(pid) not in (0, os.getpid()) and _parent(pid))
        assert pid not in _descendants(os.getpid())
        assert log.read_text(encoding="utf-8") == "先前的一行\nstand-in up\n"
    finally:
        os.kill(pid, signal.SIGKILL)
