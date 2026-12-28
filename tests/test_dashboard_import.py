import ast
import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from tests.conftest import (APP_FILES, app_module, copy_app, goto_page,
                            stub_navigation)

DASHBOARD = Path(__file__).resolve().parent.parent / "app" / "dashboard.py"


@pytest.mark.parametrize("path", APP_FILES, ids=[p.name for p in APP_FILES])
def test_dashboard_syntax_ok(path):
    ast.parse(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", APP_FILES, ids=[p.name for p in APP_FILES])
def test_no_statement_is_wrapped_by_streamlit_magic(path):
    """streamlit magic 会把裸的三元表达式语句包进 st.write，把 API 方法表糊到页面上；
    只在 streamlit run 下发作，import 时察觉不到，所以直接跑它的 AST 改写来查。
    """
    from streamlit.runtime.scriptrunner import magic

    tree = magic.add_magic(path.read_text(encoding="utf-8"), str(path))
    wrapped = [
        f"L{n.lineno}: {ast.unparse(n)}"
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "transparent_write"
    ]
    assert wrapped == [], (
        "以下语句会被 streamlit magic 悄悄包进 st.write（请改写成 if/else 语句）:\n"
        + "\n".join(wrapped)
    )


def _load_dashboard(tmp_path, monkeypatch, page):
    dashboard = copy_app(tmp_path)
    frames: list[pd.DataFrame] = []
    stub_navigation(monkeypatch, page)
    monkeypatch.setattr(st, "dataframe",
                        lambda df, *a, **k: frames.append(getattr(df, "data", df)))
    spec = importlib.util.spec_from_file_location(
        f"dashboard_under_test_{page}", dashboard)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, frames


def test_backtest_page_keeps_leading_zero_symbols(tmp_path, monkeypatch):
    run = tmp_path / "output" / "ma_cross_20260817_121152"
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"total_return": 0.1}', encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "trades.csv").write_text(
        "symbol,action,date,price,shares,commission\n"
        "000333,buy,2016-04-05,10.0,100,5.0\n", encoding="utf-8")
    (run / "skipped.csv").write_text(
        "symbol,date,reason\n000001,2016-04-05,涨停\n", encoding="utf-8")

    _, frames = _load_dashboard(tmp_path, monkeypatch, "回测报告")

    withsym = [f for f in frames if "symbol" in f.columns]
    assert [f["symbol"].tolist() for f in withsym] == [["000333"], ["000001"]]


def test_metric_formatting_is_not_duplicated_in_the_dashboard(tmp_path, monkeypatch):
    from quant.report import fmt

    mod, _ = _load_dashboard(tmp_path, monkeypatch, "信号")
    assert not hasattr(mod, "_fmt_metric"), "格式化应已下沉到 fmt，面板不该再留一份"
    assert not hasattr(mod, "METRIC_LABELS"), "标签表同理"
    assert fmt.fmt_metric("n_trades", 243) == "243"
    assert fmt.fmt_metric("total_return", 1.1642) == "116.42%"


def _make_apptest(tmp_path) -> AppTest:
    dashboard = copy_app(tmp_path)
    return AppTest.from_file(str(dashboard), default_timeout=15)


def _at_page(tmp_path, page: str = "回测报告") -> AppTest:
    return goto_page(_make_apptest(tmp_path).run(), page)


def _complete_run(out: Path, name: str, metrics: dict) -> Path:
    run = out / name
    run.mkdir(parents=True)
    (run / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "trades.csv").write_text(
        "symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n",
        encoding="utf-8")
    return run


def test_metric_card_shows_n_trades_as_integer(tmp_path):
    _complete_run(tmp_path / "output", "ma_cross_20260817_121152", {"n_trades": 243})
    at = _at_page(tmp_path)
    assert not at.exception
    blob = "\n".join(e.proto.body for e in at.get("html"))
    assert '>交易次数</div><div class="qd-metric-value">243<' in blob, blob


@pytest.mark.parametrize("files", [
    ["metrics.json"],
    ["metrics.json", "report.html"],
], ids=["只有metrics", "缺trades"])
def test_half_written_run_dir_is_excluded_not_crashing(tmp_path, files):
    run = tmp_path / "output" / "ma_cross_20260824_151600"
    run.mkdir(parents=True)
    for f in files:
        (run / f).write_text('{"n_trades": 1}' if f.endswith("json") else "<html></html>",
                             encoding="utf-8")
    at = _at_page(tmp_path)
    assert not at.exception, f"半截目录（{files}）不该崩页: {at.exception}"
    assert at.info, "半截目录被排除后应显示'暂无回测结果'提示"


