import json
import math
import re
import shutil
from dataclasses import fields
from pathlib import Path

import pandas as pd
import pytest
from streamlit.proto.WidgetStates_pb2 import WidgetState
from streamlit.testing.v1 import AppTest

from quant.backtest.portfolio import OpenTrade, Trade
from quant.report import fmt
from quant.report.metrics import compute_metrics, window
from tests.conftest import app_module, copy_app, goto_page, path_to_element

ROOT = Path(__file__).resolve().parent.parent
PAGE = "回测报告"
OLD, MID, NEW = "ma_cross_20260901_100000", "donchian_20260902_100000", "tsmom_20260903_100000"


def _curve(first: str, last: str, growth: float) -> pd.Series:
    days = pd.bdate_range(first, last)
    return pd.Series([500_000 * (1 + growth * i / (len(days) - 1) + 0.03 * math.sin(i / 9)) for i in range(len(days))],
                     index=days).round(4)


def _saved(root: Path, name: str, *, stocks=("600519", "000333"), first="2022-01-04", last="2023-12-29",
           growth=0.1, picked=None, leave_out=()) -> dict:
    """存一次虚构的回测，和脚本存下的文件一样。leave_out 里的文件不存，用来装成较早的回测。"""
    run = root / "output" / name
    run.mkdir(parents=True)
    equity = _curve(first, last, growth)
    hold = _curve(first, last, growth * 2) / 500_000
    days = equity.index
    trades = [Trade(stocks[0], "buy", days[10], 10.0, 1000, 5.0),
              Trade(stocks[1], "buy", days[12], 20.0, 500, 5.0),
              Trade(stocks[0], "sell", days[40], 11.0, 1000, 5.0, 5.5, 984.5, (days[40] - days[10]).days, "atr_stop")]
    left = [OpenTrade(stocks[1], days[12], 500, 21.0, 495.0)]
    metrics = {**compute_metrics(equity, trades), "period": [first, last],
               "benchmarks": {"hold": {"total_return": float(hold.iloc[-1] / hold.iloc[0] - 1)}, "index": None}}
    (run / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "config_snapshot.json").write_text(json.dumps({
        "universe": list(stocks), "pool_source": "custom", "range": picked or {"start": None, "end": None},
        "strategies": {"ma_cross": {"fast": 10, "slow": 30}, "tsmom": {"lookback": 250}},
        "overlays": {"trend_filter": {"enabled": True, "n": 200}, "atr_stop": {"enabled": False, "n": 20, "k": 3.0}},
    }), encoding="utf-8")
    equity.rename("equity").to_csv(run / "equity.csv")
    pd.DataFrame({"hold": hold}).rename_axis("date").to_csv(run / "benchmarks.csv")
    pd.DataFrame([vars(t) for t in trades], columns=[f.name for f in fields(Trade)]).to_csv(
        run / "trades.csv", index=False)
    pd.DataFrame([vars(t) for t in left], columns=[f.name for f in fields(OpenTrade)]).to_csv(
        run / "open_trades.csv", index=False)
    for missing in leave_out:
        (run / missing).unlink()
    return metrics


def _open(root: Path) -> AppTest:
    (root / "config").mkdir(exist_ok=True)
    shutil.copy(ROOT / "config" / "settings.yaml", root / "config")
    at = goto_page(AppTest.from_file(str(copy_app(root)), default_timeout=30).run(), PAGE)
    assert not at.exception, at.exception
    return at


def _select(at: AppTest, rows=None, cell: int | None = None, column: str = "总收益") -> AppTest:
    """AppTest 点不了表格，照前端的格式塞一份选择：rows 是勾着的行，不给就是没动过勾；cell 是选中的那一格。"""
    states = at._tree.get_widget_states()
    state: WidgetState = states.widgets.add()
    state.id = at.get("dataframe")[0].proto.id
    state.string_value = json.dumps({"selection": {
        "rows": list(_ticked(at) if rows is None else rows), "columns": [],
        "cells": [] if cell is None else [[cell, column]]}})
    at._run(widget_state=states)
    assert not at.exception, at.exception
    return at


def _ticked(at: AppTest) -> list[int]:
    return at.session_state["bt_runs"]["selection"]["rows"]


def _cell(at: AppTest) -> list[tuple[int, str]]:
    return at.session_state["bt_runs"]["selection"]["cells"]


