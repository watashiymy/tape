import json
import re

import pandas as pd
import pytest
import yaml
from streamlit.testing.v1 import AppTest

from quant.config import load_settings
from quant.data.cache import BarCache
from quant.report import fmt
from tests.conftest import app_module, element_path, goto_page, select_in_table, sits_on_the_right
from tests.test_kline_page import (CHANNEL_LINES, CROSS_LINES, DAYS, LAST, _bars, _config, _html, _lines, _open,
                                   _picked, _press, _scan, _signals, _spec, _strategy, _warnings)

PAGE = "信号"
DAY, BEFORE = f"{LAST:%Y-%m-%d}", f"{DAYS[-2]:%Y-%m-%d}"
SCANNED = (f"{DAY},000333,某股甲,donchian,72.5,3.1,1200000000,2.4\n"
           f"{DAY},600036,某股乙,ma_cross,38.0,-0.9,900000000,1.6\n"
           f"{DAY},000333,某股甲,ma_cross,72.5,3.1,1200000000,2.4\n"
           f"{DAY},000651,某股丙,donchian,41.0,1.5,10500000000,2.1\n")
STOCKS = ("000333", "600036", "000651")


@pytest.fixture
def scanned(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, *STOCKS)
    _scan(tmp_path, SCANNED)
    return tmp_path


def _view(at: AppTest) -> str:
    return at.button_group(key="signals_view").value


def _set(at: AppTest, key: str, value: str) -> AppTest:
    at = at.button_group(key=key).set_value(value).run()
    assert not at.exception, at.exception
    return at


def _to(at: AppTest, view: str) -> AppTest:
    return _set(at, "signals_view", view)


def _table(at: AppTest) -> pd.DataFrame:
    value = at.get("dataframe")[0].value
    return getattr(value, "data", value)


def _symbols(at: AppTest) -> list[str]:
    return _table(at)["symbol"].tolist()


def _colors(at: AppTest, column: str) -> list[str | None]:
    """画出来的表里，这一列每一格的字色。"""
    table, styler = _table(at), at.get("dataframe")[0].proto.arrow_data.styler
    ids = [f"T_{styler.uuid}_row{i}_col{list(table.columns).index(column)}" for i in range(len(table))]
    rules = {name.strip().lstrip("#"): body for names, body in re.findall(r"([^{}]+){([^}]*)}", styler.styles)
             for name in names.split(",")}
    return [m and m.group(1) for m in (re.search(r"color:\s*(#\w+)", rules.get(i, "")) for i in ids)]


def _header(at: AppTest, column: str) -> str:
    return json.loads(at.get("dataframe")[0].proto.columns)[column]["label"]


def _chosen(at: AppTest) -> dict:
    return at.session_state[f"signals_list_{_view(at)}"]["selection"]


def _now(at: AppTest) -> tuple:
    """图上是哪只、清单里打勾的是第几行。"""
    chosen = _chosen(at)
    assert not chosen["columns"] and all(row == chosen["rows"][0] for row, _ in chosen["cells"]), chosen
    return _picked(at), chosen["rows"][0]


def _click(at: AppTest, row: int, column: str = "name") -> AppTest:
    at = select_in_table(at, rows=_chosen(at)["rows"], cells=[(row, column)])
    assert not at.exception, at.exception
    return at


def _sort(at: AppTest, column: str) -> AppTest:
    at = select_in_table(at, rows=_chosen(at)["rows"], cells=_chosen(at)["cells"], columns=[column])
    assert not at.exception, at.exception
    return at


def _pager(at: AppTest) -> str:
    return _html(at, "qd-pager").removeprefix('<div class="qd-pager">').removesuffix("</div>")


def _switch(at: AppTest):
    [found] = [b for b in at.button_group if b.key.startswith("signals_shown_")] or [None]
    return found


def _said(at: AppTest) -> str:
    return "\n".join([*(m.value for m in at.main.markdown), *(i.value for i in at.main.info),
                      *(c.value for c in at.main.caption)])


