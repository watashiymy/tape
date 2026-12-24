import pandas as pd

from quant.config import OverlaysCfg
from quant.signal.scan import scan
from quant.strategy.base import Strategy
from tests.conftest import make_bars

OFF = OverlaysCfg()


class StubStrategy(Strategy):
    name = "stub"

    def __init__(self, positions_by_symbol):
        self.positions_by_symbol = positions_by_symbol

    def generate_positions(self, df):
        sym = df.attrs["symbol"]
        return pd.Series(self.positions_by_symbol[sym], index=df.index, dtype=int)


def _bars(symbol, n=3):
    # 每根的 open、close 都不同，取错行或取错列才看得出来。
    rows = [dict(date=f"2024-01-{d:02d}", open=1 + d, high=30, low=1, close=10 * (d - 1),
                 volume=1e6, amount=1e7) for d in range(2, 2 + n)]
    df = make_bars(rows)
    df.attrs["symbol"] = symbol
    return df


def test_scan_detects_new_buy_and_sell():
    bars = {"AAA": _bars("AAA"), "BBB": _bars("BBB"), "CCC": _bars("CCC")}
    strat = StubStrategy({"AAA": [0, 0, 1],
                          "BBB": [1, 1, 0],
                          "CCC": [1, 1, 1]})
    signals = scan(bars, [strat], overlays=OFF)
    assert {(s["symbol"], s["action"]) for s in signals} == {("AAA", "BUY"), ("BBB", "SELL")}
    assert all(s["strategy"] == "stub" for s in signals)
    assert all(s["date"] == "2024-01-04" for s in signals)


def test_scan_uses_previous_bar_not_first_bar_and_reports_latest_close():
    df = _bars("AAA")
    signals = scan({"AAA": df}, [StubStrategy({"AAA": [0, 1, 0]})], overlays=OFF)
    assert [(s["symbol"], s["action"], s["date"], s["close"]) for s in signals] == [
        ("AAA", "SELL", "2024-01-04", 30.0)]


def test_scan_runs_every_strategy():
    df = _bars("AAA")
    a, b = StubStrategy({"AAA": [0, 0, 1]}), StubStrategy({"AAA": [1, 1, 0]})
    a.name, b.name = "s1", "s2"
    assert {(s["strategy"], s["action"]) for s in scan({"AAA": df}, [a, b], overlays=OFF)} == {
        ("s1", "BUY"), ("s2", "SELL")}


def test_scan_skips_symbol_with_single_bar():
    df = _bars("AAA", n=1)
    assert scan({"AAA": df}, [StubStrategy({"AAA": [1]})], overlays=OFF) == []
