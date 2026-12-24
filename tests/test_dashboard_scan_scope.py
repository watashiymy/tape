import importlib.util

import pandas as pd
import pytest
import streamlit as st
from streamlit.delta_generator import DeltaGenerator
from streamlit.testing.v1 import AppTest

from quant.signal import scan_meta
from tests.conftest import copy_app, goto_page, stub_navigation

SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
DAY = "2026-08-27"
# 两份产物的标的故意不同，面板挑错文件时断言才看得出来。
FULL_ROWS = ("600000", "000020")
TRIAL_ROWS = ("600519",)


def _row(symbol: str) -> str:
    return f"{DAY},{symbol},某股票,ma_cross,11.74,-5.09,2.9e8,4.22\n"


def _write_scan(tmp_path, *, limit=None, symbols=FULL_ROWS, pool_total=3010,
                with_meta=True) -> None:
    from datetime import date, datetime

    scan_dir = tmp_path / "output" / "scan"
    scan_dir.mkdir(parents=True, exist_ok=True)
    day = date.fromisoformat(DAY)
    csv = scan_meta.scan_csv_path(day, limit, scan_dir)
    csv.write_text(SCAN_HEADER + "".join(_row(s) for s in symbols), encoding="utf-8")
    if with_meta:
        scan_meta.save_meta(scan_meta.ScanMeta(
            date=day, scanned=limit or pool_total, pool_total=pool_total, limit=limit,
            signals=len(symbols), skipped={"no_signal": 1}, failed=0, elapsed_s=12.0,
            started_at=datetime(2026, 8, 27, 18, 32, 11)), csv)


def _only_full(tmp_path):
    _write_scan(tmp_path)


def _only_trial(tmp_path):
    _write_scan(tmp_path, limit=3, symbols=TRIAL_ROWS)


def _both(tmp_path):
    _write_scan(tmp_path, limit=3, symbols=TRIAL_ROWS)
    _write_scan(tmp_path)


def _neither(tmp_path):
    pass


def _legacy(tmp_path):
    _write_scan(tmp_path, with_meta=False)


STATES = [("只有全量", _only_full), ("只有试跑", _only_trial), ("两者都有", _both),
          ("都没有", _neither), ("有CSV无meta", _legacy)]


def _load_signals_page(tmp_path, monkeypatch):
    dashboard = copy_app(tmp_path)
    frames: list[pd.DataFrame] = []
    sections: list[str] = []
    stub_navigation(monkeypatch, "信号")
    monkeypatch.setattr(st, "dataframe",
                        lambda df, *a, **k: frames.append(getattr(df, "data", df)))
    monkeypatch.setattr(st, "html", lambda body, *a, **k: sections.append(str(body)))
    monkeypatch.setattr(DeltaGenerator, "html",
                        lambda self, body, *a, **k: sections.append(str(body)))
    spec = importlib.util.spec_from_file_location("dashboard_scan_scope", dashboard)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return frames, [h for h in sections if 'class="qd-section"' in h]


def _scan_section(sections: list[str]) -> str:
    picked = [s for s in sections if "全市场扫描" in s]
    assert picked, f"没找到全市场扫描区块的小标题: {sections}"
    return picked[-1]


def test_only_a_full_scan_is_shown_as_a_full_scan(tmp_path, monkeypatch):
    _only_full(tmp_path)

    frames, sections = _load_signals_page(tmp_path, monkeypatch)

    assert frames[-1]["symbol"].tolist() == list(FULL_ROWS)
    assert "全量 3010 只" in _scan_section(sections)


def test_only_a_trial_run_is_labelled_as_a_trial(tmp_path, monkeypatch):
    _only_trial(tmp_path)

    frames, sections = _load_signals_page(tmp_path, monkeypatch)

    assert frames[-1]["symbol"].tolist() == list(TRIAL_ROWS)
    assert "试跑 3 只" in _scan_section(sections)


def test_a_full_scan_wins_when_the_same_day_also_has_a_trial(tmp_path, monkeypatch):
    _both(tmp_path)

    frames, sections = _load_signals_page(tmp_path, monkeypatch)

    assert frames[-1]["symbol"].tolist() == list(FULL_ROWS), \
        "同一天既有全量又有试跑，面板显示的却是试跑那份"
    assert "全量 3010 只" in _scan_section(sections)
    assert "试跑" not in _scan_section(sections)


def test_an_old_product_without_meta_says_unknown_instead_of_guessing(tmp_path,
                                                                     monkeypatch):
    _legacy(tmp_path)

    frames, sections = _load_signals_page(tmp_path, monkeypatch)

    section = _scan_section(sections)
    assert frames[-1]["symbol"].tolist() == list(FULL_ROWS), "老产物照常显示表格"
    assert "范围未知" in section
    assert "全量" in section and "试跑" in section, f"tooltip 没解释未知在哪儿: {section}"


def test_the_section_title_still_carries_the_scan_date(tmp_path, monkeypatch):
    _only_trial(tmp_path)

    _, sections = _load_signals_page(tmp_path, monkeypatch)

    assert DAY in _scan_section(sections)


def test_the_trial_suffix_is_not_mistaken_for_the_scan_date(tmp_path, monkeypatch):
    _only_trial(tmp_path)

    _, sections = _load_signals_page(tmp_path, monkeypatch)

    assert "_limit3" not in _scan_section(sections)


def test_a_corrupt_meta_is_reported_as_broken_not_as_an_old_product(tmp_path):
    _only_full(tmp_path)
    scan_meta.meta_path(tmp_path / "output" / "scan" / f"{DAY}.csv").write_text(
        "{不是 json", encoding="utf-8")

    at = goto_page(AppTest.from_file(str(copy_app(tmp_path)), default_timeout=15).run(),
                   "信号")

    assert not at.exception, f"坏 meta 不该崩页: {at.exception}"
    assert any("损坏" in w.value for w in at.warning), \
        f"坏 meta 应有 st.warning 说明是文件坏了: {[w.value for w in at.warning]}"
    assert at.dataframe, "坏 meta 不该把信号表一起藏掉"


@pytest.mark.parametrize("label,setup", STATES, ids=[n for n, _ in STATES])
def test_the_signals_page_renders_in_every_scope_state(tmp_path, label, setup):
    setup(tmp_path)
    at = goto_page(AppTest.from_file(str(copy_app(tmp_path)), default_timeout=15).run(),
                   "信号")

    assert not at.exception, f"扫描范围状态「{label}」把页面打崩了: {at.exception}"
    assert not at.error, f"扫描范围状态「{label}」不该报错: {[e.value for e in at.error]}"