def _entry(at: AppTest) -> tuple:
    """点“记一笔”之后，表单里的代码、方向和来源。"""
    at = goto_page(_press(at, "signals_record"), "记账")
    assert not at.exception, at.exception
    jui = app_module("journal_ui")
    return (at.text_input(key=jui.SYMBOL_KEY).value, at.button_group(key=jui.KIND_KEY).value,
            at.selectbox(key=jui.SOURCE_KEY).value)


def _big(at: AppTest) -> AppTest:
    at = goto_page(_press(at, "signals_open"), "个股K线")
    assert not at.exception, at.exception
    return at


def _universe(root) -> tuple:
    return load_settings(root / "config" / "settings.yaml").universe


def test_the_list_is_on_the_left_and_the_chart_on_the_right(scanned):
    at = _open(scanned, PAGE)
    assert _view(at) == "scan" and _symbols(at) == list(STOCKS)
    assert _now(at) == ("000333", 0) and _pager(at) == "1 / 3"
    assert _spec(at)["id"].startswith("000333:") and DAY in _html(at, "qd-list-head")
    left, right = (next(b for b in element_path(at, key) if getattr(b, "type", "") == "column")
                   for key in ("signals_next", "signals_open"))
    assert left is not right and at.get("dataframe")[0] in left.children.values()


@pytest.mark.parametrize("column", ["name", "amount", "symbol"])
def test_clicking_anywhere_in_a_row_brings_up_its_chart(scanned, column):
    at = _click(_open(scanned, PAGE), 2, column)
    assert _now(at) == ("000651", 2) and _pager(at) == "3 / 3"
    assert _chosen(at)["cells"] == [(2, column)], "光标要留在点的那一格"
    assert _now(_click(at, 0, column)) == ("000333", 0)


def test_the_circle_at_the_far_left_works_too(scanned):
    at = select_in_table(_click(_open(scanned, PAGE), 1), rows=[2], cells=[(1, "name")])
    assert _now(at) == ("000651", 2)
    assert _chosen(at)["cells"] == [(2, "name")], "光标不跟过去的话，按 ↓ 会从原来那行往下走"


def test_the_buttons_flip_through_the_list_and_the_tick_follows(scanned):
    at = _open(scanned, PAGE)
    assert [at.button(key=k).proto.shortcut for k in ("signals_prev", "signals_next")] == ["left", "right"]
    assert at.button(key="signals_prev").disabled
    assert at.button(key="signals_next").proto.help == "600036 某股乙"
    at = _press(at, "signals_next")
    assert _now(at) == ("600036", 1) and _pager(at) == "2 / 3"
    assert _chosen(at)["cells"] == [(1, "name")], "不一起移格子，清单不会滚到那一行"
    at = _press(at, "signals_next")
    assert _now(at) == ("000651", 2) and at.button(key="signals_next").disabled
    assert _now(_press(at, "signals_prev")) == ("600036", 1)


def test_a_flip_is_not_undone_by_what_the_table_reports_along_with_it(scanned):
    at = _click(_open(scanned, PAGE), 2)
    at = select_in_table(at, rows=[2], cells=[(2, "amount")], click="signals_prev")
    assert _now(at) == ("600036", 1)


def test_a_click_that_points_nowhere_changes_nothing(scanned):
    at = select_in_table(_open(scanned, PAGE), rows=[0], cells=[(9, "name")])
    assert not at.exception and _now(at) == ("000333", 0)
    at = select_in_table(at, rows=[0], cells=[(0, "name")], columns=["没有这一列"])
    assert not at.exception and _now(at) == ("000333", 0) and _symbols(at) == list(STOCKS)
    at = _sort(at, "in_pool")
    assert _symbols(at) == list(STOCKS) and _header(at, "in_pool") == "在池里", "没有排序，就别画箭头"


