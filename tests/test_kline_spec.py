import json
import re
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant.config import AtrStopCfg, OverlaysCfg, TrendFilterCfg
from quant.data.pipeline import prepare_bars
from quant.report import kline, palette
from quant.report.kline import Level, Mark
from quant.strategy.donchian import Donchian
from quant.strategy.ma_cross import MaCross
from quant.strategy.pipeline import target_positions
from quant.strategy.tsmom import TSMomentum
from tests.conftest import make_bars

ASSETS = Path(__file__).resolve().parent.parent / "app" / "kline_component"
EX_DAY = 60
OFF = OverlaysCfg()
ON = OverlaysCfg(trend_filter=TrendFilterCfg(enabled=True, n=40),
                 atr_stop=AtrStopCfg(enabled=True, n=10, k=1.5))


def _bars(n: int = 160) -> pd.DataFrame:
    """第 EX_DAY 根除权：价格腰斩，复权因子翻倍。"""
    i = np.arange(n)
    adj = 20 + 3 * np.sin(i / 7) + i * 0.05
    factor = np.where(i < EX_DAY, 1.0, 2.0)
    close = adj / factor
    raw = make_bars([{"date": d, "open": c * 0.995, "high": c * 1.01, "low": c * 0.99, "close": c,
                      "volume": 2_000_000, "amount": 1e8, "adj_factor": f}
                     for d, c, f in zip(pd.bdate_range("2026-01-05", periods=n), close, factor)])
    return prepare_bars(raw)[0]


def _two_weeks() -> pd.DataFrame:
    # 第二周故意缺周五：周线要标在最后一个交易日（周四 01-11），不是日历上的周五。
    days = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05",
            "2024-01-08", "2024-01-09", "2024-01-10", "2024-01-11"]
    return prepare_bars(make_bars([dict(date=d, open=10 + i, high=11 + i, low=9 + i, close=10.5 + i,
                                        volume=1e6 * (i + 1), amount=1e7 * (i + 1))
                                   for i, d in enumerate(days)]))[0]


def _spec(df, **kw) -> dict:
    return kline.spec(df, key="600519", **kw)


def _line(spec: dict, prefix: str) -> list:
    return next(x for x in spec["lines"] if x["name"].startswith(prefix))["v"]


def _where(spec: dict, day) -> int:
    return spec["t"].index(f"{day:%Y-%m-%d}")


@pytest.mark.parametrize("strategy, names", [
    (MaCross(5, 15), ["5 日均线", "15 日均线"]),
    (Donchian(entry_n=12, exit_n=6), ["进场通道（12 日）", "离场通道（6 日）"]),
    (TSMomentum(lookback=30), ["30 日前的收盘价"])], ids=["双均线", "唐奇安", "时序动量"])
def test_a_strategy_brings_its_own_lines_and_the_overlays_that_are_on(strategy, names):
    df = _bars()
    assert [x.name for x in kline.strategy_view(df, strategy, OFF).lines] == names
    assert [x.name for x in kline.strategy_view(df, strategy, ON).lines] == [*names, "40 日均线", "ATR 止损"]


@pytest.mark.parametrize("adjusted", [True, False], ids=["前复权", "不复权"])
def test_the_lines_agree_with_the_strategy_across_an_ex_rights_day(adjusted):
    df = _bars()

    def drawn(strategy) -> dict:
        return _spec(df, adjusted=adjusted, view=kline.strategy_view(df, strategy, OFF))

    cross = drawn(MaCross(5, 15))
    fast, slow = _line(cross, "5 日"), _line(cross, "15 日")
    held = MaCross(5, 15).generate_positions(df).tolist()
    assert [int(b is not None and a > b) for a, b in zip(fast, slow)] == held

    adj, channel = df["adj_close"].tolist(), drawn(Donchian(entry_n=12, exit_n=6))
    above = [i >= 12 and adj[i] > max(adj[i - 12:i]) for i in range(len(df))]
    below = [i >= 6 and adj[i] < min(adj[i - 6:i]) for i in range(len(df))]
    assert [x is not None and c > x for c, x in zip(channel["c"], _line(channel, "进场"))] == above
    assert [x is not None and c < x for c, x in zip(channel["c"], _line(channel, "离场"))] == below
    assert any(above[EX_DAY - 5:EX_DAY + 12] + below[EX_DAY - 5:EX_DAY + 12]), "除权日附近没有突破，等于没测到"

    past = drawn(TSMomentum(lookback=30))
    held = TSMomentum(lookback=30).generate_positions(df).tolist()
    assert [int(x is not None and c > x) for c, x in zip(past["c"], _line(past, "30 日"))] == held


