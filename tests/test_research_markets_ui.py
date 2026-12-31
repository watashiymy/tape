from __future__ import annotations

from streamlit.testing.v1 import AppTest

from quant.research.markets import Asset, MarketStore
from quant.research.notebook import Notebook
from tests.conftest import copy_app, goto_page

HEADER = b"date,open,high,low,close,volume\n"
BARS = b"2024-08-01,10,12,9,11,200\n2024-08-02,11,13,10,12,100\n"


def _page(tmp_path, demo):
    Notebook(tmp_path).set_setting("demo", demo)
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=60)
    return goto_page(at, "数据中心")


def test_local_import_and_update_failure(tmp_path):
    at = _page(tmp_path, demo=False)
    assert not at.exception
    at.selectbox(key="data_new_market").select("HK").run()
    at.text_input(key="data_symbol_HK_stock").set_value("700").run()
    at.file_uploader[0].set_value(("hk.csv", HEADER + BARS, "text/csv")).run()
    at.button(key="data_submit").click().run()
    assert not at.exception and not at.error
    hk = Asset("HK", "00700", "stock")
    assert at.multiselect(key="data_assets_HK_False").value == [hk.key]
    assert at.dataframe[0].value["代码"].tolist() == [hk.symbol]
    assert len(at.get("plotly_chart")) == 1
    at.file_uploader[0].set_value(("bad.csv", HEADER + BARS * 2, "text/csv")).run()
    at.button(key="data_submit").click().run()
    assert not at.exception and "日期重复" in at.error[0].value
    assert len(MarketStore(tmp_path).load(hk, False)) == 2


def test_research_selection_is_limited_to_one_market(tmp_path):
    at = _page(tmp_path, demo=True)
    assert not at.exception and not at.file_uploader
    at.selectbox(key="data_market_True").select("US").run()
    selected = ["US:etf:SPY", "US:etf:QQQ"]
    at.multiselect(key="data_assets_US_True").set_value(selected).run()
    assert not at.exception
    assert at.dataframe[0].value["代码"].tolist() == ["SPY", "QQQ"]
    at.button(key="data_research").click().run()
    assert not at.exception
    assert at.multiselect(key="lab_pool_True_US_etf").value == selected
    assert not MarketStore(tmp_path).assets(False)