def test_a_header_sorts_and_the_next_button_follows_what_is_on_screen(scanned):
    at = _sort(_press(_open(scanned, PAGE), "signals_next"), "amount")
    assert _symbols(at) == ["000651", "000333", "600036"], "数字头一次点，从大到小"
    assert _header(at, "amount") == "成交额 ↓"
    assert _now(at) == ("000651", 0), "换了次序就从第一只看起"
    at = _press(at, "signals_next")
    assert _now(at) == ("000333", 1)
    at = _sort(at, "amount")
    assert _symbols(at) == ["600036", "000333", "000651"] and _header(at, "amount") == "成交额 ↑"
    at = _sort(at, "amount")
    assert _symbols(at) == list(STOCKS) and _header(at, "amount") == "成交额"


def test_every_header_click_gets_a_selection_unlike_the_last_one(scanned):
    """连着两次发一样的，浏览器会当没收到：那一列一直选着，再点也没有反应。"""
    at = _open(scanned, PAGE)
    sent = [str(_chosen(at))]
    for column in ("amount", "amount", "amount", "name", "name", "in_pool", "in_pool"):
        at = _sort(at, column)
        assert _now(at)[1] == 0 and _chosen(at)["cells"], "没有选中的格子，表格不会滚回第一行"
        sent.append(str(_chosen(at)))
    assert all(a != b for a, b in zip(sent, sent[1:])), sent


def test_text_sorts_from_the_front_and_another_header_starts_afresh(scanned):
    at = _sort(_open(scanned, PAGE), "symbol")
    assert _symbols(at) == ["000333", "000651", "600036"] and _header(at, "symbol").endswith("↑")
    at = _sort(at, "pct_chg")
    assert _symbols(at) == ["000333", "000651", "600036"] and _header(at, "pct_chg").endswith("↓")
    assert "↑" not in _header(at, "symbol"), "上一列的箭头要收掉"


