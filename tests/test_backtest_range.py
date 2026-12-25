from datetime import date, timedelta

import pandas as pd
import pytest

from quant.config import AtrStopCfg, TrendFilterCfg, load_settings
from quant.data.cache import BarCache
from quant.report.metrics import round_trips
from quant.runner import view
from quant.runner.jobs import build_argv, parse_argv
from tests.conftest import make_bars
from tests.test_backtest_choices import ROOT, _bars, _FakeProvider, project, run_backtest  # noqa: F401

TODAY = date.today()


def test_the_dates_become_flags_and_survive_a_rerun():
    given = {"strategy": "ma_cross", "params": {"fast": 10, "slow": 60}, "trend_filter": TrendFilterCfg(enabled=False),
             "atr_stop": AtrStopCfg(True, 20, 2.5), "start": date(2020, 1, 1), "end": "2022-12-31"}
    argv = build_argv("backtest", given)
    assert argv[-4:] == ["--start", "2020-01-01", "--end", "2022-12-31"]
    assert build_argv("backtest", parse_argv("backtest", argv)) == argv
    hint = view.rerun_hint("backtest", argv)
    assert "起始日 = 2020-01-01" in hint and "截止日 = 2022-12-31" in hint, hint


def test_empty_dates_add_nothing_to_the_command():
    assert build_argv("backtest", {"start": None, "end": None}) == build_argv("backtest", {})


@pytest.mark.parametrize("given, said", [
    ({"start": date(2022, 1, 1), "end": date(2021, 1, 1)}, "起始日 2022-01-01 要早于截止日 2021-01-01"),
    ({"start": date(2022, 1, 1), "end": date(2022, 1, 1)}, "要早于截止日"),
    ({"start": TODAY + timedelta(days=1)}, "还没有到"),
    ({"start": "2022-1-1"}, None), ({"end": "--refresh"}, None), ({"end": 20220101}, None),
], ids=["颠倒", "同一天", "未来", "格式不对", "混进开关", "数字"])
def test_impossible_dates_never_become_a_command(given, said):
    with pytest.raises(ValueError, match=said):
        build_argv("backtest", given)


def test_starting_today_is_allowed():
    assert build_argv("backtest", {"start": TODAY})[-2:] == ["--start", TODAY.isoformat()]


@pytest.mark.parametrize("tail", [["--start", "2022-01-01", "--end", "2021-01-01"], ["--start", "2022/01/01"],
                                  ["--start", (TODAY + timedelta(days=1)).isoformat()], ["--end", "明天"]])
def test_the_script_refuses_them_before_touching_anything(project, tail, capsys):
    with pytest.raises(SystemExit) as stopped:
        project(*tail)
    assert stopped.value.code == 2 and "usage" in capsys.readouterr().err


def _trades(run) -> pd.DataFrame:
    return pd.read_csv(run / "trades.csv", dtype={"symbol": str})


def _equity(run) -> pd.Series:
    return pd.read_csv(run / "equity.csv", index_col=0, parse_dates=True)["equity"]


def test_an_end_day_only_drops_what_comes_after_it(project):
    whole = {name: (_equity(run), _trades(run)) for name, (_, _, run) in project().items()}
    for name, (metrics, snap, run) in project("--end", "2023-08-31").items():
        equity, trades = whole[name]
        pd.testing.assert_series_equal(_equity(run), equity[:"2023-08-31"])
        pd.testing.assert_frame_equal(_trades(run), trades[trades["date"] <= "2023-08-31"], check_dtype=False)
        assert metrics["period"] == ["2022-01-03", "2023-08-31"]
        assert snap["range"] == {"start": None, "end": "2023-08-31"}


def test_no_dates_are_remembered_as_no_dates(project):
    _, snap, _ = project("--strategy", "tsmom")["tsmom"]
    assert snap["range"] == {"start": None, "end": None}


