"""「持仓与盈亏」页的持仓表，和首页上的那张小表。"""
import json
import re
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant.report import palette
from tests.conftest import app_module, click_row_button
from tests.test_dashboard_journal import jui
from tests.test_dashboard_stops import (CMB, HOME, MIDEA, MOUTAI, REPORT, _below, _calendar, _notices, _open, _prices,
                                        _table, _today, _trade, _weekday, root)

__all__ = ["root"]

LOG = "记账"
GREE, WULIANGYE, YANGTZE = ("000651", "格力电器"), ("000858", "五粮液"), ("600900", "长江电力")
UP, DOWN = palette.UP, palette.DOWN


def _frame(at: AppTest, column: str = "离止损%"):
    [frame] = [f for f in at.get("dataframe") if column in f.value.columns]
    return frame


def _colors(frame) -> list[dict[str, str]]:
    """每一行里上了颜色的格子。"""
    names, rows = list(frame.value.columns), [{} for _ in range(len(frame.value))]
    for cells, color in re.findall(r"([^{}]+)\{\s*color:\s*([^;}\s]+)", frame.proto.arrow_data.styler.styles):
        for row, column in re.findall(r"_row(\d+)_col(\d+)", cells):
            rows[int(row)][names[int(column)]] = color
    return rows


def _formats(frame) -> dict[str, str]:
    columns = json.loads(frame.proto.columns).items()
    return {name: fmt for name, c in columns if (fmt := (c.get("type_config") or {}).get("format"))}


def _widths(frame) -> dict[str, int | None]:
    return {name: c.get("width") for name, c in json.loads(frame.proto.columns).items()}


def _facts(at: AppTest) -> str:
    [row] = [b for e in at.get("html") if 'qd-facts-title">持仓<' in (b := e.proto.body)]
    return " ".join(re.sub(r"<[^>]+>", " ", row).split())


def _six(root: Path) -> list[str]:
    """六只票，返回该有的先后：跌破的、离止损近的，再是没填止损价的，亏得多的在前，没有行情的最后。"""
    for stock, stop, bought, now in ((CMB, None, 40.0, 39.0), (GREE, 30.0, 40.0, 41.0),
                                     (WULIANGYE, None, 120.0, 100.0), (MOUTAI, 1300.0, 1400.0, 1350.0),
                                     (MIDEA, 73.0, 75.0, 71.5)):
        _trade(root, stock, _weekday(3), price=bought, stop_plan=stop)
        _prices(root, stock, bought, now)
    _trade(root, YANGTZE, _weekday(3), price=25.0)
    return ["美的集团", "贵州茅台", "格力电器", "五粮液", "招商银行", "长江电力"]


def test_what_a_decision_needs_comes_before_what_was_written_down(root):
    """1024 宽的窗口放得下前七列，次序一动就有看不全的。"""
    _below(root)
    assert list(_frame(_open(root, REPORT)).value.columns) == [
        "代码", "名称", "最新价", "浮动盈亏", "盈亏%", "涨跌", "离止损%", "持有天数", "K线",
        "股数", "单位成本", "计划止损"]


def test_the_numbers_of_a_holding_bought_twice_on_an_ex_rights_day(root):
    """最后一天除权：价格少了 4.3%，复权之后只跌了不到 0.1%。"""
    _trade(root, MIDEA, _weekday(4), stop_plan=80.0, price=88.0)
    _trade(root, MIDEA, _weekday(2), stop_plan=78.0, price=86.0, shares=200.0)
    _prices(root, MIDEA, 88.0, 87.0, 86.0, 82.0, 78.5, factors=(1.0, 1.013, 1.013, 1.013, 1.0574))
    row = _table(_open(root, REPORT)).loc["000333"]
    # 买入花了 8,800 + 5 + 17,200 + 5 = 26,010，现在值 78.5 × 300 = 23,550
    assert row["浮动盈亏"] == pytest.approx(-2460.0)
    assert row["盈亏%"] == pytest.approx(-2460 / 26010 * 100)
    assert row["涨跌"] == pytest.approx((78.5 * 1.0574 / (82.0 * 1.013) - 1) * 100) and row["涨跌"] > -0.1
    assert row["计划止损"] == "75.66", "80 ÷ 1.0574，比另一笔折算后的 74.72 高"
    assert row["离止损%"] == pytest.approx((1 - 75.66 / 78.5) * 100)
    assert row["持有天数"] == (_today() - _weekday(4)).days
    assert row["股数"] == 300 and row["单位成本"] == pytest.approx(86.7)


def test_days_held_are_counted_like_the_days_of_a_closed_trade(root):
    _trade(root, MIDEA, _weekday(8), shares=200.0)
    _trade(root, MIDEA, _weekday(0), kind="sell", price=76.0)
    _prices(root, MIDEA, 75.0, 76.0)
    at = _open(root, REPORT)
    closed = _frame(at, "持仓天数").value
    assert _table(at).loc["000333", "持有天数"] == closed["持仓天数"].iloc[0] == (_today() - _weekday(8)).days