def _blob(at: AppTest) -> str:
    return "\n".join(b for e in at.get("html") if not (b := e.proto.body).lstrip().startswith("<style>"))


def _titles(at: AppTest) -> list[str]:
    """标题和它旁边的灰字连起来：报告那一节就是 fmt.run_label 的样子，策略在标题里，跑的时间在灰字里。"""
    heads = re.findall(r'<div class="qd-section">([^<]*)(?:<span class="qd-section-note">([^<]*)</span>)?', _blob(at))
    return [" ".join(filter(None, parts)) for parts in heads]


def _pair(at: AppTest) -> list[str]:
    """甲、乙两行各自的第一项：策略和跑的时间。"""
    assert _titles(at)[0] == "两次并排比", _titles(at)
    return re.findall(r'</span>[甲乙]</span><span class="qd-pair-parts"><span[^>]*>([^<]*)', _blob(at))


def _table(at: AppTest) -> dict[str, list[str]]:
    [table] = re.findall(r'<table class="qd-compare">.*?</table>', _blob(at), re.S)
    rows = re.findall(r'<tr><th class="qd-compare-label">([^<]+).*?</th>(.*?)</tr>', table, re.S)
    return {label: re.findall(r'<td class="qd-compare-value"[^>]*>([^<]*)', cells) for label, cells in rows}


def _heads(at: AppTest) -> list[str]:
    return re.findall(r'<th class="qd-compare-head">([^<]*)', _blob(at))


def test_the_newest_run_is_open_from_the_start_right_under_the_table(tmp_path):
    for name in (OLD, MID, NEW):
        _saved(tmp_path, name)
    at = _open(tmp_path)
    table = at.get("dataframe")[0]
    assert table.value["跑的时间"].tolist() == ["2026-09-03 10:00", "2026-09-02 10:00", "2026-09-01 10:00"]
    assert _ticked(at) == [0] and _titles(at)[0] == fmt.run_label(NEW)
    folded = [any(getattr(n, "type", "") == "expander" for n in path_to_element(at, e))
              for e in (table, at.button("bt_form_start"))]
    assert folded == [False, True], "表不收在折叠区里，表单收着"
    assert [s.label for s in at.main.selectbox] == ["策略"], "页面上只剩表单里的那个下拉框"
    head = f'<div class="qd-section">{fmt.run_strategy(NEW)}<span class="qd-section-note">{fmt.run_time(NEW)}</span>'
    order = [e for e in at.main if e is table or head in getattr(e.proto, "body", "")]
    assert len(order) == 2 and order[0] is table


def test_the_table_scrolls_inside_itself_once_there_are_many_runs(tmp_path, monkeypatch):
    from tests.test_dashboard_visual import _captured_tables

    for day in range(1, 8):
        _saved(tmp_path, f"ma_cross_2026090{day}_100000")
    [height] = [k["height"] for d, k in _captured_tables(tmp_path, PAGE, monkeypatch) if "跑的时间" in d.columns]
    assert 200 <= height <= 300, "再高的话，选中一行还要滚很远才看得到报告"


def test_every_number_in_the_table_sorts_as_a_number(tmp_path):
    _saved(tmp_path, OLD, growth=0.05)
    _saved(tmp_path, NEW, growth=1.2)
    table = _open(tmp_path).get("dataframe")[0].value
    for name in ("总收益", "同期等权持有", "最大回撤", "夏普", "交易次数"):
        assert pd.api.types.is_numeric_dtype(table[name]), name
        assert name in fmt.runs_column_config(), name
    assert table["总收益"].iloc[0] > 100 > table["总收益"].iloc[1] > 0, "按百分点存"


def test_clicking_a_row_opens_that_report_even_while_another_is_ticked(tmp_path):
    for name in (OLD, MID, NEW):
        _saved(tmp_path, name)
    at = _select(_open(tmp_path), rows=[0], cell=2)
    assert _titles(at)[0] == fmt.run_label(OLD) and _ticked(at) == [2]


def test_two_ticks_are_compared_and_a_third_replaces_the_later_one(tmp_path):
    for name in (OLD, MID, NEW):
        _saved(tmp_path, name)
    at = _select(_open(tmp_path), rows=[0, 2])
    assert _pair(at) == [fmt.run_label(NEW), fmt.run_label(OLD)]
    at = _select(at, rows=[0, 1, 2])
    assert _pair(at) == [fmt.run_label(NEW), fmt.run_label(MID)] and _ticked(at) == [0, 1]
    at = _select(at, rows=[1])
    assert _titles(at)[0] == fmt.run_label(MID)


