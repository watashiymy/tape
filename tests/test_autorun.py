import plistlib
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from quant.config import Costs, StampTaxRule
from quant.journal import pnl, schema, stop_seen, stops, store
from quant.market.breadth import COLUMNS
from quant.market.session import Calendar
from quant.market.store import MarketStore
from quant.runner import autorun, jobs, process
from tests.conftest import make_bars
from tests.test_guide import guide

THU, FRI, SAT, SUN, MON = (date(2026, 9, d) for d in (17, 18, 19, 20, 21))
COSTS = Costs(commission_rate=0.00025, commission_min=5.0, slippage=0.001,
              stamp_tax=(StampTaxRule(rate=0.0005),))


def _calendar(*holidays: date) -> Calendar:
    days = [date(2026, 9, 1) + timedelta(days=i) for i in range(40)]
    trading = frozenset(d for d in days if d.weekday() < 5 and d not in holidays)
    return Calendar(first=days[0], last=max(trading), trading=trading)


def _at(day: date, clock: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{clock}")


def _root(tmp_path: Path, name: str = "tape") -> Path:
    root = tmp_path / name
    (root / "scripts").mkdir(parents=True)
    autorun.script_path(root).touch()
    return root


def test_the_time_on_the_page_is_the_time_in_the_schedule():
    assert guide.FACTS["safe_time"] == autorun.RUN_AT.strftime("%H:%M")


def test_the_manual_names_the_switch_as_it_is_on_the_page():
    assert f"「{guide.CONSOLE_AUTO_TITLE}」" in guide.section("workflow").body


def test_the_signals_come_first_and_the_closes_last():
    assert autorun.JOB_NAMES == ("daily_signal", "market_scan", "market_breadth")
    assert set(autorun.JOB_NAMES) <= set(jobs.JOBS)


@pytest.mark.parametrize("day, clock, expected", [
    (FRI, "18:30:05", FRI),
    (FRI, "23:10:00", FRI),  # 晚上才睡醒
    (FRI, "08:40:00", THU),  # 第二天早上才睡醒
    (MON, "08:40:00", FRI),  # 隔了周末才睡醒
    (SUN, "20:00:00", FRI),
    (SAT, "18:30:05", None),
    (SUN, "18:31:00", None),
])
def test_which_day_a_launch_belongs_to(day, clock, expected):
    assert autorun.due_day(_at(day, clock), _calendar()) == expected


def test_a_holiday_on_a_weekday_is_not_a_trading_day():
    assert autorun.due_day(_at(FRI, "18:30:05"), _calendar(FRI)) is None


def test_the_calendar_must_reach_the_latest_weekday():
    until_thu = Calendar(first=date(2026, 9, 1), last=THU, trading=frozenset({THU}))
    assert autorun.calendar_is_enough(_at(THU, "18:30"), until_thu)
    assert not autorun.calendar_is_enough(_at(FRI, "18:30"), until_thu)
    assert not autorun.calendar_is_enough(_at(SUN, "18:30"), until_thu), "周五开没开市还不知道"
    assert not autorun.calendar_is_enough(_at(THU, "18:30"), None)


@pytest.mark.parametrize("day, clock, expected", [
    (FRI, "10:00", FRI), (FRI, "18:30", MON), (SAT, "09:00", MON)])
def test_next_run(day, clock, expected):
    assert autorun.next_run(_at(day, clock), _calendar()) == (expected, True)


def test_next_run_beyond_the_calendar_is_marked_as_a_guess():
    assert autorun.next_run(_at(FRI, "10:00"), None) == (FRI, False)


def test_missed_day():
    calendar, since = _calendar(), _at(THU, "09:00")
    assert autorun.missed_day(_at(FRI, "10:00"), calendar, since, None) == THU
    assert autorun.missed_day(_at(FRI, "10:00"), calendar, since, _at(THU, "18:30:01")) is None
    assert autorun.missed_day(_at(THU, "18:35"), calendar, since, None) is None, "刚到点，还没来得及启动"
    assert autorun.missed_day(_at(THU, "18:41"), calendar, since, None) == THU
    assert autorun.missed_day(_at(FRI, "10:00"), calendar, _at(THU, "20:00"), None) is None, "到点之后才打开的"
    assert autorun.missed_day(_at(FRI, "10:00"), calendar, None, None) is None


def test_a_result_newer_than_the_day_asked_for_is_enough(tmp_path):
    path = tmp_path / "output" / "signals" / f"{FRI}.csv"
    path.parent.mkdir(parents=True)
    path.touch()
    assert autorun.has_result(tmp_path, "daily_signal", THU)
    assert not autorun.has_result(tmp_path, "daily_signal", MON)


def _closes(root: Path, counted: list[date], stored: list[date]) -> MarketStore:
    data = MarketStore(root / "data" / "market")
    data.daily_dir.mkdir(parents=True)
    for d in stored:
        data.snapshot_path(d).touch()
    data.save_breadth(pd.DataFrame({c: counted if c == "date" else 0.0 for c in COLUMNS}))
    return data


@pytest.mark.parametrize("not_counted, not_stored, not_published, missing", [
    ((), (), (), 0),
    ((THU,), (), (), 1),  # 存下了，还没算进趋势宽度
    ((), (THU,), (), 1),  # 算过，存下的那份却没了
    ((THU,), (THU,), (), 1),
    ((THU,), (THU,), (THU,), 0),  # 数据源没有那天的，再跑也补不上
])
def test_which_closing_days_still_have_to_be_made_up(tmp_path, not_counted, not_stored, not_published, missing):
    calendar = _calendar()
    days = sorted(d for d in calendar.trading if d <= FRI)
    data = _closes(tmp_path, [d for d in days if d not in not_counted], [d for d in days if d not in not_stored])
    data.save_calendar(calendar.trading, calendar.trading)
    for d in not_published:
        for failed_on in (FRI, SAT):
            data.record_failure(d, failed_on=failed_on)
    assert autorun.closes(tmp_path, FRI) == autorun.Closes(FRI, missing)


def test_without_a_calendar_the_missing_closes_are_counted_in_weekdays(tmp_path):
    _closes(tmp_path, [THU], [THU])
    assert autorun.closes(tmp_path, MON) == autorun.Closes(THU, 2)


def test_turning_it_on_writes_a_plist_and_loads_it(tmp_path, fake_launchd):
    root = _root(tmp_path)
    assert autorun.status(root) == autorun.Status(False)
    autorun.enable(root)
    assert autorun.status(root) == autorun.Status(True)
    doc = plistlib.loads(autorun.plist_path().read_bytes())
    assert doc["ProgramArguments"] == [sys.executable, "-u", str(root / "scripts" / "run_after_close.py")]
    assert doc["WorkingDirectory"] == str(root)
    assert doc["StartCalendarInterval"] == {"Hour": 18, "Minute": 30}
    assert Path(doc["StandardOutPath"]).is_absolute() and Path(doc["StandardOutPath"]).parent.is_dir()
    assert "RunAtLoad" not in doc, "打开开关的那一刻不该马上开跑"
    assert (fake_launchd / "loaded").exists()


@pytest.mark.skipif(shutil.which("plutil") is None, reason="只有 macOS 有 plutil")
def test_the_plist_passes_the_system_check(tmp_path, fake_launchd):
    autorun.enable(_root(tmp_path, "带 空格 & 符号"))
    done = subprocess.run(["plutil", "-lint", autorun.plist_path()], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout


def test_turning_it_off_unloads_and_deletes(tmp_path, fake_launchd):
    root = _root(tmp_path)
    autorun.enable(root)
    autorun.disable(root)
    assert not autorun.plist_path().exists() and not (fake_launchd / "loaded").exists()
    assert autorun.status(root) == autorun.Status(False)
    autorun.disable(root)


def test_turning_it_on_twice_reloads_instead_of_failing(tmp_path, fake_launchd):
    root = _root(tmp_path)
    autorun.enable(root)
    autorun.enable(root)
    assert [line.split()[0] for line in (fake_launchd / "calls").read_text().splitlines()].count("bootout") == 1
    assert autorun.status(root).on


def test_a_refused_load_leaves_nothing_behind(tmp_path, fake_launchd):
    root = _root(tmp_path)
    (fake_launchd / "refuse").touch()
    with pytest.raises(RuntimeError, match="Bootstrap failed: 5"):
        autorun.enable(root)
    assert not autorun.plist_path().exists()
    assert autorun.status(root) == autorun.Status(False)


def _rewrite(**changes) -> None:
    path = autorun.plist_path()
    path.write_bytes(plistlib.dumps(plistlib.loads(path.read_bytes()) | changes))


def test_each_way_it_can_break_is_told_apart(tmp_path, fake_launchd):
    root = _root(tmp_path)

    def problem() -> str:
        found = autorun.status(root)
        assert not found.on
        return found.problem

    autorun.enable(root)
    autorun.plist_path().unlink()
    assert problem() == autorun.MISSING

    autorun.enable(root)
    autorun.plist_path().write_text("坏的")
    assert problem() == autorun.UNREADABLE

    autorun.enable(root)
    _rewrite(StartCalendarInterval={"Hour": 3, "Minute": 0})
    assert problem() == autorun.CHANGED

    autorun.enable(root)
    script = str(autorun.script_path(root))
    _rewrite(ProgramArguments=[str(tmp_path / "gone" / "python"), "-u", script])
    assert problem() == autorun.NO_PYTHON

    autorun.enable(root)
    (fake_launchd / "loaded").unlink()
    assert problem() == autorun.NOT_LOADED

    autorun.enable(root)
    assert autorun.status(root).on, "重新打开就该恢复"


def test_a_moved_project_and_another_copy_are_told_apart(tmp_path, fake_launchd):
    old = _root(tmp_path, "old")
    autorun.enable(old)
    copy = _root(tmp_path, "copy")
    assert autorun.status(copy) == autorun.Status(False, autorun.ELSEWHERE, str(old))
    old.rename(tmp_path / "new")
    assert autorun.status(tmp_path / "new") == autorun.Status(False, autorun.MOVED, str(old))
    autorun.enable(tmp_path / "new")
    assert autorun.status(tmp_path / "new").on


def test_every_problem_has_a_sentence_that_says_what_to_do():
    keys = {autorun.MISSING, autorun.UNREADABLE, autorun.MOVED, autorun.ELSEWHERE,
            autorun.NO_PYTHON, autorun.CHANGED, autorun.NOT_LOADED}
    assert set(guide.CONSOLE_AUTO_PROBLEMS) == keys
    assert all("打开" in text for text in guide.CONSOLE_AUTO_PROBLEMS.values())


def _signals(root: Path, day: date, *actions: str) -> None:
    path = root / "output" / "signals" / f"{day}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [f"{day},600036,ma_cross,{a},10.0" for a in actions]
    path.write_text("\n".join(["date,symbol,strategy,action,close", *rows]) + "\n")


def _hold(root: Path, symbol: str, name: str, *closes: float, until: date = FRI,
          stop: float | None = 70.0) -> None:
    row = dict(date=date(2026, 9, 14), symbol=symbol, name=name, kind="buy", shares=100.0,
               price=75.0, source="discretionary", stop_plan=stop)
    store.append_trade(schema.apply_defaults(row, costs=COSTS), root / store.TRADES_PATH)
    cache = root / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    days = pd.bdate_range(end=until, periods=len(closes))
    make_bars([{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1000, "amount": 1e7}
               for d, c in zip(days, closes)]).to_parquet(cache / f"{symbol}.parquet")


def test_looking_for_news(tmp_path):
    _signals(tmp_path, FRI, "BUY", "SELL", "SELL")
    _hold(tmp_path, "000333", "美的集团", 75.0, 69.0)
    _hold(tmp_path, "600519", "贵州茅台", 75.0, 71.0)
    _hold(tmp_path, "600036", "招商银行", 75.0, 60.0, until=THU)
    _hold(tmp_path, "000651", "格力电器", 75.0, 60.0, stop=None)
    assert autorun.look(tmp_path, FRI) == autorun.Found(("美的集团",), ("招商银行",), 1, 2)


def test_an_acknowledged_breach_is_no_longer_news_until_something_changes(tmp_path):
    _signals(tmp_path, FRI)
    _hold(tmp_path, "000333", "美的集团", 75.0, 69.0)
    _hold(tmp_path, "600519", "贵州茅台", 75.0, 69.0)
    (position, _) = pnl.compute_pnl(store.load_trades(tmp_path / store.TRADES_PATH)).positions
    bars = pd.read_parquet(tmp_path / "data" / "cache" / "000333.parquet")
    stop_seen.remember("000333", stops.situation(position, bars), tmp_path / stop_seen.SEEN_PATH)
    assert autorun.look(tmp_path, FRI).breached == ("贵州茅台",)
    _hold(tmp_path, "000333", "美的集团", 75.0, 69.0)
    assert autorun.look(tmp_path, FRI).breached == ("美的集团", "贵州茅台"), "又买了一笔"


def test_prices_after_the_day_in_question_do_not_count(tmp_path):
    _signals(tmp_path, THU)
    _hold(tmp_path, "000333", "美的集团", 75.0, 74.0, 60.0)
    assert autorun.look(tmp_path, THU) == autorun.Found()


def test_an_unreadable_ledger_is_news(tmp_path):
    _signals(tmp_path, FRI)
    path = tmp_path / store.TRADES_PATH
    path.parent.mkdir()
    path.write_text("不是账本\n1\n")
    found = autorun.look(tmp_path, FRI)
    assert found.ledger_unreadable and "读不出来" in autorun.message(found, [])


SCAN_DOWN = autorun.Failure("market_scan", "连不上数据源。")
SIGNAL_DOWN = autorun.Failure("daily_signal", "连不上数据源。")
CLOSES_DOWN = autorun.Failure("market_breadth", "连不上数据源。")


@pytest.mark.parametrize("found, failures, expected", [
    (autorun.Found(), [], ""),
    (autorun.Found(("美的集团",)), [], "美的集团收盘跌破计划止损价。"),
    (autorun.Found(("甲", "乙", "丙"), (), 2, 1), [],
     "甲、乙等 3 只持仓收盘跌破计划止损价，信号池新出现 2 条买入信号、1 条卖出信号。"),
    (autorun.Found(), [SIGNAL_DOWN, SCAN_DOWN], "信号跟踪和全市场扫描没跑成：连不上数据源。"),
    (autorun.Found(), [SIGNAL_DOWN, SCAN_DOWN, CLOSES_DOWN], "信号跟踪、全市场扫描和收盘数据没跑成：连不上数据源。"),
    (autorun.Found(sells=1), [SCAN_DOWN],
     "信号池新出现 1 条卖出信号。另外，全市场扫描没跑成，原因见任务控制台。"),
    (autorun.Found(unchecked=("甲",)), [], "1 只持仓的收盘价没更新，没法核对计划止损价。"),
])
def test_message(found, failures, expected):
    assert autorun.message(found, failures) == expected


def test_the_notification_text_is_passed_as_data_not_code(tmp_path, monkeypatch):
    command = tmp_path / "osascript"
    command.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/said"\n')
    command.chmod(0o755)
    monkeypatch.setenv("TAPE_OSASCRIPT", str(command))
    text = '他说「"quoted"」 & do shell script'
    autorun.notify("标题", text)
    said = (tmp_path / "said").read_text().splitlines()
    assert said[-2:] == [text, "标题"]
    assert text not in "\n".join(said[:-2])


def test_the_record_survives_a_round_trip_and_a_broken_file(tmp_path):
    run = autorun.Run(day="2026-09-18", started_at="2026-09-18T18:30:00", status=process.FAILED,
                      failures=(SCAN_DOWN,), breached=1)
    autorun.save_record(tmp_path, _at(FRI, "18:30:00"), run)
    assert autorun.load_record(tmp_path) == autorun.Record(_at(FRI, "18:30:00"), run)
    (tmp_path / autorun.STATE_DIR / "last.json").write_text('{"checked_at": 1}')
    assert autorun.load_record(tmp_path) == autorun.Record()
