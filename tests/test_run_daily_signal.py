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

from quant.config import load_settings
from quant.data.cache import BarCache
from quant.journal import schema, store
from quant.market.store import MarketStore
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


CFG = """
universe: ["600519"]
benchmark: "000300"
backtest: {start: "2024-01-01", capital: 1000000}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax: [{rate: 0.0005}]
  slippage: 0.001
strategies: {ma_cross: {fast: 1, slow: 2}}
"""


class FakeProvider:
    """每只都是最后一天刚涨起来：算进去的话一定会报一条买入。"""
    failing: tuple[str, ...] = ()
    calendar_ok = True

    def __init__(self):
        self.fetched = []
        type(self).last = self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_trade_calendar(self, start, end):
        if not self.calendar_ok and (end - start).days > 60:
            return []
        return [d.date() for d in pd.bdate_range(start, end)]

    def get_daily_bars(self, symbol, start, end):
        self.fetched.append(symbol)
        if symbol in self.failing:
            raise RuntimeError("连接断了")
        days = pd.bdate_range(start, end)
        return make_bars([{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1000,
                           "amount": 1e7}
                          for d, c in zip(days, [10.0] * (len(days) - 1) + [10.5])])


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.yaml").write_text(CFG, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["run_daily_signal.py"])
    monkeypatch.setattr(run_daily_signal, "BaostockProvider", type("Fake", (FakeProvider,), {}))
    return tmp_path


def _trade(symbol: str, kind: str, day: str, shares: float = 100) -> None:
    costs = load_settings("config/settings.yaml").costs
    store.append_trade(schema.apply_defaults(
        {"symbol": symbol, "kind": kind, "date": date.fromisoformat(day), "shares": shares,
         "price": 10.0, "source": "discretionary"}, costs=costs))


def _signals(tmp_path: Path) -> list[int]:
    [path] = (tmp_path / "output" / "signals").glob("*.csv")
    return list(pd.read_csv(path)["symbol"])


def test_holdings_outside_the_pool_get_new_prices_but_no_signals(workdir, capsys):
    _trade("600036", "buy", "2026-09-01")
    _trade("600519", "buy", "2026-09-01")
    _trade("000333", "buy", "2026-09-01")
    _trade("000333", "sell", "2026-09-02")
    _trade("000651", "buy", "2026-09-01")
    _trade("000651", "sell", "2026-09-02", shares=200)  # 卖多了，会留下一行 0 股的持仓
    run_daily_signal.main()

    fetched = run_daily_signal.BaostockProvider.last.fetched
    assert fetched == ["600519", "600036"], "池里的不用再取一次，卖光的不用取"
    assert BarCache("data/cache").load("600036") is not None
    assert BarCache("data/cache").load_meta("600036")["covered_start"] == "2024-01-01", \
        "从更晚的日子取起，早于它的行情以后就再也补不上"
    assert _signals(workdir) == [600519], "持仓的行情混进了算信号的那份"
    assert "已更新不在信号池里的持仓行情：600036" in capsys.readouterr().out


def test_a_holding_that_cannot_be_fetched_stops_neither_the_others_nor_the_signals(workdir, capsys):
    run_daily_signal.BaostockProvider.failing = ("600036",)
    _trade("600036", "buy", "2026-09-01")
    _trade("000333", "buy", "2026-09-02")
    run_daily_signal.main()
    out = capsys.readouterr().out
    assert "[warn] 600036: 持仓行情没更新：RuntimeError: 连接断了" in out
    assert "已更新不在信号池里的持仓行情：000333" in out
    assert _signals(workdir) == [600519]


def test_an_unreadable_ledger_does_not_stop_the_signals(workdir, capsys):
    path = workdir / store.TRADES_PATH
    path.parent.mkdir()
    path.write_text("这不是账本\n", encoding="utf-8")
    run_daily_signal.main()
    assert "[warn] 持仓行情没更新" in capsys.readouterr().out
    assert _signals(workdir) == [600519]


def test_the_trading_calendar_is_refreshed_and_a_bad_one_does_not_replace_it(workdir, capsys):
    ms = MarketStore("data/market")
    run_daily_signal.main()
    assert ms.load_calendar().covers(date.today())
    before = ms.calendar_path.read_bytes()

    run_daily_signal.BaostockProvider.calendar_ok = False
    run_daily_signal.main()
    assert "[warn] 交易日历没更新" in capsys.readouterr().out
    assert ms.calendar_path.read_bytes() == before
