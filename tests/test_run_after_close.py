import dataclasses
import importlib.util
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from quant.data.baostock_provider import SourceUnavailable
from quant.journal import store
from quant.market.breadth import COLUMNS
from quant.market.store import MarketStore
from quant.runner import autorun, jobs, process
from tests.test_autorun import FRI, SAT, THU, _hold

_SPEC = importlib.util.spec_from_file_location(
    "run_after_close", Path(__file__).resolve().parent.parent / "scripts" / "run_after_close.py")
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)

FAKE_JOB = '''
import sys
from pathlib import Path
name, args = Path(__file__).stem, sys.argv[1:]
day = args[args.index("--date") + 1]
with open("ran.log", "a") as f:
    f.write(" ".join([name, *args]) + "\\n")
if Path(name + ".broken").exists():
    print("全部标的数据均未更新到 " + day + "，稍后再试（最新: []）")
    sys.exit(1)
out = Path("output/signals" if name == "daily_signal" else "output/scan")
out.mkdir(parents=True, exist_ok=True)
tag = "_limit" + args[args.index("--limit") + 1] if "--limit" in args else ""
(out / (day + tag + ".csv")).write_text(
    "date,symbol,strategy,action,close\\n" + Path("signals.txt").read_text())
print("已保存: x")
'''
FAKE_CLOSES = '''
import shutil, sys
from pathlib import Path
with open("ran.log", "a") as f:
    f.write(" ".join(["market_breadth", *sys.argv[1:]]) + "\\n")
if Path("market_breadth.broken").exists():
    print("补数失败：数据源会话失效，重新登录后仍然失败；已存的日子保留，稍后再试")
    sys.exit(3)
Path("data/market/daily").mkdir(exist_ok=True)
for day in Path("published.txt").read_text().split():
    Path(f"data/market/daily/{day}.parquet").touch()
shutil.copy("published.parquet", "data/market/breadth.parquet")
print("全部完成: 已补到")
'''


def _publish(root: Path, upto: date) -> None:
    calendar = MarketStore(root / "data" / "market").load_calendar()
    days = sorted(d for d in calendar.trading if d <= upto)
    (root / "published.txt").write_text(" ".join(map(str, days)))
    pd.DataFrame({c: days if c == "date" else 0.0 for c in COLUMNS}).to_parquet(root / "published.parquet")


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "signals.txt").write_text("")
    for name in autorun.JOB_NAMES:
        path = tmp_path / f"{name}.py"
        path.write_text(FAKE_CLOSES if name == "market_breadth" else FAKE_JOB, encoding="utf-8")
        monkeypatch.setitem(jobs.JOBS, name, dataclasses.replace(jobs.JOBS[name], script=str(path)))
    days = [date(2026, 9, 1) + timedelta(days=i) for i in range(40)]
    MarketStore(tmp_path / "data" / "market").save_calendar(days, [d for d in days if d.weekday() < 5])
    _publish(tmp_path, FRI)
    monkeypatch.setattr(script, "keep_awake", lambda: None)
    monkeypatch.setattr(script, "POLL_S", 0.01)
    # 等错了对象会一直等下去，五秒还等不到就算失败，别把整套测试挂住。
    monkeypatch.setattr(script, "WAIT_MAX_S", 5.0)
    return tmp_path


@pytest.fixture
def notes(monkeypatch) -> list[tuple[str, str]]:
    out = []
    monkeypatch.setattr(autorun, "notify", lambda title, text: out.append((title, text)))
    return out


def _run(root: Path, day: date = FRI, clock: str = "18:30:05", **kwargs):
    return script.run(root, now=lambda: datetime.fromisoformat(f"{day}T{clock}"), **kwargs)


def _ran(root: Path) -> list[str]:
    path = root / "ran.log"
    return path.read_text().splitlines() if path.exists() else []


def test_the_jobs_run_in_order_and_a_quiet_day_says_nothing(root, notes):
    done = _run(root)
    assert _ran(root) == ["daily_signal --date 2026-09-18", "market_scan --date 2026-09-18", "market_breadth"]
    assert done.status == process.SUCCESS and notes == []
    assert autorun.load_record(root).run == done
    for name in autorun.JOB_NAMES:
        assert process.read_state(name, root / "output" / "runs").status == process.SUCCESS, "面板上要看得到"


def test_running_again_the_same_day_does_nothing(root, notes):
    (root / "signals.txt").write_text("2026-09-18,600036,ma_cross,SELL,10\n")
    first = _run(root)
    assert notes == [("TAPE 9 月 18 日收盘", "信号池新出现 1 条卖出信号。")]
    assert _run(root, clock="20:00:00") is None
    assert len(_ran(root)) == 3 and len(notes) == 1
    record = autorun.load_record(root)
    assert record.run == first and record.checked_at.hour == 20


def test_only_the_missing_job_runs(root, notes):
    (root / "output" / "signals").mkdir(parents=True)
    (root / "output" / "signals" / "2026-09-18.csv").write_text("date,symbol,strategy,action,close\n")
    assert _run(root).status == process.SUCCESS
    assert _ran(root) == ["market_scan --date 2026-09-18", "market_breadth"]


