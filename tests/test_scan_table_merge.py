import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant.config import load_settings
from quant.journal import schema, store
from quant.report import fmt
from tests.conftest import app_module, click_row_button, copy_app, goto_page
from tests.test_kline_page import DAYS, LAST, _bars, _config, _picked, _scan, _signals
from tests.test_kline_page import _open as open_page

DAY = "2026-05-08"
ROWS = (f"{DAY},000333,美的集团,donchian,72.5,3.1,1200000000,2.4\n"
        f"{DAY},600036,招商银行,ma_cross,38.0,-0.9,900000000,1.6\n"
        f"{DAY},000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n"
        f"{DAY},000651,格力电器,donchian,41.0,1.5,10500000000,2.1\n")


def _frame() -> pd.DataFrame:
    rows = [r.split(",") for r in ROWS.splitlines()]
    df = pd.DataFrame(rows, columns=["date", "symbol", "name", "strategy", "close", "pct_chg",
                                     "amount", "amount_ratio_20d"])
    return df.astype({"close": float, "pct_chg": float, "amount": float,
                      "amount_ratio_20d": float})


def _open(tmp_path) -> AppTest:
    _config(tmp_path)
    _scan(tmp_path, ROWS, pd.Timestamp(DAY))
    at = goto_page(AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), "信号")
    assert not at.exception, at.exception
    return at


def _pick(at: AppTest, *strategies: str) -> AppTest:
    at = at.multiselect(key="scan_filter_strategies").set_value(list(strategies)).run()
    assert not at.exception, at.exception
    return at


def _table(at: AppTest) -> pd.DataFrame:
    value = at.get("dataframe")[0].value
    return getattr(value, "data", value)


def test_one_row_per_stock_with_strategies_in_a_fixed_order():
    merged = fmt.merge_strategies(_frame())
    assert merged["symbol"].tolist() == ["000333", "600036", "000651"], "次序跟文件走"
    assert merged["strategies"].tolist() == [["ma_cross", "donchian"], ["ma_cross"], ["donchian"]]
    assert merged["strategy"].tolist() == ["ma_cross", "ma_cross", "donchian"]


def test_a_stock_reported_on_two_days_keeps_two_rows():
    df = pd.concat([_frame(), _frame().assign(date="2026-05-11")], ignore_index=True)
    assert len(fmt.merge_strategies(df)) == 6


def test_an_empty_scan_still_displays():
    shown = fmt.scan_display(fmt.merge_strategies(_frame().iloc[:0]))
    assert shown.empty and "strategies" not in shown.columns


def test_display_joins_labels_and_keeps_amount_numeric():
    shown = fmt.scan_display(fmt.merge_strategies(_frame()))
    assert shown["strategy"].tolist() == ["双均线交叉、唐奇安通道突破", "双均线交叉", "唐奇安通道突破"]
    assert shown["amount"].tolist() == [12.0, 9.0, 105.0], "要是数字，写成文字排序就按字排了"
    assert "strategies" not in shown.columns


def test_names_are_added_next_to_the_code():
    out = fmt.with_names(pd.DataFrame({"date": [DAY], "symbol": ["600519"]}), {"600519": "贵州茅台"})
    assert list(out.columns) == ["date", "symbol", "name"]
    assert out["name"].tolist() == ["贵州茅台"]


def test_page_counts_stocks_and_signals(tmp_path):
    at = _open(tmp_path)
    assert _table(at)["symbol"].tolist() == ["000333", "600036", "000651"]
    assert "报出 3 只，共 4 条信号" in " ".join(e.proto.body for e in at.get("html"))


def test_the_filter_sits_under_the_scan_title(tmp_path):
    at = _open(tmp_path)
    order = []

    def walk(node):
        for child in getattr(node, "children", {}).values():
            body = getattr(getattr(child, "proto", None), "body", "")
            if isinstance(body, str) and 'class="qd-section"' in body and "只，共" in body:
                order.append("title")
            if getattr(child, "key", None) == "scan_filter_strategies":
                order.append("filter")
            if child is at.get("dataframe")[0]:
                order.append("table")
            walk(child)
    walk(at.main)
    assert order == ["title", "filter", "table"], order


