import importlib.util
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd
import pytest

from quant.data.baostock_provider import BaostockError, SnapshotInvalid
from quant.market import store as mstore

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "run_market_breadth.py"
SRC = SCRIPT.read_text("utf-8")


def _load():
    spec = importlib.util.spec_from_file_location("run_market_breadth", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_market_breadth"] = mod
    spec.loader.exec_module(mod)
    return mod


def _cal(today: date):
    days = [today - timedelta(days=500) + timedelta(days=i) for i in range(561)]
    return days, frozenset(d for d in days if d.weekday() < 5)


def _snap(n=5):
    return pd.DataFrame({"code": [f"sh.60000{i}" for i in range(n)], "close": [1.0] * n,
                         "preclose": [1.0] * n, "tradestatus": [1] * n, "isST": [0] * n})


class FakeProvider:
    def __init__(self, days, trading, missing=(), invalid=(), partial=(), session_fail_on=None,
                 always_session_fail=False):
        self.days, self.trading = days, trading
        self.missing, self.invalid, self.partial = set(missing), set(invalid), set(partial)
        self.session_fail_on, self.always_session_fail = session_fail_on, always_session_fail
        self.calls, self.logins = [], 0

    def __enter__(self):
        self.logins += 1
        return self

    def __exit__(self, *a):
        return False

    def get_trade_calendar(self, start, end):
        return [d for d in self.trading if start <= d <= end]

    def get_market_snapshot(self, day):
        self.calls.append(day)
        if day == self.session_fail_on and (self.always_session_fail or self.calls.count(day) == 1):
            raise BaostockError("10001001", "用户未登录")
        if day in self.invalid:
            raise SnapshotInvalid(f"{day} bad")
        if day in self.missing:
            return pd.DataFrame(columns=mstore.SNAPSHOT_COLUMNS)
        if day in self.partial:
            return _snap(3)
        return _snap()


TODAY = date(2026, 9, 24)
BAD_DAY = date(2026, 9, 3)


def _run(tmp_path, provider, now_t=time(19, 0), today=TODAY, window=30):
    mod = _load()
    mod.WINDOW_TRADING_DAYS = window
    ms = mstore.MarketStore(tmp_path / "data" / "market")
    lines = []
    code = mod.run(lambda: provider, ms, today=today, now_t=now_t, log=lines.append)
    return code, "\n".join(lines), ms


def test_first_run_backfills_newest_first_and_recomputes_every_five_days(tmp_path):
    days, trading = _cal(TODAY)
    prov = FakeProvider(days, trading)
    code, log, ms = _run(tmp_path, prov, window=310)
    assert code == 0 and "全部完成: " in log
    assert prov.calls[0] > prov.calls[-1], "从新往旧"
    assert prov.calls[0] == TODAY, "19:00 已过就绪时刻，窗口末端是今天"
    assert len(ms.snapshot_dates()) == 310
    assert ms.load_breadth() is not None
    assert log.count("指标表已重算") >= 310 // 5


def test_before_ready_time_the_window_ends_yesterday(tmp_path):
    days, trading = _cal(TODAY)
    prov = FakeProvider(days, trading)
    _run(tmp_path, prov, now_t=time(16, 0))
    assert TODAY not in prov.calls and max(prov.calls) == date(2026, 9, 23)


def test_today_not_published_is_skipped_and_still_a_success(tmp_path):
    days, trading = _cal(TODAY)
    prov = FakeProvider(days, trading, missing={TODAY})
    code, log, ms = _run(tmp_path, prov)
    assert code == 0
    assert re.search(r"^\[1/\d+\] 2026-09-24 跳过：", log, re.M)
    assert "2026-09-24 的收盘数据还没发布" in log and "全部完成: " in log
    assert len(ms.snapshot_dates()) == 29 and TODAY not in ms.snapshot_dates()
    table = ms.load_breadth()
    assert len(table) == 29
    assert pd.Timestamp(table["date"].iloc[-1]).date() == date(2026, 9, 23)


def test_past_day_zero_rows_is_recorded_and_run_fails_but_continues(tmp_path):
    days, trading = _cal(TODAY)
    bad = BAD_DAY
    prov = FakeProvider(days, trading, missing={bad})
    code, log, ms = _run(tmp_path, prov)
    assert code != 0 and "补数失败：" in log and "全部完成" not in log
    assert prov.calls.count(bad) == 2, "重试 1 次"
    assert min(prov.calls) < bad, "记下之后继续往旧补"
    assert ms.permanent_gaps() == set() and bad.isoformat() in ms.gaps_path.read_text()
    assert ms.load_breadth() is not None, "失败也重算"


def test_second_failure_on_another_day_makes_it_permanent_and_stops_retrying(tmp_path):
    days, trading = _cal(TODAY)
    bad = BAD_DAY
    _run(tmp_path, FakeProvider(days, trading, missing={bad}))
    prov2 = FakeProvider(days, trading, missing={bad})
    code, log, ms = _run(tmp_path, prov2, today=TODAY + timedelta(days=1))
    assert ms.permanent_gaps() == {bad} and code != 0
    prov3 = FakeProvider(days, trading, missing={bad})
    code3, log3, _ = _run(tmp_path, prov3, today=TODAY + timedelta(days=4))
    assert bad not in prov3.calls and code3 == 0, "永久缺口不再重试、不再让任务失败"


def test_session_error_relogs_in_and_retries(tmp_path):
    days, trading = _cal(TODAY)
    prov = FakeProvider(days, trading, session_fail_on=date(2026, 9, 22))
    code, log, ms = _run(tmp_path, prov)
    assert code == 0 and prov.logins >= 2 and date(2026, 9, 22) in ms.snapshot_dates()


def test_session_error_exhausted_stops_without_recording_a_gap(tmp_path):
    days, trading = _cal(TODAY)
    bad = date(2026, 9, 22)
    prov = FakeProvider(days, trading, session_fail_on=bad, always_session_fail=True)
    code, log, ms = _run(tmp_path, prov)
    assert code != 0 and "会话" in log and "全部完成" not in log
    assert not ms.gaps_path.exists() or "2026-09-22" not in ms.gaps_path.read_text()
    assert min(prov.calls) == bad, "停止补数：没有再往旧请求"
    assert ms.load_breadth() is not None, "已存的日子照样重算"


def test_partial_snapshot_is_rejected_by_the_98_percent_rule(tmp_path):
    days, trading = _cal(TODAY)
    # 98% 的规则比的是相邻那天已存的快照，得先放一份进去，否则规则不生效。
    mstore.MarketStore(tmp_path / "data" / "market").save_snapshot(date(2026, 9, 23), _snap())
    prov = FakeProvider(days, trading, partial={TODAY})
    code, log, ms = _run(tmp_path, prov)
    assert code == 0 and TODAY not in ms.snapshot_dates()
    assert re.search(r"2026-09-24 跳过：.*98%", log)


def test_window_can_be_shrunk_for_fast_tests(tmp_path):
    days, trading = _cal(TODAY)
    code, _, ms = _run(tmp_path, FakeProvider(days, trading))
    assert code == 0 and len(ms.snapshot_dates()) == 30


def test_incremental_run_only_fetches_the_gap(tmp_path):
    days, trading = _cal(TODAY)
    _run(tmp_path, FakeProvider(days, trading))
    prov = FakeProvider(days, trading)
    # 16:00 还没到就绪时刻，窗口仍止于 9-24，一天都不用补。
    code, log, _ = _run(tmp_path, prov, today=date(2026, 9, 25), now_t=time(16, 0))
    assert prov.calls == [] and "待补 0 天" in log and code == 0


def test_retention_runs_even_when_fetching_failed(tmp_path):
    days, trading = _cal(TODAY)
    ms = mstore.MarketStore(tmp_path / "data" / "market")
    ms.save_snapshot(date(2025, 1, 6), _snap())
    prov = FakeProvider(days, trading, missing={BAD_DAY})
    code, _, ms = _run(tmp_path, prov)
    assert code != 0 and date(2025, 1, 6) not in ms.snapshot_dates()


def test_incomplete_calendar_aborts_without_deleting(tmp_path):
    days, trading = _cal(TODAY)
    # 20 个自然日约 15 个交易日，不够窗口要的 30 个。
    short = [d for d in days if d >= TODAY - timedelta(days=20)]
    ms = mstore.MarketStore(tmp_path / "data" / "market")
    ms.save_snapshot(date(2025, 1, 6), _snap())
    prov = FakeProvider(short, frozenset(d for d in short if d.weekday() < 5))
    code, log, ms = _run(tmp_path, prov)
    assert code != 0 and "日历" in log and date(2025, 1, 6) in ms.snapshot_dates()


def test_script_never_prints_the_saved_marker_anywhere():
    assert "已保存:" not in SRC, "process.DONE_MARKERS 用子串匹配，这个前缀会把失败判成成功"


def test_tmp_files_are_cleaned_at_start(tmp_path):
    ms = mstore.MarketStore(tmp_path / "data" / "market")
    ms.daily_dir.mkdir(parents=True)
    (ms.daily_dir / "x.parquet.tmp").write_text("x")
    (ms.root / "breadth.parquet.y.tmp").write_text("x")
    days, trading = _cal(TODAY)
    _run(tmp_path, FakeProvider(days, trading))
    assert not list(ms.root.glob("*.tmp")) and not list(ms.daily_dir.glob("*.tmp"))