def test_another_pair_can_be_picked_after_unticking_the_one_that_was_open(tmp_path):
    for name in (OLD, MID, NEW):
        _saved(tmp_path, name)
    at = _select(_select(_open(tmp_path), cell=2), rows=[], cell=0, column="策略")
    assert _titles(at)[0] == fmt.run_label(OLD), "勾全去掉时浏览器会自己选中第一格，不算点了第一行"
    assert _ticked(at) == [] and _cell(at) == [], "勾不补回去；选中的格子要清掉，不然再点那一格没有反应"
    at = _select(at, rows=[1])
    assert _titles(at)[0] == fmt.run_label(MID) and _ticked(at) == [1]
    assert _pair(_select(at, rows=[0, 1])) == [fmt.run_label(MID), fmt.run_label(NEW)]


def test_a_cell_left_selected_is_not_a_click_when_another_row_is_ticked(tmp_path):
    for name in (OLD, MID, NEW):
        _saved(tmp_path, name)
    at = _select(_open(tmp_path), cell=1)
    assert _cell(at) == [(1, "总收益")], "选中的格子留着，方向键才能接着往下翻"
    at = _select(at, cell=1, column="夏普")
    assert _titles(at)[0] == fmt.run_label(MID)
    at = _select(at, rows=[1, 2], cell=1, column="夏普")
    assert _pair(at) == [fmt.run_label(MID), fmt.run_label(OLD)]
    assert _cell(at) == [], "并排比的时候再点那一格，要能回到只看那一次"
    assert _titles(_select(at, cell=1, column="夏普"))[0] == fmt.run_label(MID)


def test_the_first_tick_stays_first_wherever_it_sits_in_the_table(tmp_path):
    for name in (OLD, NEW):
        _saved(tmp_path, name)
    at = _select(_select(_open(tmp_path), cell=1), rows=[0, 1])
    assert _pair(at) == [fmt.run_label(OLD), fmt.run_label(NEW)]


@pytest.mark.parametrize("shown, before, now, then", [
    ("", ("", ""), ("c", ""), ("c", "c", "")),
    ("c", ("c", ""), ("ac", ""), ("ca", "ca", "")),
    ("a", ("a", ""), ("ac", ""), ("ac", "ac", "")),
    ("ca", ("ac", ""), ("abc", ""), ("cb", "cb", "")),
    ("ca", ("ac", ""), ("a", ""), ("a", "a", "")),
    ("ca", ("ac", ""), ("", ""), ("c", "", "")),
    ("c", ("", ""), ("a", ""), ("a", "a", "")),
    ("ca", ("ca", ""), ("ac", "b"), ("b", "b", "b")),
    ("ca", ("ca", ""), ("ac", "a"), ("a", "a", "a")),
    ("c", ("c", ""), ("", "a"), ("c", "", "")),
    ("c", ("c", "c"), ("ac", "c"), ("ca", "ca", "")),
    ("c", ("c", "c"), ("c", ""), ("c", "c", "")),
])
def test_what_a_tick_or_a_click_means(tmp_path, shown, before, now, then):
    """每一项是（勾着的行, 选中的格子在哪一行）；then 是（要看的, 该留的勾, 该留的格子）。"""
    def marks(ticked, cell):
        return list(ticked), [(name, "总收益") for name in cell]

    _open(tmp_path)
    got, (ticked, cells) = app_module("backtest_runs").choose(list(shown), marks(*before), marks(*now))
    assert ("".join(got), "".join(ticked), "".join(name for name, _ in cells)) == then


def test_a_run_that_just_finished_takes_over(tmp_path):
    _saved(tmp_path, OLD)
    _saved(tmp_path, MID)
    at = _select(_open(tmp_path), cell=1)
    assert _titles(at)[0] == fmt.run_label(OLD)
    _saved(tmp_path, NEW)
    at.run()
    assert _titles(at)[0] == fmt.run_label(NEW) and _ticked(at) == [0]
    at = _select(at, cell=2)
    assert _titles(at.run())[0] == fmt.run_label(OLD), "只抢这一次，之后听用户的"


