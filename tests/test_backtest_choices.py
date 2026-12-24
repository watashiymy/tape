import importlib.util
import json
import math
import shutil
import sys
from pathlib import Path

import pandas as pd
import pytest

from quant.config import (AtrStopCfg, TrendFilterCfg, load_default_universe, load_settings,
                          local_universe_path)
from quant.report import fmt
from quant.report.metrics import benchmark_metrics, compute_metrics
from quant.runner import jobs, view
from quant.runner.jobs import build_argv, parse_argv
from quant.strategy import REGISTRY, param_defaults
from tests.conftest import make_bars

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("run_backtest_choices", ROOT / "scripts" / "run_backtest.py")
run_backtest = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(run_backtest)

FULL = {"strategy": "ma_cross", "params": {"fast": 10, "slow": 60},
        "trend_filter": TrendFilterCfg(enabled=False), "atr_stop": AtrStopCfg(True, 20, 2.5),
        "symbols": ("600519", "000333")}


def test_the_new_choices_become_flags_and_survive_a_rerun():
    argv = build_argv("backtest", FULL)
    assert argv[3:] == ["--strategy", "ma_cross", "--params", "fast=10,slow=60",
                        "--trend-filter", "off", "--atr-stop", "20,2.5",
                        "--symbols", "600519,000333"]
    assert build_argv("backtest", parse_argv("backtest", argv)) == argv
    pool = build_argv("backtest", {"default_pool": True, "trend_filter": TrendFilterCfg(True, 120)})
    assert pool[3:] == ["--trend-filter", "120", "--default-pool"]
    assert build_argv("backtest", parse_argv("backtest", pool)) == pool


@pytest.mark.parametrize("bad", [
    {"params": {"fast": 10, "slow": 60}},
    {"strategy": "ma_cross", "params": {"fast": 10}},
    {"strategy": "ma_cross", "params": {"fast": 60, "slow": 20}},
    {"strategy": "ma_cross", "params": {"fast": 10, "slow": 60, "x": 1}},
    {"strategy": "ma_cross", "params": {"fast": 10.5, "slow": 60}},
    {"strategy": "ma_cross", "params": {"fast": True, "slow": 60}},
    {"strategy": "ma_cross", "params": {"fast": "10", "slow": 60}},
    {"strategy": "ma_cross", "params": {}},
    {"strategy": "ma_cross", "params": "fast=10,slow=60"},
    {"strategy": "donchian", "params": {**param_defaults("donchian"), "amount_ratio": float("nan")}},
    {"strategy": "donchian", "params": {**param_defaults("donchian"), "amount_ratio": -1.5}},
    {"trend_filter": True}, {"trend_filter": "off"}, {"atr_stop": 20},
    {"symbols": ()}, {"symbols": "600519"}, {"symbols": ("60051",)}, {"symbols": (600519,)},
    {"symbols": ("300750",)}, {"symbols": ("688981",)}, {"symbols": ("600519", "--config=/etc/passwd")},
    {"symbols": tuple(f"600{i:03d}" for i in range(jobs.SYMBOLS_MAX + 1))},
    {"symbols": ("600519",), "default_pool": True},
    {"default_pool": "yes"},
])
def test_bad_choices_never_become_a_command(bad):
    with pytest.raises(ValueError):
        build_argv("backtest", bad)


@pytest.mark.parametrize("tail", [
    ["--params", "fast=10,slow=60"],
    ["--strategy", "ma_cross", "--params", "fast=10"],
    ["--strategy", "ma_cross", "--params", "fast=60,slow=20"],
    ["--strategy", "ma_cross", "--params", "fast=10,slow=60,slow=70"],
    ["--strategy", "ma_cross", "--params", "fast=1e3,slow=60"],
    ["--strategy", "ma_cross", "--params", "__class__=1"],
    ["--strategy", "ma_cross", "--params", ""],
    ["--trend-filter", "0"], ["--trend-filter", "on"], ["--trend-filter", "20.5"],
    ["--atr-stop", "20"], ["--atr-stop", "20,0"], ["--atr-stop", "20,3,4"], ["--atr-stop", "20,nan"],
    ["--symbols", "600519;rm -rf /"], ["--symbols", "/etc/passwd"], ["--symbols", ""],
    ["--symbols", "600519", "--default-pool"],
    ["--config", "/etc/passwd"],
    [["--refresh"]], [5],
])
def test_a_hand_edited_state_file_cannot_smuggle_anything_in(tail):
    argv = [sys.executable, "-u", jobs.JOBS["backtest"].script, *tail]
    with pytest.raises(ValueError):
        build_argv("backtest", parse_argv("backtest", argv))


