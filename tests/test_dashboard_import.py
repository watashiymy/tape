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


def test_signal_page_keeps_leading_zero_symbols(tmp_path, monkeypatch):
    sig = tmp_path / "output" / "signals"
    sig.mkdir(parents=True)
    header = "symbol,date,strategy,signal,close\n"
    (sig / "2026-08-14.csv").write_text(
        header + "000333,2026-08-14,ma_cross,buy,10.0\n", encoding="utf-8")
    (sig / "2026-08-13.csv").write_text(
        header + "000001,2026-08-13,ma_cross,sell,9.0\n", encoding="utf-8")

    _, frames = _load_dashboard(tmp_path, monkeypatch, "信号")

    assert [f["symbol"].tolist() for f in frames] == [["000333"], ["000001"]]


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


@pytest.mark.parametrize("page", ["回测报告", "个股K线"])
def test_run_selector_displays_the_strategy_label_not_the_key(tmp_path, page):
    _complete_run(tmp_path / "output", "ma_cross_20260817_121152", {"n_trades": 1})
    at = _at_page(tmp_path, page)
    assert not at.exception, at.exception
    box = at.selectbox[0]
    assert box.options == ["双均线交叉 2026-08-17 12:11"], box.options
    assert box.value.name == "ma_cross_20260817_121152", "底层值仍指向原目录"


def test_signal_and_scan_tables_display_strategy_labels(tmp_path, monkeypatch):
    sig = tmp_path / "output" / "signals"
    sig.mkdir(parents=True)
    header = "date,symbol,strategy,action,close\n"
    (sig / "2026-08-24.csv").write_text(
        header + "2026-08-24,000333,ma_cross,buy,10.0\n", encoding="utf-8")
    (sig / "2026-08-21.csv").write_text(
        header + "2026-08-21,000001,donchian,sell,9.0\n", encoding="utf-8")
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-24.csv").write_text(
        SCAN_HEADER + "2026-08-24,000020,深华发A,donchian,11.74,-5.09,2.9e8,4.22\n",
        encoding="utf-8")

    _, frames = _load_dashboard(tmp_path, monkeypatch, "信号")

    shown = [f["strategy"].tolist() for f in frames if "strategy" in f.columns]
    assert shown == [["双均线交叉"], ["唐奇安通道突破"], ["唐奇安通道突破"]], shown
    assert "ma_cross" in (sig / "2026-08-24.csv").read_text(encoding="utf-8"), \
        "数据文件照旧存键"


def test_half_written_run_does_not_shadow_complete_run(tmp_path):
    out = tmp_path / "output"
    _complete_run(out, "ma_cross_20260817_121152", {"n_trades": 7})
    broken = out / "ma_cross_20260824_151600"
    broken.mkdir(parents=True)
    (broken / "metrics.json").write_text('{"n_trades": 1}', encoding="utf-8")
    at = _at_page(tmp_path)
    assert not at.exception
    assert at.selectbox[0].value.name == "ma_cross_20260817_121152"


SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"


def _goto_signals(tmp_path) -> AppTest:
    return _at_page(tmp_path, "信号")


def test_scan_block_prompts_the_start_button_when_no_csv(tmp_path):
    at = _goto_signals(tmp_path)
    assert not at.exception
    infos = [i.value for i in at.info]
    assert any("全市场扫描" in i and "开始" in i for i in infos), \
        f"无扫描 CSV 时应指路到「全市场扫描」的「开始」，实际 info: {infos}"
    assert not any("run_market_scan" in i for i in infos), "空态不该再给命令行"


def test_scan_block_shows_latest_csv_even_without_daily_signals(tmp_path, monkeypatch):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-20.csv").write_text(
        SCAN_HEADER + "2026-08-20,600000,浦发银行,ma_cross,10.0,1.0,5e8,2.0\n",
        encoding="utf-8")
    (scan / "2026-08-21.csv").write_text(
        SCAN_HEADER + "2026-08-21,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n",
        encoding="utf-8")

    _, frames = _load_dashboard(tmp_path, monkeypatch, "信号")

    assert [f["symbol"].tolist() for f in frames] == [["000020"]], \
        "应只展示最新一份扫描 CSV（2026-08-21），且保留前导零"


def test_scan_block_renders_after_daily_signals(tmp_path, monkeypatch):
    sig = tmp_path / "output" / "signals"
    sig.mkdir(parents=True)
    (sig / "2026-08-21.csv").write_text(
        "symbol,date,strategy,signal,close\n000333,2026-08-21,ma_cross,buy,10.0\n",
        encoding="utf-8")
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-21.csv").write_text(
        SCAN_HEADER + "2026-08-21,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n",
        encoding="utf-8")

    _, frames = _load_dashboard(tmp_path, monkeypatch, "信号")

    assert [f["symbol"].tolist() for f in frames] == [["000333"], ["000020"]]


def test_scan_block_shows_scan_date(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-21.csv").write_text(
        SCAN_HEADER + "2026-08-21,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n",
        encoding="utf-8")
    at = _goto_signals(tmp_path)
    assert not at.exception
    sections = [e.proto.body for e in at.get("html")
                if 'class="qd-section"' in e.proto.body]
    assert any("2026-08-21" in s for s in sections), \
        f"扫描区块标题应含扫描日期，实际小标题: {sections}"


def test_scan_block_empty_csv_says_no_signal(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-21.csv").write_text(SCAN_HEADER, encoding="utf-8")
    at = _goto_signals(tmp_path)
    assert not at.exception
    assert any("无新信号" in m.value for m in at.markdown), \
        f"空扫描结果应显示'无新信号'，实际 markdown: {[m.value for m in at.markdown]}"


def test_scan_block_corrupt_csv_shows_error_not_crash(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-24.csv").write_bytes(b"")
    at = _goto_signals(tmp_path)
    assert not at.exception, f"损坏扫描 CSV 不该崩页: {at.exception}"
    assert at.error, "应出现提示删除损坏扫描文件的 st.error"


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