def test_a_click_is_never_overruled_by_a_run_that_finishes_meanwhile(tmp_path):
    _saved(tmp_path, OLD)
    _saved(tmp_path, MID)
    at = _open(tmp_path)
    _saved(tmp_path, NEW)
    at = _select(at, rows=[0], cell=1)
    assert _titles(at)[0] == fmt.run_label(OLD), "用户点的是他看到的那张表的第 2 行"
    assert _ticked(at) == [2], "表里多了一行，勾要跟着挪"


def test_coming_back_from_another_page_shows_the_same_pair(tmp_path):
    for name in (OLD, MID, NEW):
        _saved(tmp_path, name)
    at = _select(_open(tmp_path), rows=[0, 2])
    at = goto_page(goto_page(at, "信号池"), PAGE)
    assert not at.exception and _pair(at) == [fmt.run_label(NEW), fmt.run_label(OLD)] and _ticked(at) == [0, 2]


def test_a_deleted_run_falls_back_to_what_is_left(tmp_path):
    _saved(tmp_path, OLD)
    _saved(tmp_path, NEW)
    at = _select(_open(tmp_path), cell=1)
    shutil.rmtree(tmp_path / "output" / OLD)
    assert _titles(at.run())[0] == fmt.run_label(NEW) and _ticked(at) == [0] and not at.exception


def test_the_pair_shows_the_same_numbers_as_the_two_reports(tmp_path):
    a = _saved(tmp_path, OLD, growth=0.05)
    b = _saved(tmp_path, NEW, growth=0.3)
    at = _select(_open(tmp_path), rows=[0, 1])
    got = _table(at)
    assert _heads(at) == ["甲", "乙", "乙比甲"] and list(got) == list(fmt.METRIC_LABELS.values())
    for key, label in fmt.METRIC_LABELS.items():
        assert got[label] == [fmt.fmt_metric(key, b[key]), fmt.fmt_metric(key, a[key]),
                              fmt.metric_gap(key, b[key], a[key])[0]], label
    assert "两次是同一批，共 2 只" in _blob(at) and "2022-01-04 至 2023-12-29" in _blob(at)
    assert "qd-notice" not in _blob(at) and not at.warning, "股票和区间都一样，没有要提醒的"

    [chart] = at.get("plotly_chart")
    figure = json.loads(chart.proto.spec)
    assert [t["name"] for t in figure["data"]] == ["甲 时序动量"] * 2 + ["乙 双均线交叉"] * 2
    assert "bt_form_again" not in [b.key for b in at.button], "两次一起看时没有“重跑这次”"


def test_the_same_settings_are_greyed_out_and_the_different_ones_are_not(tmp_path):
    _saved(tmp_path, OLD)
    _saved(tmp_path, NEW, picked={"start": "2022-01-04", "end": None})
    blob = _blob(_select(_open(tmp_path), rows=[0, 1]))
    for text in ("A 组 · 指定的 2 只", "趋势过滤 200 日", "止损 关"):
        assert blob.count(f'<span class="qd-pair-same">{text}</span>') == 2, text
    for text in ("2022-01-04 起", "回看天数 250", "短均线 10、长均线 30"):
        assert f"<span>{text}</span>" in blob, text


def test_the_pair_is_called_by_the_same_group_letters_as_the_table(tmp_path):
    for name, stock in ((OLD, "600519"), (MID, "600036"), (NEW, "601318")):
        _saved(tmp_path, name, stocks=(stock, "000333"))
    at = _select(_open(tmp_path), rows=[0, 1])
    letters = [text[:3] for text in at.get("dataframe")[0].value["股票"]]
    assert letters == ["C 组", "B 组", "A 组"]
    assert re.findall(r"<span>([A-Z] 组)", _blob(at)) == ["C 组", "B 组"], "只拿这两次来编号就成了 A、B"


@pytest.mark.parametrize("other, said", [
    (("600519", "600036"), ["两次的股票不是同一批，收益不能直接比", "只有甲有的：600036", "只有乙有的：000333"]),
    (("600519", "000333", "600036"), ["只有甲有的：600036。"]),
], ids=["各有一只不同", "多一只"])
def test_different_stocks_are_spelled_out(tmp_path, other, said):
    _saved(tmp_path, OLD, stocks=("600519", "000333"))
    _saved(tmp_path, NEW, stocks=other)
    text = re.sub(r"<[^>]+>", "", _blob(_select(_open(tmp_path), rows=[0, 1])))
    for part in said:
        assert part in text, text
    assert ("只有乙有的" in text) == any("只有乙有的" in part for part in said)