def test_each_list_keeps_its_own_order_and_place(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n{DAY},000333,ma_cross,SELL,10\n")
    at = _open(scanned, PAGE)
    assert _view(at) == "track"
    at = _click(_sort(_to(_press(at, "signals_next"), "scan"), "amount"), 2)
    assert _now(at) == ("600036", 2)
    at = _to(at, "track")
    assert _now(at) == ("000333", 1) and _header(at, "close") == "收盘价"
    at = _to(at, "scan")
    assert _now(at) == ("600036", 2) and _header(at, "amount") == "成交额 ↓"


def test_the_place_is_kept_after_visiting_another_page(scanned):
    at = _press(_set(_open(scanned, PAGE), "signals_filter", "donchian"), "signals_next")
    at = goto_page(goto_page(at, "记账"), PAGE)
    assert not at.exception, at.exception
    assert _view(at) == "scan" and at.button_group(key="signals_filter").value == "donchian"
    assert _now(at) == ("000651", 1)


def test_a_new_scan_keeps_the_stock_you_were_looking_at(scanned):
    at = _press(_open(scanned, PAGE), "signals_next")
    rows = SCANNED.splitlines(keepends=True)
    _scan(scanned, f"{DAY},600519,某股丁,ma_cross,10,1,1.3e9,2\n" + SCANNED)
    at = at.run()
    assert _now(at) == ("600036", 2), "它往下挪了一行"
    _scan(scanned, rows[0] + rows[3])
    assert _now(at.run()) == ("000333", 0), "它不在了，就从第一只看起"


def test_the_scan_can_be_narrowed_to_one_strategy(scanned):
    at = _press(_open(scanned, PAGE), "signals_next")
    assert at.button_group(key="signals_filter").options == ["全部策略", "双均线交叉", "唐奇安通道突破"]
    at = _set(at, "signals_filter", "donchian")
    assert _symbols(at) == ["000333", "000651"] and _now(at) == ("000333", 0) and _pager(at) == "1 / 2"
    assert _switch(at).value == "donchian" and _lines(at) == CHANNEL_LINES, "筛的是唐奇安，图上也要是它"
    at = _press(at, "signals_next")
    assert _now(at) == ("000651", 1)
    at = _set(at, "signals_filter", "")
    assert _symbols(at) == list(STOCKS) and _now(at) == ("000333", 0), "换了筛选就从第一只看起"


def test_there_is_nothing_to_narrow_when_one_strategy_reported_everything(tmp_path):
    _config(tmp_path)
    _scan(tmp_path, f"{DAY},000333,某股甲,ma_cross,72.5,3.1,1200000000,2.4\n")
    at = _open(tmp_path, PAGE)
    assert "signals_filter" not in {b.key for b in at.button_group}
    assert at.button(key="signals_prev").disabled and at.button(key="signals_next").disabled


def test_only_the_scan_can_be_narrowed(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n{DAY},000333,donchian,BUY,10\n")
    at = _set(_to(_open(scanned, PAGE), "scan"), "signals_filter", "donchian")
    at = _to(at, "track")
    assert "signals_filter" not in {b.key for b in at.button_group}
    assert _symbols(at) == ["600036", "000333"], "扫描里筛的策略，不该把信号跟踪也筛掉"


def test_the_strategy_on_the_chart_is_the_one_carried_along(scanned):
    at = _open(scanned, PAGE)
    assert _switch(at).options == ["双均线交叉", "唐奇安通道突破"] and _lines(at) == CROSS_LINES
    assert _entry(at) == ("000333", "buy", "ma_cross")
    at = _open(scanned, PAGE)
    key = _switch(at).key
    at = _set(at, key, "donchian")
    assert _lines(at) == CHANNEL_LINES and _entry(at) == ("000333", "buy", "donchian")
    assert _strategy(_big(_set(_open(scanned, PAGE), key, "donchian"))) == "donchian"


def test_switching_the_strategy_of_one_stock_leaves_the_next_one_alone(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, *STOCKS)
    _scan(tmp_path, "".join(f"{DAY},{s},某股,{k},10,1,1e9,2\n" for s in STOCKS for k in ("ma_cross", "donchian")))
    at = _open(tmp_path, PAGE)
    at = _press(_set(at, _switch(at).key, "donchian"), "signals_next")
    assert (_picked(at), _switch(at).value) == ("600036", "ma_cross")


def test_the_big_chart_flips_through_the_same_list(scanned):
    at = _big(_press(_sort(_open(scanned, PAGE), "amount"), "signals_next"))
    assert _picked(at) == "000333" and _html(at, "qd-pager").count("2 / 3") == 1
    assert at.button(key="kline_next").proto.help == "“全市场扫描”里的 600036 某股乙"
    assert at.query_params["day"] in (DAY, [DAY])
    assert _picked(_press(at, "kline_prev")) == "000651"


def test_a_scanned_stock_can_be_added_to_the_pool_on_the_spot(scanned):
    at = _press(_open(scanned, PAGE), "signals_next")
    assert at.button(key="signals_add").label == "加入信号池"
    at = _press(at, "signals_add")
    assert _universe(scanned) == ("600519", "600036"), "本地没有清单也要能加"
    assert "已加入 600036" in at.toast[0].value and _now(at) == ("600036", 1)
    assert _table(at)["in_pool"].tolist() == ["", "✓", ""]
    add = at.button(key="signals_add")
    assert add.label == "已在信号池" and add.disabled
    assert not _press(at, "signals_next").button(key="signals_add").disabled


def test_adding_reports_a_rollback_instead_of_breaking_the_page(scanned, monkeypatch):
    from quant import config_edit

    def boom(path):
        raise yaml.YAMLError("写下去的配置读回来是坏的")
    at = _open(scanned, PAGE)
    monkeypatch.setattr(config_edit, "load_settings", boom)
    at = _press(at, "signals_add")
    assert "回滚" in at.error[0].value and _universe(scanned) == ("600519",)


def test_a_broken_pool_costs_the_marks_not_the_list(scanned):
    (scanned / "config" / "universe.local.yaml").write_text("universe: 这不是列表\n", encoding="utf-8")
    at = _open(scanned, PAGE)
    assert "读不到信号池" in _said(at) and "in_pool" not in _table(at).columns
    assert "signals_add" not in {b.key for b in at.button}
    at = goto_page(_press(at, "signals_record"), "记账")
    assert not at.exception and "已按“双均线交叉信号" in _said(at), _said(at)
    assert at.session_state[app_module("journal_ui").SOURCE_KEY] == "ma_cross"


@pytest.mark.parametrize("tracked, found, view", [
    (True, True, "track"), (True, False, "track"), (False, True, "scan"), (False, False, "track")])
def test_the_page_opens_on_a_list_that_has_something(tmp_path, tracked, found, view):
    _config(tmp_path)
    _bars(tmp_path, "000333")
    _signals(tmp_path, f"{DAY},000333,ma_cross,BUY,10\n" if tracked else "")
    _scan(tmp_path, SCANNED if found else "")
    at = _open(tmp_path, PAGE)
    assert _view(at) == view
    assert at.button_group(key="signals_view").options == [
        f"信号跟踪 {int(tracked)}", f"全市场扫描 {3 if found else 0}", "成绩单", "历史信号"]


def test_a_link_can_ask_for_one_list(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n")
    at = _open(scanned, PAGE, view="scan")
    assert _view(at) == "scan"
    assert at.query_params["view"] in ("scan", ["scan"]), "从网址里清掉的话，浏览器多记一条历史，后退要按两次"
    assert _view(_to(at, "track").run()) == "track", "他自己切过之后，不再照网址来"
    assert _view(_open(scanned, PAGE, view="没有这一份")) == "track"


def test_going_back_keeps_the_list_you_had_switched_to_until_the_link_is_clicked_again(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n")
    at = _to(_open(scanned, PAGE, view="scan"), "track")
    at = goto_page(goto_page(at, "个股K线"), PAGE)
    assert _view(at) == "track", "看完大图退回来，还在刚才那份"
    at = goto_page(goto_page(at, "市场概览"), PAGE)
    assert _view(at) == "scan", "从首页再点一次链接"


def test_the_newest_scan_is_the_one_listed(scanned):
    _scan(scanned, f"{BEFORE},600519,某股丁,ma_cross,10,1,1.3e9,2\n", DAYS[-2])
    at = _open(scanned, PAGE)
    assert _symbols(at) == list(STOCKS) and DAY in _html(at, "qd-list-head")


def test_buys_are_red_and_sells_are_green(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n{DAY},000333,donchian,SELL,10\n")
    at = _open(scanned, PAGE)
    table = _table(at)
    assert table["action"].tolist() == ["买入", "卖出"]
    assert table["strategy"].tolist() == ["双均线交叉", "唐奇安通道突破"]
    assert _colors(at, "action") == [fmt.UP, fmt.DOWN]
    assert _colors(_to(at, "scan"), "pct_chg") == [fmt.UP, fmt.DOWN, fmt.UP]


def test_a_scan_that_found_nothing_says_so(tmp_path):
    _config(tmp_path)
    _scan(tmp_path, "")
    at = _open(tmp_path, PAGE, view="scan")
    assert f"{DAY} 的扫描没有报出信号" in _said(at) and not at.get("dataframe")


def test_a_day_without_signals_says_so_and_points_at_the_pool(scanned):
    _signals(scanned, "")
    at = _to(_open(scanned, PAGE), "track")
    assert f"{DAY} 信号池里没有新的买入或卖出信号" in _said(at)
    assert not at.get("dataframe") and not at.get("component_instance")
    assert [p.proto.label for p in at.main.get("page_link") if p.proto.page == "universe"] == ["看信号池里每只股票现在的状态"]


def test_before_the_first_run_every_list_says_what_to_click(tmp_path):
    _config(tmp_path)
    at = _open(tmp_path, PAGE)
    assert _view(at) == "track" and "右上角的“更新”" in _said(at)
    assert at.button_group(key="signals_view").options == ["信号跟踪", "全市场扫描", "成绩单", "历史信号"], \
        "还没跑过就写个 0，像是跑过了、什么都没有"
    assert not [p for p in at.main.get("page_link") if p.proto.page == "universe"], "还没跑过，没有状态可看"
    assert "右上角的“更新”" in _said(_to(at, "scan"))
    assert "还没有更早的信号" in _said(_to(at, "history"))
    assert not _to(at, "score").exception


@pytest.mark.parametrize("text", ["", "date,strategy,action\n2026-05-08,ma_cross,BUY\n"], ids=["空文件", "缺列"])
@pytest.mark.parametrize("folder, view", [("signals", "track"), ("scan", "scan")])
def test_an_unreadable_file_is_named_and_the_other_lists_still_work(scanned, folder, view, text):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n")
    (scanned / "output" / folder / f"{DAY}.csv").write_text(text, encoding="utf-8")
    at = _open(scanned, PAGE, view=view)
    assert f"{DAY}.csv" in at.error[0].value and "删掉" in at.error[0].value, at.error[0].value
    other = {"track": "scan", "scan": "track"}[view]
    assert _picked(_to(at, other)) in STOCKS


def test_the_history_lists_every_earlier_day_newest_first(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n")
    _signals(scanned, f"{BEFORE},000333,donchian,SELL,10\n", DAYS[-2])
    old = f"{DAYS[30]:%Y-%m-%d}"
    _signals(scanned, f"{old},000333,ma_cross,BUY,10\n", DAYS[30])
    at = _open(scanned, PAGE, view="history")
    assert _table(at)["date"].tolist() == [BEFORE, old] and f"{old} ～ {BEFORE}" in _html(at, "qd-list-head")
    assert _table(at)["action"].tolist() == ["卖出", "买入"] and _switch(at).value == "donchian"
    at = _press(at, "signals_next")
    assert _now(at) == ("000333", 1), "同一只票的两条信号是两行"
    assert _spec(at)["around"] == 30, "图要停在报信号那天前后，不是停在最近"
    assert _entry(at) == ("000333", "buy", "ma_cross")


def test_no_cell_in_the_narrow_lists_is_too_tight_for_its_longest_text(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n")
    _signals(scanned, f"{BEFORE},000333,donchian,SELL,10\n", DAYS[-2])
    at = _open(scanned, PAGE, view="history")
    widths = {name: column.get("width") for name, column in json.loads(at.get("dataframe")[0].proto.columns).items()}
    # 数字和数里的标点是等宽体，每个 8.4 像素；汉字 14；格子左边留 8，靠左的字右边也留 8。
    assert widths["date"] == fmt.DATE_WIDTH >= 8 + 8.4 * len("2026-12-24") + 8
    assert widths["action"] >= 8 + 14 * len("卖出") + 8 and widths["name"] >= 8 + 14 * len("某某股份") + 8
    assert widths["close"] >= 8.4 * len("1453.00") + 8 and widths["symbol"] >= 8 + 8.4 * len("600519")


def test_an_unreadable_past_day_is_skipped_by_name(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n")
    _signals(scanned, f"{BEFORE},000333,ma_cross,BUY,10\n", DAYS[-2])
    (scanned / "output" / "signals" / f"{DAYS[-3]:%Y-%m-%d}.csv").write_text("", encoding="utf-8")
    at = _open(scanned, PAGE, view="history")
    assert f"跳过 {DAYS[-3]:%Y-%m-%d}.csv" in _warnings(at) and _symbols(at) == ["000333"]


def test_a_backup_among_the_signal_files_is_not_taken_for_the_newest_day(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n")
    (scanned / "output" / "signals" / "zzz-backup.csv").write_text(
        f"date,symbol,strategy,action,close\n{DAY},000651,ma_cross,BUY,10\n", encoding="utf-8")
    at = _open(scanned, PAGE)
    assert _symbols(at) == ["600036"] and DAY in _html(at, "qd-list-head")
    assert "还没有更早的信号" in _said(_to(at, "history"))


def test_leaving_the_page_is_handed_over_to_the_whole_script(scanned, monkeypatch):
    """在浏览器里点“看大图”只重跑清单和图这一块，换页却是主脚本做的；AppTest 每次都整页跑，看不出漏了这一步。"""
    _open(scanned, PAGE)
    page, link = app_module("pages_signals"), app_module("chart_link")

    class Asked(Exception):
        pass

    def rerun():
        raise Asked
    monkeypatch.setattr(page.st, "rerun", rerun)
    for key in (link.JUMP_KEY, app_module("journal_ui").JUMP_KEY):
        page.st.session_state[key] = {}
        with pytest.raises(Asked):
            page._body.__wrapped__({})
        del page.st.session_state[key]


def test_a_stock_without_local_prices_does_not_stop_the_flipping(scanned):
    (scanned / "data" / "cache" / "600036.parquet").unlink()
    at = _press(_open(scanned, PAGE), "signals_next")
    assert _picked(at) == "600036" and not at.get("component_instance")
    assert "本地还没有 600036 某股乙 的行情" in _said(at)
    assert _now(_press(at, "signals_next")) == ("000651", 2)
    assert _entry(_press(_open(scanned, PAGE), "signals_next")) == ("600036", "buy", "ma_cross")


def test_prices_that_cannot_be_read_are_reported_in_place_of_the_chart(scanned):
    (scanned / "data" / "cache" / "000333.parquet").write_bytes(b"not a parquet")
    at = _open(scanned, PAGE)
    assert not at.get("component_instance") and "000333" in _said(at)
    assert _now(_press(at, "signals_next")) == ("600036", 1)


def test_a_strategy_that_is_no_longer_configured_still_shows_the_stock(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "000333")
    _scan(tmp_path, f"{DAY},000333,某股甲,turtle,72.5,3.1,1200000000,2.4\n")
    at = _open(tmp_path, PAGE)
    assert _switch(at) is None and _lines(at) == [] and len(_spec(at)["t"]) == 90
    assert _entry(at) == ("000333", "buy", "other")


def test_a_stock_whose_name_is_unknown_is_not_recorded_under_a_dash(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "000333")
    _signals(tmp_path, f"{DAY},000333,ma_cross,SELL,10\n")
    at = goto_page(_press(_open(tmp_path, PAGE), "signals_record"), "记账")
    jui = app_module("journal_ui")
    assert (at.text_input(key=jui.SYMBOL_KEY).value, at.button_group(key=jui.KIND_KEY).value) == ("000333", "sell")
    assert jui.NAME_HINT_KEY not in at.session_state, "把“—”当成股票名带过来了"


def test_tracked_signals_get_their_names_from_the_scans(scanned):
    _signals(scanned, f"{DAY},600036,ma_cross,BUY,10\n")
    assert _table(_open(scanned, PAGE))["name"].tolist() == ["某股乙"]


def test_the_action_buttons_sit_on_the_right(scanned):
    at = _open(scanned, PAGE)
    for key in ("signals_add", "signals_record", "signals_open"):
        assert sits_on_the_right(at, key), key


def test_the_chart_leaves_room_for_the_buttons_and_knows_which_ones_flip(scanned):
    [chart] = [e for e in _open(scanned, PAGE).get("component_instance")
               if e.proto.component_name.endswith(".tape_kline")]
    args = json.loads(chart.proto.json_args)
    assert args["flip"] == ["signals_prev", "signals_next"] and args["reserve"] == 80


def test_only_the_stock_on_the_chart_is_read(scanned, monkeypatch):
    at = _open(scanned, PAGE)
    loaded, real = [], BarCache.load
    monkeypatch.setattr(BarCache, "load", lambda self, s, *a, **k: loaded.append(s) or real(self, s, *a, **k))
    _press(at, "signals_next")
    assert set(loaded) == {"600036"}, loaded


def test_the_page_name_and_the_list_heading_carry_no_question_mark(scanned):
    at = _open(scanned, PAGE)
    [head] = [b for e in at.get("html") if 'class="qd-head"' in (b := e.proto.body)]
    tips = head + _html(at, "qd-list-head")
    assert "qd-help-dot" not in tips, "清单怎么点、怎么翻，页面自己看得出来"
    for text in ("不代表信号更强", "← →", "点表头"):
        assert text not in tips and text not in _said(at), text
    assert "1 / 3" in _html(at, "qd-pager"), "有几只，写在翻页那一行"


def test_the_charts_tip_opens_leftwards_because_the_chart_is_in_the_right_column(scanned):
    assert "qd-help-end" in _html(_open(scanned, PAGE), "qd-quote"), "从表头右边往左展开，否则伸出窗口"
