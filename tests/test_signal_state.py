import math
import random
from datetime import date

import pandas as pd
import pytest

from quant.config import AtrStopCfg, OverlaysCfg, TrendFilterCfg
from quant.data.cache import BarCache
from quant.data.provider import DataProvider
from quant.data.service import DataService
from quant.signal.scan import scan
from quant.signal.state import State, states, tracked_bars
from quant.strategy.base import Strategy
from quant.strategy.donchian import Donchian
from quant.strategy.ma_cross import MaCross
from quant.strategy.tsmom import TSMomentum
from tests.conftest import make_bars

OFF = OverlaysCfg()
BOTH = OverlaysCfg(trend_filter=TrendFilterCfg(enabled=True, n=30),
                   atr_stop=AtrStopCfg(enabled=True, n=10, k=2.0))
STRATEGIES = [MaCross(5, 15), Donchian(10, 5, 5, 1.0), TSMomentum(20)]


class Fixed(Strategy):
    def __init__(self, positions, name="fixed"):
        self.name = name
        self.positions = positions

    def generate_positions(self, df):
        return pd.Series(self.positions[:len(df)], index=df.index, dtype=int)


def _walk(n: int, seed: int) -> pd.DataFrame:
    """涨一阵跌一阵的假行情，三个策略都会进出好几次。"""
    rng = random.Random(seed)
    close, rows = 20.0, []
    for i, day in enumerate(pd.bdate_range("2022-01-03", periods=n)):
        close *= math.exp(0.012 * math.sin(i / 12) + rng.gauss(0, 0.015))
        rows.append(dict(date=day, open=close, high=close * 1.01, low=close * 0.99, close=close,
                         volume=1e6, amount=rng.uniform(5e7, 2e8)))
    bars = make_bars(rows)
    for c in ("open", "high", "low", "close"):
        bars["adj_" + c] = bars[c]
    return bars


def _flat(n: int = 4) -> pd.DataFrame:
    return make_bars([dict(date=d, open=10, high=10, low=10, close=10, volume=1, amount=1)
                      for d in pd.bdate_range("2024-01-01", periods=n)])


@pytest.mark.parametrize("overlays", [OFF, BOTH], ids=["叠加层全关", "趋势过滤加 ATR 止损"])
def test_every_day_the_state_agrees_with_what_the_signal_run_reported(overlays):
    bars = _walk(260, seed=7)
    said = {s.name: [] for s in STRATEGIES}
    before = {s.strategy: s for s in states(bars.iloc[:40], STRATEGIES, overlays=overlays)}
    for n in range(41, len(bars) + 1):
        upto = bars.iloc[:n]
        today = upto.index[-1].date()
        reported = {s["strategy"]: s["action"]
                    for s in scan({"600519": upto}, STRATEGIES, overlays=overlays)}
        now = {s.strategy: s for s in states(upto, STRATEGIES, overlays=overlays)}
        for name, state in now.items():
            assert state.as_of == today
            if name in reported:
                assert (state.holding, state.since) == (reported[name] == "BUY", today), (name, today)
                said[name].append(reported[name])
            else:
                assert (state.holding, state.since) == (before[name].holding, before[name].since), (name, today)
        before = now
    # 一次都没报过的话，上面那两条等于没查。
    assert all({"BUY", "SELL"} <= set(actions) for actions in said.values()), said


def test_the_overlays_count_not_just_the_strategys_own_rule():
    bars = _walk(260, seed=7)
    without = {s.strategy: s for s in states(bars.iloc[:150], STRATEGIES, overlays=OFF)}
    with_both = {s.strategy: s for s in states(bars.iloc[:150], STRATEGIES, overlays=BOTH)}
    assert without != with_both, "叠加层开和关算出来一样：这段行情测不出漏传"


@pytest.mark.parametrize(("positions", "expected"), [
    ([0, 0, 1, 1], (True, date(2024, 1, 3))),
    ([1, 1, 0, 0], (False, date(2024, 1, 3))),
    ([0, 1, 0, 1], (True, date(2024, 1, 4))),
    ([1, 0, 1, 1], (True, date(2024, 1, 3))),
    ([1, 1, 1, 1], (True, None)),
    ([0, 0, 0, 0], (False, None)),
])
def test_since_is_the_day_of_the_last_change(positions, expected):
    [state] = states(_flat(), [Fixed(positions)], overlays=OFF)
    assert (state.holding, state.since) == expected
    assert state.as_of == date(2024, 1, 4)


def test_one_state_per_strategy_in_the_order_given():
    got = states(_flat(), [Fixed([1, 1, 1, 1], "b"), Fixed([0, 0, 0, 1], "a")], overlays=OFF)
    assert got == (State("b", True, None, date(2024, 1, 4)),
                   State("a", True, date(2024, 1, 4), date(2024, 1, 4)))


def test_a_single_bar_has_a_state_but_no_signal_day():
    [state] = states(_flat(1), [Fixed([1])], overlays=OFF)
    assert state == State("fixed", True, None, date(2024, 1, 1))


def test_no_bars_no_state():
    assert states(pd.DataFrame(), STRATEGIES, overlays=BOTH) == ()


START = date(2022, 3, 1)


class NothingNew(DataProvider):
    """数据源没有比本地更新的行情。"""

    def get_daily_bars(self, symbol, start, end):
        return pd.DataFrame()

    def get_index_daily(self, index_code, start, end):
        raise NotImplementedError

    def get_trade_calendar(self, start, end):
        raise NotImplementedError

    def get_all_symbols(self, as_of):
        raise NotImplementedError


def _raw(n: int = 120) -> pd.DataFrame:
    raw = _walk(n, seed=3)[["open", "high", "low", "close", "volume", "amount",
                            "adj_factor", "trade_status", "is_st"]].copy()
    raw.loc[raw.index[-5:-2], ["trade_status", "volume"]] = 0
    return raw


@pytest.mark.parametrize("covered", ["2022-01-01", "2022-03-01"])
def test_the_bars_are_the_very_ones_the_signal_run_works_from(tmp_path, covered):
    cache = BarCache(tmp_path)
    cache.save("600519", _raw())
    cache.save_meta("600519", {"covered_start": covered})

    mine = tracked_bars(cache.load("600519"), cache.load_meta("600519")["covered_start"], START)
    theirs, _ = DataService(NothingNew(), cache).get_bars("600519", START)

    pd.testing.assert_frame_equal(mine, theirs)
    assert mine.index[0].date() == START, "START 之前的没有截掉"
    assert (mine["trade_status"] == 1).all(), "停牌的日子没有去掉"


@pytest.mark.parametrize("covered", [None, "", "2022-03-02"])
def test_a_history_that_was_never_pulled_in_full_gives_no_bars(covered):
    assert tracked_bars(_raw(), covered, START).empty


@pytest.mark.parametrize("raw", [None, pd.DataFrame()])
def test_a_stock_without_local_bars_gives_no_bars(raw):
    assert tracked_bars(raw, "2022-01-01", START).empty
