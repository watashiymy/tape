import importlib.util
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from quant.data.symbols import save_symbols
from quant.report import fmt
from tests.conftest import app_module, copy_app, goto_page, stub_navigation

ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG = ROOT / "config" / "settings.yaml"
PAGE = "信号池"
SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"


def _config(tmp_path: Path, universe=("600519", "000333")) -> Path:
    from quant.config_edit import replace_universe_block
    path = tmp_path / "config" / "settings.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        replace_universe_block(REAL_CONFIG.read_text(encoding="utf-8"), universe),
        encoding="utf-8")
    return path


def _listing(tmp_path: Path, rows, as_of=date(2026, 8, 26)) -> Path:
    path = tmp_path / "data" / "symbols.parquet"
    save_symbols(pd.DataFrame(list(rows), columns=["symbol", "name"]), as_of, path)
    return path


def _scan_csv(tmp_path: Path, rows: str, day: str = "2026-08-27") -> Path:
    path = tmp_path / "output" / "scan" / f"{day}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SCAN_HEADER + rows, encoding="utf-8")
    return path


def _ui(tmp_path: Path, monkeypatch, page: str = PAGE):
    stub_navigation(monkeypatch, page)
    spec = importlib.util.spec_from_file_location(f"dash_names_{tmp_path.name}",
                                                  copy_app(tmp_path))
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    return app_module("ui")


def _at(tmp_path: Path) -> AppTest:
    return goto_page(
        AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), PAGE)


def _table(at: AppTest, index: int = 0) -> pd.DataFrame:
    value = at.get("dataframe")[index].value
    return getattr(value, "data", value)


def test_names_come_from_the_local_listing(tmp_path, monkeypatch):
    _config(tmp_path)
    _listing(tmp_path, [("000858", "五粮液"), ("600519", "贵州茅台")])

    names = _ui(tmp_path, monkeypatch).symbol_names()

    assert names["000858"] == "五粮液"
    assert names["600519"] == "贵州茅台"


def test_names_still_come_from_the_scan_csv(tmp_path, monkeypatch):
    _config(tmp_path)
    _listing(tmp_path, [("600519", "贵州茅台")])
    _scan_csv(tmp_path, "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n")

    names = _ui(tmp_path, monkeypatch).symbol_names()

    assert names["000333"] == "美的集团", "清单里没有的票，CSV 这个补充来源必须还管用"
    assert names["600519"] == "贵州茅台"


def test_the_scan_csv_wins_when_the_two_sources_disagree(tmp_path, monkeypatch):
    _config(tmp_path)
    _listing(tmp_path, [("000333", "美的集团")])
    _scan_csv(tmp_path, "2026-08-27,000333,美的新名,ma_cross,72.5,3.1,1200000000,2.4\n")

    assert _ui(tmp_path, monkeypatch).symbol_names()["000333"] == "美的新名"


def test_a_symbol_in_neither_source_has_no_name(tmp_path, monkeypatch):
    _config(tmp_path)
    _listing(tmp_path, [("600519", "贵州茅台")])

    assert "000858" not in _ui(tmp_path, monkeypatch).symbol_names()


def test_the_newest_scan_csv_still_wins_among_csvs(tmp_path, monkeypatch):
    _config(tmp_path)
    _scan_csv(tmp_path, "2026-08-20,000333,旧名字,ma_cross,72.5,3.1,1200000000,2.4\n",
              day="2026-08-20")
    _scan_csv(tmp_path, "2026-08-27,000333,新名字,ma_cross,72.5,3.1,1200000000,2.4\n",
              day="2026-08-27")

    assert _ui(tmp_path, monkeypatch).symbol_names()["000333"] == "新名字"


def test_no_listing_file_behaves_exactly_like_before(tmp_path, monkeypatch):
    _config(tmp_path)
    _scan_csv(tmp_path, "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n")

    assert not (tmp_path / "data" / "symbols.parquet").exists()
    assert _ui(tmp_path, monkeypatch).symbol_names() == {"000333": "美的集团"}


def test_a_corrupt_listing_file_does_not_take_the_page_down(tmp_path, monkeypatch):
    _config(tmp_path)
    path = _listing(tmp_path, [("600519", "贵州茅台")])
    path.write_bytes(path.read_bytes()[:20])
    _scan_csv(tmp_path, "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n")

    at = _at(tmp_path)

    assert not at.exception, at.exception
    said = "\n".join(w.value for w in at.main.warning)
    assert "symbols.parquet" in said, f"没说清是哪个文件坏了：{said}"
    assert list(_table(at)["名称"]) == [fmt.MISSING, "美的集团"], \
        "坏清单必须退回扫描 CSV 这个来源，而不是整列变空"


def test_the_pool_table_shows_a_dash_for_a_missing_name(tmp_path, monkeypatch):
    _config(tmp_path, ("600519", "000858"))
    _listing(tmp_path, [("600519", "贵州茅台")])

    at = _at(tmp_path)

    assert not at.exception, at.exception
    assert list(_table(at)["名称"]) == ["贵州茅台", fmt.MISSING]
    assert "" not in list(_table(at)["名称"]), "缺名不许留空白"


def test_the_universe_page_names_every_holding_once_the_listing_is_local(tmp_path):
    holdings = [("000858", "五粮液"), ("000651", "格力电器"), ("002415", "海康威视"),
                ("000333", "美的集团"), ("600036", "招商银行"), ("601318", "中国平安"),
                ("600900", "长江电力"), ("000001", "平安银行")]
    _config(tmp_path, tuple(s for s, _ in holdings))
    _listing(tmp_path, holdings)

    at = _at(tmp_path)

    assert not at.exception, at.exception
    assert list(_table(at)["名称"]) == [n for _, n in holdings]


def test_the_universe_page_still_works_without_any_listing_file(tmp_path):
    _config(tmp_path, ("600519", "000858"))

    at = _at(tmp_path)

    assert not at.exception, at.exception
    assert list(_table(at)["名称"]) == [fmt.MISSING, fmt.MISSING]


def test_the_listing_path_is_bound_to_the_dashboard_root(tmp_path, monkeypatch):
    _config(tmp_path)
    ui = _ui(tmp_path, monkeypatch)
    assert ui.SYMBOLS_PATH == tmp_path / "data" / "symbols.parquet"


@pytest.fixture(autouse=True)
def _clear_cache():
    st.cache_data.clear()
    yield
    st.cache_data.clear()