def test_a_long_list_of_different_stocks_is_cut_and_counted(tmp_path):
    _saved(tmp_path, OLD, stocks=("600519", "000333"))
    _saved(tmp_path, NEW, stocks=("600519", "000333", *(f"60010{i}" for i in range(9))))
    text = re.sub(r"<[^>]+>", "", _blob(_select(_open(tmp_path), rows=[0, 1])))
    assert "600107 等 9 只。" in text and "600108" not in text


def test_stocks_nobody_recorded_are_not_claimed_to_be_the_same(tmp_path):
    _saved(tmp_path, OLD, leave_out=["config_snapshot.json"])
    _saved(tmp_path, NEW)
    blob = _blob(_select(_open(tmp_path), rows=[0, 1]))
    assert "不知道两次是不是同一批" in blob and "两次是同一批" not in blob


def test_different_periods_are_compared_over_the_part_they_share(tmp_path):
    _saved(tmp_path, OLD, first="2022-01-04", last="2023-06-30", growth=0.2)
    _saved(tmp_path, NEW, first="2022-06-01", last="2023-12-29", growth=0.1)
    at = _select(_open(tmp_path), rows=[0, 1])
    assert re.findall(r'<div class="(qd-notice[^"]*)">([^<]*)', _blob(at)) == [
        ("qd-notice qd-notice-plain", "两次的区间不一样，下面只算都有的这一段：2022-06-01 至 2023-06-30。")], \
        "已经只算共同的那段了，是说明，不是警告"
    want = [compute_metrics(window(curve, "2022-06-01", "2023-06-30"), [])["total_return"]
            for curve in (_curve("2022-06-01", "2023-12-29", 0.1), _curve("2022-01-04", "2023-06-30", 0.2))]
    assert _table(at)["总收益率"][:2] == [fmt.fmt_metric("total_return", x) for x in want]
    # 甲在共同区间里卖出过一笔，乙那一笔在更早的时候就卖了。
    assert _table(at)["交易次数"] == ["1", "0", "-1"]
    years = at.get("dataframe")[1].value
    assert years["year"].tolist() == ["2022（6 月 1 日起）", "2023（到 6 月 30 日）"]
    assert years["gap"].tolist() == pytest.approx((years["strategy_b"] - years["strategy_a"]).tolist())


def test_periods_that_do_not_overlap_are_never_subtracted(tmp_path):
    _saved(tmp_path, OLD, first="2019-01-02", last="2021-12-31")
    _saved(tmp_path, NEW, first="2022-01-04", last="2023-12-29")
    at = _select(_open(tmp_path), rows=[0, 1])
    blob = _blob(at)
    assert "两次的区间没有重合" in blob and "数字不能直接比" in blob
    assert _heads(at) == ["甲", "乙"] and {len(v) for v in _table(at).values()} == {2}
    assert len(at.get("plotly_chart")) == 1 and "乙比甲" not in blob
    assert len(at.get("dataframe")) == 1 and "分年度收益" not in _titles(at)


def test_a_run_without_daily_values_cannot_be_compared_and_says_what_to_do(tmp_path):
    _saved(tmp_path, OLD, leave_out=["equity.csv"])
    _saved(tmp_path, NEW)
    at = _select(_open(tmp_path), rows=[0, 1])
    assert _titles(at) == ["两次并排比"] and "重跑它" in at.info[0].value
    assert not at.get("plotly_chart") and "qd-compare" not in _blob(at)


def test_less_than_a_year_says_why_there_is_no_yearly_rate(tmp_path):
    for name in (OLD, NEW):
        _saved(tmp_path, name, first="2023-01-03", last="2023-06-30")
    at = _open(tmp_path)
    assert ('<div class="qd-metric-label">年化收益率</div><div class="qd-metric-value">—</div>'
            '<div class="qd-metric-sub">不满一年，不折算</div></div>') in _blob(at)
    at = _select(at, rows=[0, 1])
    assert _table(at)["年化收益率"] == [fmt.MISSING] * 3 and "不满一年，不折算" in _blob(at)