def test_by_default_the_last_price_is_the_real_one_and_the_split_leaves_no_gap():
    df = _bars()
    spec, raw = _spec(df), _spec(df, adjusted=False)
    for name in ("open", "high", "low", "close"):
        assert spec[name[0]][-1] == pytest.approx(df[name].iloc[-1], abs=0.001)
        assert raw[name[0]] == pytest.approx(df[name].tolist(), abs=0.001)
    assert spec["c"][EX_DAY - 1] == pytest.approx(df["close"].iloc[EX_DAY - 1] / 2, abs=0.001)
    assert raw["c"][EX_DAY] / raw["c"][EX_DAY - 1] < 0.6, "不复权的图上，除权那天本来就要跳下来"


def test_the_daily_change_ignores_the_split_either_way():
    df = _bars()
    want = df["adj_close"].iloc[EX_DAY] / df["adj_close"].iloc[EX_DAY - 1] - 1
    for adjusted in (True, False):
        spec = _spec(df, adjusted=adjusted)
        assert spec["p"][EX_DAY] == pytest.approx(want, abs=1e-5) and spec["p"][0] is None


def test_the_shaded_days_are_the_days_the_strategy_holds():
    df, strategy = _bars(260), MaCross(5, 15)
    held = target_positions(df, strategy, ON).tolist()
    spans = _spec(df, view=kline.strategy_view(df, strategy, ON))["held"]
    assert [int(any(a <= i <= b for a, b in spans)) for i in range(len(df))] == held
    assert len(spans) > 1 and all(spans[k][1] + 1 < spans[k + 1][0] for k in range(len(spans) - 1))


@pytest.mark.parametrize("strategy", [MaCross(5, 15), TSMomentum(lookback=30)], ids=["双均线", "时序动量"])
@pytest.mark.parametrize("gate", [True, False], ids=["有趋势过滤", "没有趋势过滤"])
def test_the_atr_stop_is_under_the_close_until_the_day_it_is_hit(strategy, gate):
    df = _bars(260)
    overlays = replace(ON, trend_filter=replace(ON.trend_filter, enabled=gate))
    spec = _spec(df, view=kline.strategy_view(df, strategy, overlays))
    stop, close = _line(spec, "ATR"), spec["c"]
    held = target_positions(df, strategy, overlays).tolist()
    hit = 0
    for i in range(1, len(df)):
        if held[i]:
            assert stop[i] is not None and close[i] >= stop[i], spec["t"][i]
        elif stop[i] is not None:
            assert held[i - 1] and close[i] < stop[i], f"{spec['t'][i]} 没跌破却画了止损线"
            hit += 1
    assert hit, "这段行情里一次都没触发，等于没测到"


def test_weekly_bars_aggregate_and_sit_on_the_last_trading_day():
    spec = _spec(_two_weeks(), freq="W")
    assert spec["t"] == ["2024-01-05", "2024-01-11"]
    assert (spec["o"], spec["h"], spec["l"], spec["c"]) == ([10, 14], [14, 18], [9, 13], [13.5, 17.5])
    assert spec["v"][0] == pytest.approx(1e6 * 10) and spec["a"][0] == pytest.approx(1e7 * 10)
    assert spec["p"][1] == pytest.approx(17.5 / 13.5 - 1, abs=1e-5)


@pytest.mark.parametrize("freq", ["M", "Y"])
def test_monthly_and_yearly_bars_land_on_the_last_trading_day(freq):
    spec = _spec(_two_weeks(), freq=freq)
    assert spec["t"] == ["2024-01-11"]
    assert (spec["o"], spec["h"], spec["l"], spec["c"]) == ([10], [18], [9], [17.5])