def test_the_cached_bars_are_never_cut_short(project, monkeypatch):
    class Provider(_FakeProvider):
        def get_daily_bars(self, symbol, start, end):
            return super().get_daily_bars(symbol, start, end)[:pd.Timestamp(end)]

    monkeypatch.setattr(run_backtest, "BaostockProvider", Provider)
    project("--strategy", "ma_cross", "--end", "2023-08-31", "--refresh")
    assert BarCache("data/cache").load("000333").index[-1] == _bars(3).index[-1]


@pytest.mark.parametrize("strategy", ["ma_cross", "donchian", "tsmom"])
def test_a_start_day_inside_a_holding_buys_that_morning_and_sells_like_the_full_run(project, strategy):
    """指标要是从起始日才开始算，头几十到几百天都不会买，这里就对不上。"""
    _, _, run = project("--strategy", strategy)[strategy]
    trips = round_trips(_trades(run))
    held = trips[trips["holding_days"] > 20].iloc[0]
    start = (pd.Timestamp(held["buy_date"]) + timedelta(days=10)).date()

    metrics, snap, run = project("--strategy", strategy, "--start", start.isoformat())[strategy]
    first = round_trips(_trades(run)).query("symbol == @held.symbol").iloc[0]
    days = _bars(int(held["symbol"][-1])).index
    opened = days[days >= pd.Timestamp(start)][0].date().isoformat()
    assert first["buy_date"] == opened
    assert (first["sell_date"], first["exit_reason"]) == (held["sell_date"], held["exit_reason"])
    assert _trades(run)["date"].min() >= opened

    equity, capital = _equity(run), load_settings("config/settings.yaml").capital
    assert equity.index[0] < pd.Timestamp(start) and equity.iloc[0] == capital, "从前一个交易日的本金算起"
    assert metrics["period"] == [opened, equity.index[-1].date().isoformat()]
    assert snap["range"] == {"start": start.isoformat(), "end": None}


def test_the_equal_weight_benchmark_is_split_again_on_the_start_day(project):
    metrics, _, run = project("--strategy", "ma_cross", "--start", "2023-06-01")["ma_cross"]
    closes = [_bars(phase)["close"][_equity(run).index[0]:] for phase in (3, 6)]
    grown = [c.iloc[-1] / c.iloc[0] for c in closes]
    assert metrics["benchmarks"]["hold"]["total_return"] == pytest.approx(sum(grown) / 2 - 1)


@pytest.mark.parametrize("start, fetched", [
    (None, date(2016, 1, 1)), (date(2024, 1, 2), date(2016, 1, 1)), (date(2016, 6, 1), date(2014, 11, 19)),
], ids=["不选", "早有足够的行情", "要往前多取"])
def test_earlier_bars_are_fetched_only_when_the_indicators_need_them(start, fetched):
    cfg = load_settings(ROOT / "config" / "settings.yaml")
    assert cfg.start == date(2016, 1, 1)
    # 最长的窗口是时序动量的 250 日：250 × 2 + 60 = 560 个自然日。
    assert run_backtest.fetch_start(cfg, start) == fetched


def test_the_provider_is_asked_for_those_earlier_bars(project, monkeypatch):
    asked = []

    class Provider(_FakeProvider):
        def get_daily_bars(self, symbol, start, end):
            asked.append(start)
            return super().get_daily_bars(symbol, start, end)

    monkeypatch.setattr(run_backtest, "BaostockProvider", Provider)
    monkeypatch.setattr(run_backtest, "fetch_start", lambda settings, start: date(2014, 11, 19))
    project("--strategy", "ma_cross", "--start", "2023-06-01")
    assert min(asked) == date(2014, 11, 19)


def test_no_trading_day_in_between_says_so_and_leaves_nothing_behind(project, tmp_path):
    with pytest.raises(SystemExit) as stopped:
        project("--start", "2023-06-03", "--end", "2023-06-04")
    assert str(stopped.value) == "2023-06-03 到 2023-06-04 之间没有行情，换一段时间再试。"
    assert not (tmp_path / "output").exists()