def test_a_run_that_never_traded_can_be_compared_too(tmp_path):
    _saved(tmp_path, OLD)
    _saved(tmp_path, NEW)
    for name in ("trades.csv", "open_trades.csv"):
        file = tmp_path / "output" / NEW / name
        file.write_text(file.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    got = _table(_select(_open(tmp_path), rows=[0, 1]))
    assert got["交易次数"][:2] == ["0", "1"] and got["胜率"][:2] == [fmt.MISSING, "100.00%"], got


def test_the_yearly_table_adds_up_to_the_total(tmp_path):
    metrics = _saved(tmp_path, NEW, first="2021-04-01", last="2023-09-28")
    at = _open(tmp_path)
    years = at.get("dataframe")[1].value
    assert "分年度收益" in _titles(at)
    assert list(years.columns) == ["year", "strategy", "benchmark", "excess", "max_drawdown"]
    assert years["year"].tolist() == ["2021（4 月 1 日起）", "2022", "2023（到 9 月 28 日）"]
    # 表里的数已经四舍五入到 0.01 个百分点，三年连乘最多差 0.0002。
    assert (years["strategy"] / 100 + 1).prod() - 1 == pytest.approx(metrics["total_return"], abs=2e-4)
    assert (years["excess"] - (years["strategy"] - years["benchmark"])).abs().max() < 1e-9
    assert (years["max_drawdown"] <= 0).all()


def test_an_older_run_still_gets_its_years_but_no_made_up_benchmark(tmp_path):
    _saved(tmp_path, NEW, leave_out=["benchmarks.csv", "open_trades.csv"])
    at = _open(tmp_path)
    years = at.get("dataframe")[1]
    assert years.value["benchmark"].isna().all() and years.value["excess"].isna().all()
    assert years.value["strategy"].notna().all() and years.proto.placeholder == fmt.MISSING
    trades = at.get("dataframe")[2].value
    assert trades["pnl"].isna().tolist() == [True, False], "没有存浮动盈亏的，没卖的那笔不编一个"


def test_an_older_run_takes_its_period_from_the_daily_values(tmp_path):
    metrics = _saved(tmp_path, NEW)
    del metrics["period"]
    (tmp_path / "output" / NEW / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    at = _open(tmp_path)
    assert at.get("dataframe")[0].value["区间"].tolist() == ["2022-01 ~ 2023-12"]
    assert "2022-01-04 至 2023-12-29" in _blob(at)


def test_the_report_calls_its_stocks_by_the_letter_in_the_table(tmp_path):
    for name, stock in ((OLD, "600519"), (MID, "600036"), (NEW, "601318")):
        _saved(tmp_path, name, stocks=(stock, "000333"))
    at = _open(tmp_path)
    for row, letter in enumerate("CBA"):
        at = _select(at, cell=row)
        assert at.get("dataframe")[0].value["股票"][row].startswith(f"{letter} 组")
        assert f"{letter} 组 · 指定的 2 只：" in _blob(at)


def test_a_run_without_daily_values_has_no_yearly_table(tmp_path):
    _saved(tmp_path, NEW, leave_out=["equity.csv", "benchmarks.csv", "open_trades.csv", "config_snapshot.json"])
    at = _open(tmp_path)
    assert "分年度收益" not in _titles(at) and "交易明细" in _titles(at)


def test_each_trade_is_one_row_with_both_ends_and_the_reason(tmp_path):
    _saved(tmp_path, NEW)
    trades = _open(tmp_path).get("dataframe")[2].value
    left, done = trades.to_dict("records")
    assert (left["symbol"], left["sell_date"], left["exit_reason"]) == ("000333", "还没卖", fmt.MISSING)
    assert left["pnl"] == 495.0 and left["return"] == pytest.approx(495 / 10_005 * 100)
    assert left["holding_days"] == (pd.Timestamp("2023-12-29") - pd.Timestamp(left["buy_date"])).days
    assert (done["symbol"], done["buy_date"], done["exit_reason"]) == ("600519", "2022-01-18", "ATR 止损")
    assert (done["buy_price"], done["sell_price"], done["shares"], done["pnl"]) == (10.0, 11.0, 1000, 984.5)
    assert done["holding_days"] == (pd.Timestamp(done["sell_date"]) - pd.Timestamp(done["buy_date"])).days


def test_the_two_run_tables_never_show_paths_or_keys(tmp_path):
    _saved(tmp_path, OLD, stocks=("600519", "600036"))
    _saved(tmp_path, NEW)
    at = _select(_open(tmp_path), rows=[0, 1])
    text = re.sub(r"<[^>]+>", "", _blob(at)) + at.get("dataframe")[0].value.to_csv()
    for leaked in ("ma_cross", "tsmom", "atr_stop", "trend_filter", "nan", "None", ".csv", str(tmp_path)):
        assert leaked not in text, leaked