def test_truncated_metrics_json_shows_error_not_crash(tmp_path):
    run = tmp_path / "output" / "ma_cross_20260824_151600"
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"total_return": 0.48', encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "trades.csv").write_text("symbol,action\n", encoding="utf-8")
    at = _at_page(tmp_path)
    assert not at.exception, f"残缺 metrics.json 不该崩页: {at.exception}"
    errors = [e.value for e in at.error]
    assert any("重跑" in e and "删掉" in e and run.name in e for e in errors), errors


def test_a_run_is_listed_by_the_strategy_label_not_the_key(tmp_path):
    _complete_run(tmp_path / "output", "ma_cross_20260817_121152", {"n_trades": 1})
    at = _at_page(tmp_path)
    assert not at.exception, at.exception
    row = at.get("dataframe")[0].value.iloc[0]
    assert (row["策略"], row["跑的时间"]) == ("双均线交叉", "2026-08-17 12:11")
    blob = "\n".join(e.proto.body for e in at.get("html"))
    assert '<div class="qd-section">双均线交叉<span class="qd-section-note">2026-08-17 12:11</span></div>' in blob
    assert "ma_cross" not in blob


def test_half_written_run_does_not_shadow_complete_run(tmp_path):
    out = tmp_path / "output"
    _complete_run(out, "ma_cross_20260817_121152", {"n_trades": 7})
    broken = out / "ma_cross_20260824_151600"
    broken.mkdir(parents=True)
    (broken / "metrics.json").write_text('{"n_trades": 1}', encoding="utf-8")
    at = _at_page(tmp_path)
    assert not at.exception
    assert at.get("dataframe")[0].value["跑的时间"].tolist() == ["2026-08-17 12:11"]


SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"


@pytest.mark.parametrize("with_scan", [True, False], ids=["有scanCSV", "无scanCSV"])
@pytest.mark.parametrize("page", ["回测报告", "个股K线", "信号"])
def test_three_pages_render_without_exception(tmp_path, page, with_scan):
    if with_scan:
        scan = tmp_path / "output" / "scan"
        scan.mkdir(parents=True)
        (scan / "2026-08-21.csv").write_text(
            SCAN_HEADER + "2026-08-21,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n",
            encoding="utf-8")
    at = _at_page(tmp_path, page)
    assert not at.exception, f"页面 {page}（with_scan={with_scan}）抛异常: {at.exception}"


def test_list_runs_puts_newest_first_regardless_of_strategy_name(tmp_path, monkeypatch):
    out = tmp_path / "output"
    for name in ("ma_cross_20260817_121152", "donchian_20260817_123313",
                 "ma_cross_20200101_000000"):
        _complete_run(out, name, {})

    _load_dashboard(tmp_path, monkeypatch, "信号")
    mod = app_module("ui")

    assert [p.name for p in mod.list_runs()] == [
        "donchian_20260817_123313",
        "ma_cross_20260817_121152",
        "ma_cross_20200101_000000",
    ]


def test_shared_paths_follow_the_dashboard_that_loaded_them(tmp_path, monkeypatch):
    roots = [tmp_path / "one", tmp_path / "two"]
    seen = []
    # 要连着加载两次：第二次 import ui 拿到的还是第一次的模块对象，缺了 ui.bind(ROOT) 路径就停在第一个目录。
    for i, root in enumerate(roots):
        (root / "output").mkdir(parents=True)
        stub_navigation(monkeypatch, "使用说明")
        spec = importlib.util.spec_from_file_location(f"dashboard_bind_{i}",
                                                     copy_app(root))
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
        ui = app_module("ui")
        seen.append((ui.ROOT, ui.OUTPUT, ui.RUNS_DIR, ui.CONFIG_PATH, ui.CACHE_DIR,
                     ui.SYMBOLS_PATH))

    assert seen == [(r, r / "output", r / "output" / "runs",
                     r / "config" / "settings.yaml", r / "data" / "cache",
                     r / "data" / "symbols.parquet")
                    for r in roots]


def test_no_app_module_copies_the_shared_paths_at_import_time():
    hits = [f"{p.name}:{i}"
            for p in APP_FILES
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
            if line.startswith("from ui import")]
    assert hits == [], f"这些地方把 ui 的路径常量在 import 时绑死了: {hits}"