def test_money_goes_to_the_cent_and_shares_have_no_decimals(root):
    _trade(root, MIDEA, _weekday(3), shares=300.0, stop_plan=70.0)
    _trade(root, MIDEA, _weekday(1), kind="sell", price=76.0)
    _prices(root, MIDEA, 75.0, 76.0)
    at = _open(root, REPORT)
    held, closed = _formats(_frame(at)), _formats(_frame(at, "持仓天数"))
    log = _formats(_frame(_open(root, LOG), "stop_plan"))
    assert [held[c] for c in ("最新价", "浮动盈亏", "单位成本")] == ["%,.2f"] * 3
    assert [held[c] for c in ("盈亏%", "涨跌", "离止损%")] == ["%+.2f%%", "%+.2f%%", "%.2f%%"]
    assert [closed[c] for c in ("成本", "卖出净额", "盈亏")] == ["%,.2f"] * 3
    assert [log[c] for c in ("price", "amount", "fee", "tax", "stop_plan")] == ["%,.2f"] * 5
    assert held["股数"] == closed["股数"] == log["shares"] == "localized"
    assert _frame(at).value["股数"].tolist() == [200] and _frame(at, "持仓天数").value["股数"].dtype.kind == "i"


@pytest.mark.parametrize("prices, shown", [((71.5, 1688.88), "%,.2f"), ((71.5, 71.503), "%,.3f")])
def test_a_purchase_price_with_a_third_decimal_is_shown_in_full(root, prices, shown):
    """分几次成交的均价有三位小数：少显示一位，乘上股数就和金额对不上。"""
    for price in prices:
        _trade(root, MIDEA, _weekday(3), price=price)
    _trade(root, MIDEA, _weekday(1), kind="dividend", shares=None, price=None, amount=52.0)
    assert _formats(_frame(_open(root, LOG), "stop_plan"))["price"] == shown


NAN = float("nan")


@pytest.mark.parametrize("values, room_for", [
    ([-17.0] * 10 + [-1096844.84, -6.0], "-1,096,844.84"),
    ([1.0] * 9 + [1526.75, 1.0], "1,526.75"),
    ([NAN] * 7 + [1526.75], "1,526.75"),
    ([1.0] * 5 + [-1234567.5], "-1,234,567.50"),
    ([-17.0] * 8 + [-1096844.84, -6.0, -6.0], ""),
    ([-17.0] * 10 + [-1096844.84], ""),
    ([-17.0] * 8 + [-1096844.84, -6.0], ""),
    ([NAN, NAN, 1526.75], ""),
    ([], "")])
def test_a_number_the_table_does_not_measure_gets_enough_room(values, room_for):
    """表格只量前 9 行和最后一行，比平均长出一倍的也不算。放不下时 -1,096,844.84 会显示成 96,844.84。"""
    width = jui.number_width(values, "%,.2f")
    assert (width is None) if not room_for else width >= 8.4 * len(room_for) + 16


def test_long_numbers_in_the_middle_rows_have_room_in_all_three_tables(root):
    """十二只各买两百股、卖一百股；倒数第二只的数最大，三张表都量不到它那一行。"""
    for i in range(12):
        stock, lots = (f"0001{i:02d}", f"虚构{i}"), 1300 if i == 10 else 1
        _trade(root, stock, _weekday(30 - i), shares=200.0 * lots, price=10.0)
        _trade(root, stock, _weekday(12 - i), kind="sell", shares=100.0 * lots, price=9.0)
        _prices(root, stock, 8.0, 8.0 + i / 10)
    at = _open(root, REPORT)
    held, closed, log = _frame(at), _frame(at, "持仓天数"), _frame(_open(root, LOG), "stop_plan")
    assert held.value["代码"].iloc[10] == "000110" and closed.value["代码"].iloc[10] == "000110"
    for frame, name, text in ((held, "浮动盈亏", "-130,325.00"), (held, "股数", "130,000"),
                              (closed, "成本", "1,300,325.00"), (closed, "盈亏", "-131,202.50"),
                              (closed, "股数", "130,000"), (log, "amount", "2,600,000.00"), (log, "shares", "260,000")):
        assert (_widths(frame)[name] or 0) >= 8.4 * len(text) + 16, name
    assert _widths(held)["最新价"] is None and _widths(held)["持有天数"] is None, "放得下的要留给表格自己定，宽窗口里才会变宽"


def test_a_breach_is_painted_as_a_warning_and_the_rest_red_or_green(root):
    _below(root)
    _trade(root, MOUTAI, _weekday(2), price=1400.0, stop_plan=1200.0)
    _prices(root, MOUTAI, 1400.0, 1450.0, 1500.0)
    at = _open(root, REPORT)
    warn = app_module("theme").WARN
    assert _colors(_frame(at)) == [
        {"浮动盈亏": DOWN, "盈亏%": DOWN, "涨跌": DOWN, "离止损%": warn},
        {"浮动盈亏": UP, "盈亏%": UP, "涨跌": UP}]
    assert _colors(_frame(_open(root))) == [
        {"盈亏%": DOWN, "涨跌": DOWN, "离止损%": warn}, {"盈亏%": UP, "涨跌": UP}]