def test_a_trial_scan_does_not_count_as_the_real_one(root, notes):
    _run(root, limit=300)
    assert _ran(root)[1] == "market_scan --limit 300 --date 2026-09-18"
    assert _run(root, limit=300) is None
    _run(root)
    assert _ran(root)[-1] == "market_scan --date 2026-09-18"


def test_not_a_trading_day(root, notes):
    assert _run(root, SAT) is None
    assert _ran(root) == [] and notes == []
    assert autorun.load_record(root).checked_at.date() == SAT


def test_waking_up_after_the_weekend_makes_up_for_friday(root, notes):
    assert _run(root, date(2026, 9, 21), "08:40:00").day == "2026-09-18"
    assert _ran(root)[0] == "daily_signal --date 2026-09-18"


def _occupy(root: Path, seconds: float) -> None:
    process.start("backtest", [sys.executable, "-c", f"import time; time.sleep({seconds})"],
                  root / "output" / "runs")


def test_it_waits_for_the_job_that_is_already_running(root, notes, capsys):
    _occupy(root, 0.6)
    assert _run(root).status == process.SUCCESS
    assert "「回测」正在运行，等它结束" in capsys.readouterr().out
    assert len(_ran(root)) == 3


def test_it_gives_up_waiting_and_says_why(root, notes, monkeypatch):
    monkeypatch.setattr(script, "WAIT_MAX_S", 0.05)
    _occupy(root, 30)
    try:
        done = _run(root)
    finally:
        process.stop(process.read_state("backtest", root / "output" / "runs"), root / "output" / "runs")
    assert done.status == process.FAILED and _ran(root) == []
    assert len(notes) == 1
    assert notes[0][1].startswith("信号跟踪、全市场扫描和收盘数据没跑成：「回测」一直在运行"), notes


def test_one_job_failing_does_not_stop_the_others(root, notes):
    (root / "daily_signal.broken").touch()
    done = _run(root)
    assert [f.job for f in done.failures] == ["daily_signal"] and len(_ran(root)) == 3
    assert len(notes) == 1
    assert notes[0][1].startswith("信号跟踪没跑成：2026-09-18 的数据还没发布"), notes


def test_news_and_a_failure_still_make_one_notification(root, notes):
    (root / "signals.txt").write_text("2026-09-18,600036,ma_cross,BUY,10\n")
    (root / "market_scan.broken").touch()
    _run(root)
    assert [text for _, text in notes] == [
        "信号池新出现 1 条买入信号。另外，全市场扫描没跑成，原因见任务控制台。"]


def test_holdings_never_reach_the_record(root, notes):
    _hold(root, "000333", "美的集团", 75.0, 69.0)
    assert _run(root).breached == 1
    assert "美的集团" in notes[0][1]
    saved = (root / autorun.STATE_DIR / "last.json").read_text(encoding="utf-8")
    assert "美的集团" not in saved and "000333" not in saved


def test_a_job_stopped_by_hand_ends_the_whole_run_quietly(root, notes, monkeypatch):
    real = process.read_state

    def stopped(name, runs_dir):
        state = real(name, runs_dir)
        return state and dataclasses.replace(state, status=process.STOPPED)
    monkeypatch.setattr(process, "read_state", stopped)
    assert _run(root).status == process.STOPPED
    assert notes == [] and autorun.load_record(root).run.status == process.STOPPED
    assert not (root / "output" / "runs" / "market_scan.json").exists(), "后面的也不跑了"


def test_a_job_that_never_ends_is_let_go(root, notes, monkeypatch):
    monkeypatch.setattr(script, "JOB_MAX_S", 0.0)
    monkeypatch.setattr(script, "WAIT_MAX_S", 5.0)
    (root / "daily_signal.py").write_text("import time; time.sleep(1)")
    assert "可能卡住了" in _run(root).failures[0].why


def test_a_failed_notification_does_not_lose_the_result(root, monkeypatch, capsys):
    (root / "signals.txt").write_text("2026-09-18,600036,ma_cross,BUY,10\n")
    assert _run(root).status == process.SUCCESS
    assert "通知没有发出去" in capsys.readouterr().out


class _Provider:
    down = False

    def __enter__(self):
        if self.down:
            raise SourceUnavailable("10002007", "网络接收错误")
        return self

    def __exit__(self, *exc):
        pass

    def get_trade_calendar(self, start, end):
        return [FRI - timedelta(days=1)]


def test_without_a_calendar_it_asks_the_source(root, notes, monkeypatch):
    (root / "data" / "market" / "calendar.parquet").unlink()
    monkeypatch.setattr(script, "BaostockProvider", _Provider)
    assert _run(root) is None, "数据源说周五休市"
    monkeypatch.setattr(_Provider, "down", True)
    assert _run(root).status == process.FAILED
    assert notes[0][1].startswith("信号跟踪、全市场扫描和收盘数据没跑成：连不上数据源"), notes