def test_a_stock_listed_after_the_end_day_just_stays_in_cash(project, monkeypatch):
    class Provider(_FakeProvider):
        def get_daily_bars(self, symbol, start, end):
            df = _bars(int(symbol[-1]))
            return df[df.index >= "2024-01-01"] if symbol == "600036" else df

    monkeypatch.setattr(run_backtest, "BaostockProvider", Provider)
    for name, (metrics, _, run) in project("--end", "2023-08-31").items():
        assert set(_trades(run)["symbol"]) <= {"000333"}, name
        close = _bars(3)["close"][:"2023-08-31"]
        assert metrics["benchmarks"]["hold"]["total_return"] == pytest.approx(
            (close.iloc[-1] / close.iloc[0] - 1) / 2), "没上市的那一半一直是现金"


def _flat(prices: dict[str, float]) -> pd.DataFrame:
    df = make_bars([dict(date=d, open=p, high=p, low=p, close=p, volume=1e6, amount=1e7) for d, p in prices.items()])
    return df.assign(adj_close=df["close"])


def test_equal_weight_is_split_again_on_the_start_day():
    bars = {"A": _flat({"2024-01-02": 10, "2024-01-03": 20, "2024-01-04": 20}),
            "B": _flat({"2024-01-02": 10, "2024-01-03": 10, "2024-01-04": 11}),
            "C": _flat({"2024-01-04": 5})}
    since = run_backtest.equal_weight_hold(bars, pd.Timestamp("2024-01-03"))
    # 01-03 三份各 1：A 没动，B 涨 10%，C 当天才上市。照旧的净值去截，A 的那份已经是 B 的两倍。
    assert list(since) == pytest.approx([1.0, (1 + 1.1 + 1) / 3])
    whole = run_backtest.equal_weight_hold(bars)
    assert whole.iloc[-1] / whole.iloc[-2] == pytest.approx((2 + 1.1 + 1) / (2 + 1 + 1))


def test_equal_weight_since_a_day_one_stock_was_suspended():
    bars = {"A": _flat({"2024-01-02": 10, "2024-01-04": 12}),
            "B": _flat({"2024-01-02": 10, "2024-01-03": 10, "2024-01-04": 10})}
    since = run_backtest.equal_weight_hold(bars, pd.Timestamp("2024-01-03"))
    assert since[pd.Timestamp("2024-01-04")] == pytest.approx((1.2 + 1) / 2), "停牌的从它最后一个收盘价算起"


@pytest.mark.parametrize("tail", [["--end", "2024-03-15"], ["--start", "2023-03-15", "--end", "2024-03-15"]])
def test_the_saved_files_agree_with_each_other(project, tail):
    capital = load_settings(ROOT / "config" / "settings.yaml").capital
    held = 0
    for name, (metrics, _, run) in project(*tail).items():
        equity, trades = _equity(run), _trades(run)
        left = pd.read_csv(run / "open_trades.csv", dtype={"symbol": str})
        assert list(left.columns) == ["symbol", "date", "shares", "price", "pnl"], name
        held += len(left)
        sold = trades[trades["action"] == "sell"]
        assert sold["pnl"].sum() + left["pnl"].sum() == pytest.approx(equity.iloc[-1] - capital), name
        assert sold["exit_reason"].isin(["signal", "atr_stop", "trend_filter"]).all(), name
        assert trades.loc[trades["action"] == "buy", "exit_reason"].isna().all(), name

        curves = pd.read_csv(run / "benchmarks.csv", index_col="date", parse_dates=True)
        assert list(curves.columns) == ["hold", "index"], name
        assert curves.index[0] == equity.index[0] and curves.index[-1] == equity.index[-1]
        for key in ("hold", "index"):
            curve = curves[key].dropna()
            assert metrics["benchmarks"][key]["total_return"] == pytest.approx(curve.iloc[-1] / curve.iloc[0] - 1)
    assert held, "造的行情里一笔都没留到最后，这条就白测了"


def test_trades_csv_only_gained_a_column(project):
    _, _, run = project("--strategy", "ma_cross")["ma_cross"]
    assert list(_trades(run).columns) == ["symbol", "action", "date", "price", "shares", "commission", "stamp",
                                          "pnl", "holding_days", "exit_reason"]