def test_a_close_right_at_the_stop_is_not_a_breach(root):
    _trade(root, MIDEA, _weekday(1), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 73.0)
    at = _open(root, REPORT)
    assert _table(at).loc["000333", "离止损%"] == 0 and "离止损%" not in _colors(_frame(at))[0]
    assert _notices(at) == []


def test_what_cannot_be_worked_out_is_left_blank(root):
    _trade(root, MIDEA, _weekday(1), stop_plan=73.0)
    _trade(root, CMB, _weekday(1), price=40.0)
    _prices(root, CMB, 41.0)
    frame = _frame(_open(root, REPORT))
    table = frame.value.set_index("代码")
    assert table.loc["000333", ["最新价", "浮动盈亏", "盈亏%", "涨跌", "离止损%"]].isna().all(), "没有行情，不能当成 0"
    assert table.loc["600036", ["涨跌", "离止损%"]].isna().all(), "只有一天的价格，也没填止损价"
    assert frame.proto.placeholder == "—" and _colors(frame)[1] == {}


def test_the_day_of_the_price_is_a_column_only_when_the_days_differ(root):
    _trade(root, MIDEA, _weekday(3))
    _trade(root, CMB, _weekday(3), price=40.0)
    _prices(root, MIDEA, 75.0, 74.0)
    _prices(root, CMB, 40.0, 41.0)
    assert "价格日期" not in _table(_open(root, REPORT)).columns
    _prices(root, CMB, 40.0, 41.0, until=_weekday(1))
    table = _table(_open(root, REPORT))
    assert table["价格日期"].to_dict() == {"000333": f"{_today()}", "600036": f"{_weekday(1)}"}
    assert table.columns[-1] == "价格日期"


def test_the_ones_that_need_a_decision_come_first(root):
    expected = _six(root)
    assert _table(_open(root, REPORT))["名称"].tolist() == expected


def test_a_holding_recorded_without_a_name_goes_by_its_code(root):
    _trade(root, ("000333", ""), _weekday(1))
    _prices(root, MIDEA, 75.0, 74.0)
    assert _frame(_open(root)).value["名称"].tolist() == ["000333"]


# 首页

def test_home_lists_the_five_to_look_at_first_and_says_how_many_there_are(root):
    expected = _six(root)
    at = _open(root)
    table = _frame(at).value
    assert list(table.columns) == ["名称", "最新价", "涨跌", "盈亏%", "离止损%", "K线"]
    assert table["名称"].tolist() == expected[:5]
    assert _facts(at).startswith("持仓 共 6 只，上面是最该看的 5 只 市值"), _facts(at)
    [more] = [el.proto.page for el in at.main.get("page_link") if el.proto.label == "持仓明细"]
    assert more == "positions"


def test_five_are_not_called_a_selection(root):
    _six(root)
    _trade(root, YANGTZE, _weekday(0), kind="sell", price=25.0)
    at = _open(root)
    assert len(_frame(at).value) == 5 and _facts(at).startswith("持仓 5 只 市值"), _facts(at)


def test_a_chart_is_one_click_away_and_flipping_goes_on_past_the_five(root):
    expected = _six(root)
    at = click_row_button(_open(root), "K线", 1, "看图")
    assert not at.exception, at.exception
    assert at.query_params["symbol"] in ("600519", ["600519"])
    came_from = at.session_state[app_module("chart_link").LIST_KEY]
    assert came_from.title == "当前持仓"
    codes = {name: code for code, name in (MIDEA, MOUTAI, GREE, WULIANGYE, CMB, YANGTZE)}
    assert list(came_from.symbols) == [codes[name] for name in expected]


def test_old_prices_on_the_home_page_lose_red_and_green_but_a_breach_stays_marked(root):
    _calendar(root)
    _trade(root, MIDEA, _weekday(12), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 72.0, 71.5, until=_weekday(10))
    assert _colors(_frame(_open(root))) == [{"离止损%": app_module("theme").WARN}]


def test_home_shows_no_table_of_dashes_when_there_are_no_prices(root):
    _trade(root, MIDEA, _weekday(3), stop_plan=73.0)
    at = _open(root)
    assert not at.get("dataframe") and "算不出市值与浮动盈亏" in _facts(at)


@pytest.mark.parametrize("page", [HOME, REPORT])
def test_a_sale_without_a_purchase_is_not_listed_as_a_holding(root, page):
    _trade(root, CMB, _weekday(1), kind="sell", price=40.0)
    _trade(root, MIDEA, _weekday(2))
    _prices(root, MIDEA, 75.0, 74.0)
    _prices(root, CMB, 40.0, 41.0)
    at = _open(root, page)
    assert _frame(at).value["名称"].tolist() == ["美的集团"]
    said = [n for n in _notices(at) if "招商银行（600036）" in n]
    assert len(said) == (page == REPORT), said


def test_the_number_columns_are_numbers_so_the_header_sorts_them(root):
    _six(root)
    table = _frame(_open(root, REPORT)).value
    for name in ("最新价", "浮动盈亏", "盈亏%", "涨跌", "离止损%", "持有天数", "股数", "单位成本"):
        assert pd.api.types.is_numeric_dtype(table[name]), name
