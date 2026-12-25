"""信号跟踪跑过之后才加进信号池、记进账本的票。"""
import os
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from quant.config import LOCAL_UNIVERSE_NAME
from quant.data.cache import BarCache
from quant.journal import schema, store
from quant.runner import autorun, process
from tests.conftest import make_bars
from tests.test_autorun import COSTS, FRI, MON, THU, _at, _hold, _signals

RAN = datetime(2026, 9, 18, 18, 30)
FULL, SHORT = date(2016, 1, 1), date(2025, 11, 1)


def _written(path: Path, minutes: float) -> None:
    at = (RAN + timedelta(minutes=minutes)).timestamp()
    os.utime(path, (at, at))


def _bars(root: Path, symbol: str, until: date, since: date | None) -> None:
    cache = BarCache(root / "data" / "cache")
    cache.save(symbol, make_bars([{"date": until, "open": 9, "high": 9, "low": 9, "close": 9,
                                   "volume": 1000, "amount": 1e7}]))
    if since:
        cache.save_meta(symbol, {"covered_start": str(since)})


@pytest.fixture
def ran(tmp_path) -> Path:
    """周五的信号跟踪 18:30 跑过。"""
    _signals(tmp_path, FRI)
    _written(tmp_path / "output" / "signals" / f"{FRI}.csv", 0)
    (tmp_path / "config").mkdir()
    shutil.copy(Path(__file__).resolve().parent.parent / "config" / "settings.yaml", tmp_path / "config")
    return tmp_path


def _pool(root: Path, *symbols: str, minutes: float) -> None:
    path = root / "config" / LOCAL_UNIVERSE_NAME
    path.write_text("universe:\n" + "".join(f"- '{s}'\n" for s in symbols), encoding="utf-8")
    _written(path, minutes)


def _bought(root: Path, symbol: str, *, minutes: float, until: date = FRI) -> None:
    _hold(root, symbol, "某某股份", 75.0, 74.0, until=until)
    _written(root / store.TRADES_PATH, minutes)


@pytest.mark.parametrize("until, since, left", [
    (FRI, FULL, False),
    (THU, FULL, True),
    (FRI, SHORT, True),  # 只被全市场扫描拉过，历史不够长
    (FRI, None, True),
    (None, None, True),
])
def test_a_stock_added_to_the_pool_after_the_run_is_still_to_do_until_its_prices_are_in(ran, until, since, left):
    _bars(ran, "600036", FRI, FULL)
    if until:
        _bars(ran, "000333", until, since)
    _pool(ran, "600036", "000333", minutes=5)
    assert autorun.newcomers(ran, FRI) == ({"000333"} if left else set())
    assert autorun.needed(ran, "daily_signal", FRI) is left and autorun.has_result(ran, "daily_signal", FRI)


def test_a_holding_written_down_after_the_run_only_needs_the_latest_price(ran):
    _bought(ran, "000333", minutes=5)
    assert autorun.newcomers(ran, FRI) == set()
    _bought(ran, "600519", minutes=6, until=THU)
    assert autorun.newcomers(ran, FRI) == {"600519"}
    # 多记了 100 股，这只票还会留在持仓结果里，股数是 0。
    sold = dict(date=FRI, symbol="600519", name="某某股份", kind="sell", shares=200.0, price=74.0,
                source="discretionary")
    store.append_trade(schema.apply_defaults(sold, costs=COSTS), ran / store.TRADES_PATH)
    _written(ran / store.TRADES_PATH, 7)
    assert autorun.newcomers(ran, FRI) == set(), "卖光了的不用再看价格"


def test_what_the_run_could_not_get_is_not_asked_for_again(ran):
    """退市的、数据源里没有的，跑多少次都没有那天的行情。"""
    _pool(ran, "000333", minutes=-5)
    _bought(ran, "600519", minutes=-5, until=THU)
    assert autorun.newcomers(ran, FRI) == set()


def test_a_stock_added_while_the_run_was_going_was_not_in_it(ran):
    runs = ran / "output" / "runs"
    runs.mkdir(parents=True)
    _pool(ran, "000333", minutes=-1)

    def finished(status: str) -> None:
        autorun._write_json(runs / "daily_signal.json", dict(
            script="daily_signal", run_id="x", pid=1, argv=[], log_path="", status=status, exit_code=0,
            started_at=f"{RAN - timedelta(minutes=2):%Y-%m-%dT%H:%M:%S}", finished_at=f"{RAN:%Y-%m-%dT%H:%M:%S}"))
    finished(process.SUCCESS)
    assert autorun.newcomers(ran, FRI) == {"000333"}
    finished(process.FAILED)
    assert autorun.newcomers(ran, FRI) == set(), "没跑成的那次不算，按结果文件的时间比"


def test_a_pool_or_ledger_that_cannot_be_read_adds_nothing(ran):
    _pool(ran, "000333", minutes=5)
    (ran / "config" / "settings.yaml").write_text("universe: [", encoding="utf-8")
    assert autorun.newcomers(ran, FRI) == set()


def test_a_newcomer_is_noticed_only_when_the_signals_themselves_are_up_to_date(ran):
    _pool(ran, "000333", minutes=5)
    at = autorun.standing(ran, _at(FRI, "19:00"))
    assert at.added == 1 and "daily_signal" in at.todo and at.days["daily_signal"] == FRI
    at = autorun.standing(ran, _at(MON, "19:00"))
    assert at.added == 0 and "daily_signal" in at.todo, "反正整件都要跑"
