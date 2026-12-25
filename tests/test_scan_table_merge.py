import pandas as pd
from streamlit.testing.v1 import AppTest

from quant.config import load_settings
from quant.journal import schema, store
from quant.report import fmt
from tests.conftest import app_module, click_row_button, copy_app, goto_page
from tests.test_kline_page import DAYS, _bars, _config, _picked, _scan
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


def test_the_console_shows_the_same_merged_table(tmp_path, monkeypatch):
    _open(tmp_path)
    console = app_module("pages_console")
    drawn = []
    monkeypatch.setattr(console.ui, "data_table", lambda df, *a, **k: drawn.append(df))
    monkeypatch.setattr(console.st, "html", lambda *a, **k: None)
    console._result_scan(str(tmp_path / "output" / "scan" / f"{DAY}.csv"))
    assert drawn[0]["symbol"].tolist() == ["000333", "600036", "000651"]
    assert drawn[0]["amount"].tolist() == [12.0, 9.0, 105.0]


def test_the_chart_button_in_the_holdings_table_opens_that_row(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036")
    costs = load_settings(tmp_path / "config" / "settings.yaml").costs
    for stock in ("600519", "600036", "000333"):
        store.append_trade(schema.apply_defaults(
            dict(date=DAYS[-1].date(), symbol=stock, kind="buy", shares=100.0, price=10.0,
                 source="discretionary"), costs=costs), tmp_path / store.TRADES_PATH)
    at = open_page(tmp_path, "持仓与盈亏")
    link = app_module("chart_link")
    at = click_row_button(at, link.COLUMN, 1, link.LABEL)
    assert not at.exception, at.exception
    assert _picked(at) == "600036"
    assert at.query_params["symbol"] in ("600036", ["600036"])