def test_a_week_without_trading_leaves_no_bar():
    df = prepare_bars(make_bars([dict(date=d, open=10, high=11, low=9, close=10.5, volume=1e6, amount=1e7)
                                 for d in ("2024-01-02", "2024-01-03", "2024-01-16", "2024-01-17")]))[0]
    assert _spec(df, freq="W")["t"] == ["2024-01-03", "2024-01-17"]


def test_the_periods_on_offer_and_an_unknown_one():
    assert [name for name, _ in kline.FREQS.values()] == ["日K", "周K", "月K", "年K"]
    with pytest.raises(ValueError, match="'H'"):
        _spec(_two_weeks(), freq="H")


def test_weekly_bars_show_the_daily_line_on_the_last_day_of_the_week():
    df = _bars()
    view = kline.strategy_view(df, MaCross(5, 15), OFF)
    day, week = _spec(df, view=view), _spec(df, freq="W", view=view)
    assert len(week["t"]) < 40
    by_day = dict(zip(day["t"], _line(day, "5 日")))
    assert _line(week, "5 日") == [by_day[t] for t in week["t"]]


def test_marks_on_the_same_day_share_one_mark_and_keep_every_line():
    df = _bars()
    buy, sell = df.index[100], df.index[110]
    marks = _spec(df, marks=[Mark(buy, "buy", "signal", "全市场扫描"), Mark(buy, "buy", "signal", "信号跟踪"),
                             Mark(buy, "buy", "own", "100 股"), Mark(sell, "sell", "signal", "信号跟踪")])["marks"]
    assert [(m["i"], m["side"], m["kind"], m["text"]) for m in marks] == [
        (100, "buy", "own", ["100 股"]), (100, "buy", "signal", ["全市场扫描", "信号跟踪"]),
        (110, "sell", "signal", ["信号跟踪"])]


def test_a_weekly_mark_lands_on_the_bar_that_contains_its_day():
    marks = _spec(_two_weeks(), freq="W", marks=[Mark(pd.Timestamp("2024-01-03"), "buy", "run", "周三"),
                                                 Mark(pd.Timestamp("2024-01-09"), "sell", "run", "周二")])["marks"]
    assert [(m["i"], m["text"]) for m in marks] == [(0, ["周三"]), (1, ["周二"])]


def test_marks_outside_the_bars_are_left_out_not_piled_on_the_edge():
    df = _bars()
    out = [df.index[0] - timedelta(days=9), df.index[-1] + timedelta(days=1)]
    assert _spec(df, marks=[Mark(d, "buy", "own", "x") for d in out])["marks"] == []


@pytest.mark.parametrize("since, start", [
    (None, 0), ("2024-01-04", 2), ("2024-01-06", 4), ("2023-06-01", 0), ("2024-02-01", 7)],
    ids=["没给", "那天有行情", "那天休市", "早于第一根", "晚于最后一根"])
def test_a_price_level_starts_on_the_day_it_took_effect(since, start):
    day = None if since is None else pd.Timestamp(since).date()
    [level] = _spec(_two_weeks(), levels=[Level("成本", 12.3456, palette.PRIMARY, day)])["levels"]
    assert level == {"name": "成本", "price": 12.346, "color": palette.PRIMARY, "from": start}


def test_the_chart_can_open_around_an_old_day():
    df = _bars()
    assert _spec(df)["around"] is None
    assert _spec(df, around=df.index[30].date())["around"] == 30
    assert _spec(df, around=df.index[-1].date() + timedelta(days=30))["around"] is None


def test_the_view_is_kept_until_the_stock_the_period_or_the_day_changes():
    df = _bars()
    same = {_spec(df)["id"], _spec(df, adjusted=False)["id"],
            _spec(df, view=kline.strategy_view(df, MaCross(5, 15), OFF),
                  marks=[Mark(df.index[3], "buy", "own", "x")])["id"]}
    assert len(same) == 1
    others = {_spec(df, freq="W")["id"], _spec(df, around=df.index[30].date())["id"],
              kline.spec(df, key="000333")["id"]}
    assert len(others | same) == 4