def test_every_row_button_agrees_after_merging_and_filtering(tmp_path):
    at = _pick(_open(tmp_path), "donchian")
    assert _table(at)["symbol"].tolist() == ["000333", "000651"]
    link, pool = app_module("chart_link"), app_module("pool")
    journal = app_module("journal_ui")

    assert click_row_button(_pick(_open(tmp_path), "donchian"), pool.ADD_COLUMN, 1,
                            pool.ADD_LABEL).exception == []
    assert "000651" in load_settings(tmp_path / "config" / "settings.yaml").universe

    chart = click_row_button(_pick(_open(tmp_path), "donchian"), link.COLUMN, 1, link.LABEL)
    assert "000651" in chart.query_params["symbol"]

    entry = click_row_button(_pick(_open(tmp_path), "donchian"), journal.RECORD_COLUMN, 1,
                             journal.RECORD_LABEL)
    assert not entry.exception, entry.exception
    assert any("唐奇安通道突破" in i.value and DAY in i.value for i in entry.caption), \
        [i.value for i in entry.caption]


def test_the_recorded_source_is_the_first_strategy_or_the_filtered_one(tmp_path):
    def source(at) -> str:
        journal = app_module("journal_ui")
        at = click_row_button(at, journal.RECORD_COLUMN, 0, journal.RECORD_LABEL)
        assert not at.exception, at.exception
        return " ".join(i.value for i in at.caption)
    assert "双均线交叉" in source(_open(tmp_path))
    assert "唐奇安通道突破" in source(_pick(_open(tmp_path), "donchian"))


def test_buy_and_sell_are_colored_like_the_chart(tmp_path):
    _config(tmp_path)
    _signals(tmp_path, f"{DAY},600519,ma_cross,BUY,10\n{DAY},600036,ma_cross,SELL,10\n",
             pd.Timestamp(DAY))
    at = goto_page(AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), "信号")
    assert not at.exception, at.exception
    styler = fmt.direction_styler(_table(at), app_module("ui").SIGNAL_COLOR_COLUMNS)
    styler._compute()
    column = styler.data.columns.get_loc("action")
    assert dict(styler.ctx[(0, column)]) == {"color": fmt.UP}
    assert dict(styler.ctx[(1, column)]) == {"color": fmt.DOWN}


def test_the_console_shows_the_same_merged_table(tmp_path, monkeypatch):
    _open(tmp_path)
    console = app_module("pages_console")
    drawn = []
    monkeypatch.setattr(console.ui, "data_table", lambda df, *a, **k: drawn.append(df))
    monkeypatch.setattr(console.st, "html", lambda *a, **k: None)
    console._result_scan(str(tmp_path / "output" / "scan" / f"{DAY}.csv"))
    assert drawn[0]["symbol"].tolist() == ["000333", "600036", "000651"]
    assert drawn[0]["amount"].tolist() == [12.0, 9.0, 105.0]


@pytest.mark.parametrize("table", ["signal", "history", "scan", "holdings"])
def test_the_chart_button_opens_that_row(tmp_path, table):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036")
    day = f"{LAST:%Y-%m-%d}"
    page, nth = "信号", 0
    if table == "signal":
        _signals(tmp_path, f"{day},600519,ma_cross,BUY,10\n{day},600036,donchian,SELL,10\n")
    elif table == "history":
        nth = 1
        for stock, on in (("600519", DAYS[-1]), ("000333", DAYS[-2]), ("600036", DAYS[-3])):
            _signals(tmp_path, f"{on:%Y-%m-%d},{stock},ma_cross,BUY,10\n", on)
    elif table == "scan":
        _scan(tmp_path, f"{day},000333,美的集团,ma_cross,10,1,1.2e9,2\n"
                        f"{day},000333,美的集团,donchian,10,1,1.2e9,2\n"
                        f"{day},600036,招商银行,ma_cross,10,1,2.2e9,2\n")
    else:
        page = "持仓与盈亏"
        costs = load_settings(tmp_path / "config" / "settings.yaml").costs
        for stock in ("600519", "600036", "000333"):
            store.append_trade(schema.apply_defaults(
                dict(date=DAYS[-1].date(), symbol=stock, kind="buy", shares=100.0, price=10.0,
                     source="discretionary"), costs=costs), tmp_path / store.TRADES_PATH)
    at = open_page(tmp_path, page)
    link = app_module("chart_link")
    at = click_row_button(at, link.COLUMN, 1, link.LABEL, dataframe=nth)
    assert not at.exception, at.exception
    assert _picked(at) == "600036"
    assert at.query_params["symbol"] in ("600036", ["600036"])