def test_a_job_that_ends_well_without_the_day_is_not_done(root, notes):
    """收盘数据那一天还没发布时，任务自己是正常结束的。"""
    _publish(root, THU)
    done = _run(root)
    assert [f.job for f in done.failures] == ["market_breadth"]
    assert "2026-09-18 的数据还没发布" in done.failures[0].why


def test_closes_left_uncounted_by_a_stop_are_picked_up_again(root, notes):
    _run(root)
    table = root / "data" / "market" / "breadth.parquet"
    pd.read_parquet(table).iloc[:-1].to_parquet(table)
    assert autorun.todo(root, FRI) == ("market_breadth",), "那天的数据存下了，但还没算进趋势宽度"
    assert _run(root).status == process.SUCCESS and _ran(root)[3:] == ["market_breadth"]


def test_a_stock_added_later_gets_the_signals_run_once_more_and_only_once(root):
    _run(root, manual=True)
    _hold(root, "000333", "某某股份", 75.0, 74.0, until=THU)
    # 开始的时刻只记到秒，这里不等那一秒。
    os.utime(root / store.TRADES_PATH, (time.time() + 5,) * 2)
    os.utime(root / "output" / "runs" / "daily_signal.json")
    assert _run(root, manual=True).status == process.SUCCESS
    assert _ran(root)[3:] == ["daily_signal --date 2026-09-18"]
    os.utime(root / store.TRADES_PATH, (time.time() - 60,) * 2)
    assert _run(root, manual=True) is None, "假的数据源没有它的行情，不能一直提"


def test_a_stock_added_during_the_run_does_not_turn_it_into_a_failure(root, monkeypatch):
    monkeypatch.setattr(autorun, "newcomers", lambda *_: frozenset({"000333"}))
    assert _run(root, manual=True).status == process.SUCCESS


@pytest.mark.parametrize("clock, day", [("17:29:59", THU), ("17:30:00", FRI)])
def test_updating_by_hand_goes_for_the_latest_day_that_should_be_out(root, clock, day):
    _publish(root, day)
    assert _run(root, clock=clock, manual=True).day == str(day)
    assert _ran(root)[0] == f"daily_signal --date {day}"


def test_updating_by_hand_never_notifies_and_keeps_its_own_record(root, notes):
    (root / "signals.txt").write_text("2026-09-18,600036,ma_cross,BUY,10\n")
    (root / "market_scan.broken").touch()
    done = _run(root, manual=True)
    assert [f.job for f in done.failures] == ["market_scan"] and notes == []
    assert autorun.load_record(root, autorun.MANUAL).run == done
    assert autorun.load_record(root) == autorun.Record(), "记到自动跑名下的话，哪天到点没启动就看不出来了"


def test_a_weekend_update_makes_up_for_friday(root):
    assert _run(root, SAT, "10:00:00", manual=True).day == "2026-09-18"
    assert _run(root, SAT, "11:00:00", manual=True) is None


@pytest.fixture
def taken(root):
    """已经有一串在跑。"""
    turn = process.take_turn(root / "output" / "runs")
    turn.mark("market_scan", 2, 3)
    yield turn


def test_a_second_update_by_hand_leaves_the_first_alone(root, taken):
    assert _run(root, manual=True) is None
    assert _ran(root) == [] and not (root / autorun.STATE_DIR / autorun.MANUAL).exists()
    taken.close()
    assert _run(root, manual=True).status == process.SUCCESS


def test_the_scheduled_run_waits_for_the_one_started_by_hand(root, notes, taken):
    threading.Timer(0.3, taken.close).start()
    assert _run(root).status == process.SUCCESS and len(_ran(root)) == 3


@pytest.mark.parametrize("finished, runs", [("18:31:00", False), ("18:20:00", True)])
def test_a_stop_by_hand_while_waiting_also_stops_the_scheduled_run(root, notes, finished, runs):
    stopped = autorun.Run(day=str(FRI), started_at=f"{FRI}T18:00:00", status=process.STOPPED,
                          finished_at=f"{FRI}T{finished}")
    autorun.save_record(root, datetime.fromisoformat(stopped.started_at), stopped, autorun.MANUAL)
    assert (_run(root) is not None) is runs
    assert bool(_ran(root)) is runs and notes == []


def test_where_the_update_stands_is_readable_while_it_runs(root, monkeypatch):
    seen = []
    real = script.run_job

    def watched(root_, name, day, limit):
        seen.append(process.running_chain(root / "output" / "runs"))
        return real(root_, name, day, limit)
    monkeypatch.setattr(script, "run_job", watched)
    (root / "output" / "signals").mkdir(parents=True)
    (root / "output" / "signals" / "2026-09-18.csv").write_text("date,symbol,strategy,action,close\n")
    _run(root, manual=True)
    assert [(c.job, c.step, c.total) for c in seen] == [("market_scan", 1, 2), ("market_breadth", 2, 2)]
    assert process.running_chain(root / "output" / "runs") is None