def test_the_legend_says_what_the_strategy_is_doing_now():
    df = _bars()
    held = pd.Series(False, index=df.index)

    def says(days: slice, value: bool) -> str:
        now = held.copy()
        now.iloc[days] = value
        return _spec(df, view=kline.StrategyView("双均线交叉", held=now))["state"]

    assert says(slice(150, None), True) == f"双均线交叉持有，{df.index[150]:%Y-%m-%d} 起"
    assert says(slice(100, 120), True) == f"双均线交叉空仓，{df.index[120]:%Y-%m-%d} 起"
    assert says(slice(0, 0), True) == "双均线交叉空仓", "从头到尾没变过，说不出是哪天开始的"
    assert _spec(df)["state"] == "" and _spec(df)["held"] == []


def test_the_spec_is_plain_json_even_with_gaps_or_no_bars():
    df = _bars()
    spec = _spec(df, view=kline.strategy_view(df, MaCross(5, 15), ON))
    json.dumps(spec, allow_nan=False)
    assert _line(spec, "15 日")[:14] == [None] * 14
    empty = _spec(df.iloc[:0], marks=[Mark(df.index[3], "buy", "own", "x")])
    assert empty["t"] == [] and empty["marks"] == []


def test_prices_keep_the_third_decimal_only_when_there_is_one():
    assert [kline.price_text(p) for p in (10.5, 20.125, 1526.75, 12.3456)] == ["10.50", "20.125", "1,526.75", "12.346"]
    assert kline.deal_text("2026-08-17", 1200, 10.5) == "2026-08-17　1,200 股 @ 10.50"


def test_the_marks_of_a_backtest_say_why_it_sold():
    head = "date,action,shares,price"
    rows = "2026-08-17,buy,1200,10.5{0}\n2026-08-20,sell,1200,11{1}\n"
    told = pd.read_csv(StringIO(f"{head},exit_reason\n" + rows.format(",", ",atr_stop")))
    plain = [("2026-08-17", "buy", "2026-08-17　1,200 股 @ 10.50"), ("2026-08-20", "sell", "2026-08-20　1,200 股 @ 11.00")]
    marks = kline.run_marks(told.itertuples())
    assert {m.kind for m in marks} == {"run"}
    assert [(f"{m.day:%Y-%m-%d}", m.side, m.text) for m in marks] == [
        plain[0], (*plain[1][:2], plain[1][2] + "　ATR 止损")]
    old = pd.read_csv(StringIO(f"{head}\n" + rows.format("", "")))
    assert [(f"{m.day:%Y-%m-%d}", m.side, m.text) for m in kline.run_marks(old.itertuples())] == plain, "没记的不猜"


def test_up_is_red_and_down_is_green():
    look = kline.theme()
    assert (look["up"], look["down"]) == (palette.UP, palette.DOWN)
    assert palette.STOP not in (palette.UP, palette.DOWN, palette.PRIMARY, palette.TEXT, palette.NEUTRAL)


def test_a_saved_page_needs_no_other_file():
    df = _bars()
    html = kline.page(_spec(df, marks=[Mark(df.index[3], "buy", "run", "</script>")]), "600519 双均线交叉", ASSETS)
    assert not re.search(r"<script[^>]+src=", html), "还要去读别的脚本，单独发给别人就打不开"
    assert html.count("</script>") == 2, "数据里的文字把脚本截断了"
    assert "createChart" in html and '"title": "600519 双均线交叉"' in html


def test_a_changed_host_page_is_noticed_when_saving(tmp_path):
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    with pytest.raises(ValueError, match="lightweight-charts"):
        kline.page(_spec(_bars()), "x", tmp_path)


def test_the_chart_takes_every_color_from_the_palette():
    for path in (Path(kline.__file__), ASSETS / "index.html", ASSETS / "kline.js"):
        assert re.findall(r"#[0-9A-Fa-f]{3,8}\b", path.read_text(encoding="utf-8")) == [], path.name
