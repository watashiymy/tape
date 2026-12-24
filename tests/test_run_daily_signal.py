import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "run_daily_signal", Path(__file__).resolve().parent.parent / "scripts" / "run_daily_signal.py")
run_daily_signal = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(run_daily_signal)


def test_empty_strategy_config_aborts():
    with pytest.raises(SystemExit) as e:
        run_daily_signal.require_strategies({})
    assert "strategies" in str(e.value)


def test_valid_strategy_config_builds_strategies():
    got = run_daily_signal.require_strategies(
        {"ma_cross": {"fast": 20, "slow": 60}})
    assert [s.name for s in got] == ["ma_cross"]


import pandas as pd
from datetime import date

from tests.conftest import make_bars


def _bars(*days: str) -> pd.DataFrame:
    return make_bars([{"date": d, "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.5,
                       "volume": 1000, "amount": 1e7} for d in days])


def test_latest_data_day_takes_the_max_so_one_suspended_stock_cannot_drag_everyone_back():
    bars = {"A": _bars("2026-09-01", "2026-09-02", "2026-09-03"),
            "B": _bars("2026-09-01"),
            "C": _bars("2026-09-01", "2026-09-02", "2026-09-03")}
    assert run_daily_signal.latest_data_day(bars) == date(2026, 9, 3)


def test_latest_data_day_refuses_an_empty_pool():
    with pytest.raises(ValueError):
        run_daily_signal.latest_data_day({})


def test_split_by_day_truncates_to_the_base_day():
    bars = {"A": _bars("2026-09-01", "2026-09-02", "2026-09-03")}
    usable, stale = run_daily_signal.split_by_day(bars, date(2026, 9, 2))
    assert stale == {}
    assert usable["A"].index.max().date() == date(2026, 9, 2), "没截到基准日"
    assert len(usable["A"]) == 2


def test_split_by_day_marks_symbols_without_that_day_as_stale():
    bars = {"A": _bars("2026-09-01", "2026-09-02"),
            "B": _bars("2026-09-01")}
    usable, stale = run_daily_signal.split_by_day(bars, date(2026, 9, 2))
    assert list(usable) == ["A"]
    assert stale == {"B": date(2026, 9, 1)}


def test_split_by_day_reports_everything_stale_when_nobody_has_the_requested_day():
    bars = {"A": _bars("2026-09-01"), "B": _bars("2026-09-01")}
    usable, stale = run_daily_signal.split_by_day(bars, date(2026, 9, 4))
    assert usable == {} and set(stale) == {"A", "B"}
    src = Path(run_daily_signal.__file__).read_text(encoding="utf-8")
    assert "全部标的数据均未更新到 {base}，" in src, \
        "「数据未就绪」那句的前缀变了——runner/progress.py 的 _STALE 正则会认不出来"


def test_the_script_accepts_a_date_flag_and_does_not_hardcode_today():
    src = Path(run_daily_signal.__file__).read_text(encoding="utf-8")
    assert '"--date"' in src
    assert "latest_data_day(bars)" in src, "缺省基准日必须从数据里取，不是从日历里取"
    assert "baseday.require_trading_day" in src, "指定了 --date 就得先验它是交易日"