def test_the_rerun_hint_spells_the_choices_out():
    hint = view.rerun_hint("backtest", build_argv("backtest", FULL))
    for part in ("双均线交叉", "短均线 10、长均线 60", "趋势过滤 = 关", "ATR 止损 = 20 日 × 2.5",
                 "600519、000333"):
        assert part in hint, hint


def test_nan_and_infinity_are_not_a_legal_atr_multiple():
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            AtrStopCfg(True, 20, bad)


def test_every_builtin_parameter_has_a_display_name():
    for key, cls in REGISTRY.items():
        assert set(cls.param_labels) == set(param_defaults(key)), key


def _bars(phase: float, days: int = 700) -> pd.DataFrame:
    rows, prev = [], 10.0
    for i, day in enumerate(pd.bdate_range("2022-01-03", periods=days)):
        close = round(10 + 0.004 * i + 2 * math.sin(i / 23 + phase) + 0.4 * math.sin(i / 3), 3)
        rows.append({"date": day, "open": prev, "high": max(prev, close) + 0.05,
                     "low": min(prev, close) - 0.05, "close": close, "volume": 1e6,
                     "amount": 1e7 * (1 + 0.9 * math.sin(i / 5 + phase))})
        prev = close
    return make_bars(rows)


class _FakeProvider:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_daily_bars(self, symbol, start, end):
        return _bars(int(symbol[-1]))

    def get_index_daily(self, symbol, start, end):
        return pd.DataFrame({"close": [3000.0 + i for i in range(760)]},
                            index=pd.bdate_range("2021-12-01", periods=760))


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    shutil.copy(ROOT / "config" / "settings.yaml", tmp_path / "config")
    settings = tmp_path / "config" / "settings.yaml"
    local_universe_path(settings).write_text('universe: ["000333", "600036"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(run_backtest, "BaostockProvider", _FakeProvider)

    def run(*argv: str) -> dict[str, tuple[dict, dict, Path]]:
        shutil.rmtree(tmp_path / "output", ignore_errors=True)
        monkeypatch.setattr(sys, "argv", ["run_backtest.py", *argv])
        before = settings.read_bytes(), local_universe_path(settings).read_bytes()
        run_backtest.main()
        assert (settings.read_bytes(), local_universe_path(settings).read_bytes()) == before
        return {d.name[:-16]: (json.loads((d / "metrics.json").read_text(encoding="utf-8")),
                               json.loads((d / "config_snapshot.json").read_text(encoding="utf-8")), d)
                for d in (tmp_path / "output").iterdir()}
    return run


GOLDEN = {'donchian': {'total_return': 0.6745181832032505,
              'cagr': 0.2125534588454765,
              'max_drawdown': -0.02852028503370414,
              'sharpe': 4.753852683713992,
              'n_trades': 12,
              'win_rate': 0.6666666666666666,
              'profit_factor': 17.20512905043712,
              'avg_holding_days': 35.5},
 'ma_cross': {'total_return': 0.7699017970450208,
              'cagr': 0.2379281230863417,
              'max_drawdown': -0.027407165111308043,
              'sharpe': 4.792360322471042,
              'n_trades': 10,
              'win_rate': 0.7,
              'profit_factor': 22.716801015357355,
              'avg_holding_days': 51.0},
 'tsmom': {'total_return': 0.2437321751550705,
           'cagr': 0.08495943185849808,
           'max_drawdown': -0.027078077197948903,
           'sharpe': 2.3489144657018994,
           'n_trades': 7,
           'win_rate': 0.8571428571428571,
           'profit_factor': 11.083080569002234,
           'avg_holding_days': 39.857142857142854}}


def test_default_settings_give_the_numbers_they_always_gave(project):
    runs = project()
    assert set(runs) == set(GOLDEN)
    for key, expected in GOLDEN.items():
        metrics, snap, _ = runs[key]
        assert {k: metrics[k] for k in expected} == pytest.approx(expected), key
        assert snap["universe"] == ["000333", "600036"] and snap["pool_source"] == "pool"


def test_choices_apply_to_this_run_only(project):
    metrics, snap, run = project(*build_argv("backtest", FULL)[3:])["ma_cross"]
    assert snap["strategies"]["ma_cross"] == {"fast": 10, "slow": 60}
    assert snap["strategies"]["tsmom"] == {"lookback": 250}
    assert snap["overlays"]["trend_filter"]["enabled"] is False
    assert snap["overlays"]["atr_stop"] == {"enabled": True, "n": 20, "k": 2.5}
    assert (snap["universe"], snap["pool_source"]) == (["600519", "000333"], "custom")
    assert metrics["total_return"] != pytest.approx(GOLDEN["ma_cross"]["total_return"])
    traded = set(pd.read_csv(run / "trades.csv", dtype=str)["symbol"])
    assert traded <= {"600519", "000333"} and traded


def test_the_default_pool_ignores_the_local_one(project):
    _, snap, _ = project("--strategy", "tsmom", "--default-pool")["tsmom"]
    assert snap["pool_source"] == "default" and len(snap["universe"]) == 10
    assert load_default_universe("config/settings.yaml") == tuple(snap["universe"])
    assert load_settings("config/settings.yaml").universe == ("000333", "600036")


def test_benchmarks_cover_the_same_days_as_the_strategy(project):
    metrics, _, run = project("--strategy", "ma_cross")["ma_cross"]
    equity = pd.read_csv(run / "equity.csv", index_col=0, parse_dates=True)["equity"]
    assert metrics["period"] == [d.date().isoformat() for d in equity.index[[0, -1]]]
    index = _FakeProvider().get_index_daily("", None, None)["close"][equity.index[0]:equity.index[-1]]
    assert metrics["benchmarks"]["index"]["total_return"] == pytest.approx(index.iloc[-1] / index.iloc[0] - 1)
    assert metrics["benchmarks"]["hold"]["max_drawdown"] < 0
    assert set(metrics["benchmarks"]["hold"]) == {"total_return", "cagr", "max_drawdown", "sharpe"}


def test_a_benchmark_with_no_overlap_is_left_out_not_invented():
    days = pd.bdate_range("2024-01-02", periods=3)
    equity = pd.Series([1.0, 1.1, 1.2], index=days)
    assert benchmark_metrics(pd.Series([1.0, 2.0], index=pd.bdate_range("2020-01-02", periods=2)), equity) is None
    assert benchmark_metrics(equity, equity)["total_return"] == compute_metrics(equity, [])["total_return"]


def test_versus_says_who_won():
    both = {"total_return": 0.10, "benchmarks": {"hold": {"total_return": 0.35},
                                                 "index": {"total_return": -0.05}}}
    assert fmt.versus_text(both) == "总收益率**跑输等权买入持有 25.0 个百分点，跑赢沪深300 15.0 个百分点**。"
    both["benchmarks"] = {"hold": {"total_return": 0.10}, "index": None}
    assert fmt.versus_text(both) == "总收益率**和等权买入持有持平**。"
    assert fmt.versus_text({"total_return": 0.1}) == ""
    assert fmt.benchmark_lines(both, "total_return") == ("等权持有 10.00%",)
    assert fmt.benchmark_lines(both, "win_rate") == ()


def test_same_stocks_share_a_group_whatever_their_order_or_source():
    old, new = {"universe": ["600519", "000333"]}, {"universe": ["000333", "600519"], "pool_source": "custom"}
    other = {"universe": ["600036", "000333"], "pool_source": "pool"}
    groups = fmt.pool_groups([old, {}, other, new])
    assert [fmt.run_pool_text(s, groups) for s in (old, other, new, {})] == [
        "A 组 · 2 只", "B 组 · 信号池 2 只", "A 组 · 自己填的 2 只", fmt.MISSING]
    many = fmt.pool_groups([{"universe": [str(i)]} for i in range(28)])
    assert list(many.values())[25:] == ["Z 组", "AA 组", "AB 组"]


def test_run_title_says_which_stocks_and_parameters():
    snap = {"universe": ["600519"], "pool_source": "default",
            "strategies": {"ma_cross": {"fast": 10, "slow": 60}},
            "overlays": {"trend_filter": {"enabled": False, "n": 200},
                         "atr_stop": {"enabled": True, "n": 20, "k": 3.0}}}
    title = fmt.run_title("ma_cross_20261224_180000", snap, fmt.pool_groups([snap]))
    assert title == ("双均线交叉 2026-12-24 18:00　A 组 · 默认池子 1 只　短均线 10、长均线 60　"
                     "趋势过滤 关　止损 20 日 × 3")
    assert fmt.run_title("ma_cross_20261224_180000", {}, {}) == "双均线交叉 2026-12-24 18:00"
