from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from tests.conftest import APP_FILES, copy_app, goto_page, stub_navigation

ROOT = Path(__file__).resolve().parent.parent

# 调用废弃的 API 只打告警、不报错，AppTest 测不出来，只能在源码里查。
DEPRECATED = [
    ("use_container_width", 'width="stretch"（True）/ width="content"（False）'),
    ("components.html", "st.iframe"),
    ("components.v1.html", "st.iframe"),
    ("components.iframe(", "st.iframe"),
    ("components.html(", "st.html，或像 app/kline_view.py 那样声明自己的组件"),
]


def test_app_dir_has_python_files():
    assert APP_FILES, "app/ 下没找到 .py 文件，源码级断言会形同虚设"


@pytest.mark.parametrize("banned,replacement", DEPRECATED,
                         ids=[d[0] for d in DEPRECATED])
def test_no_deprecated_streamlit_api_in_app(banned, replacement):
    hits = [f"{p.relative_to(ROOT)}:{i}"
            for p in APP_FILES
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
            if banned in line]
    assert hits == [], f"仍在用废弃 API {banned}（应改为 {replacement}）: {hits}"


def _make_apptest(tmp_path) -> AppTest:
    return AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30)


def _at_backtest_page(tmp_path) -> AppTest:
    return goto_page(_make_apptest(tmp_path).run(), "回测报告")


def _complete_run(out: Path, name: str) -> Path:
    run = out / name
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"n_trades": 3}', encoding="utf-8")
    (run / "report.html").write_text(
        "<html><body><script>1</script>报告</body></html>", encoding="utf-8")
    (run / "trades.csv").write_text(
        "symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n"
        "000333,buy,2016-04-05,10.0,100,5.0,0.0,,\n", encoding="utf-8")
    return run


def test_backtest_page_renders_report_through_iframe(tmp_path, monkeypatch):
    import importlib.util
    import sys

    run = _complete_run(tmp_path / "output", "ma_cross_20260817_121152")
    dashboard = copy_app(tmp_path)
    # 清掉上一个测试留下的 theme 缓存，否则 dashboard.py 里的 import theme 解析失败也测不出来。
    monkeypatch.delitem(sys.modules, "theme", raising=False)
    srcs: list[object] = []
    stub_navigation(monkeypatch, "回测报告")
    monkeypatch.setattr(st, "iframe", lambda src, **k: srcs.append(src))
    monkeypatch.setattr(st, "dataframe", lambda *a, **k: None)
    spec = importlib.util.spec_from_file_location("dashboard_iframe_probe", dashboard)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert len(srcs) == 1, f"回测报告页应恰好嵌一次 report.html，实际 {srcs}"
    assert isinstance(srcs[0], Path), f"src 应是 Path（别自己 read_text）: {type(srcs[0])}"
    assert srcs[0] == run / "report.html"


def test_report_page_does_not_crash_with_real_iframe(tmp_path):
    _complete_run(tmp_path / "output", "ma_cross_20260817_121152")
    at = _at_backtest_page(tmp_path)
    assert not at.exception, f"回测报告页崩了: {at.exception}"


def test_run_dir_without_report_html_is_still_excluded(tmp_path):
    run = tmp_path / "output" / "ma_cross_20260824_151600"
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"n_trades": 1}', encoding="utf-8")
    (run / "trades.csv").write_text("symbol,action\n", encoding="utf-8")
    at = _at_backtest_page(tmp_path)
    assert not at.exception, f"缺 report.html 的半截目录不该崩页: {at.exception}"
    assert at.info, "半截目录应被排除并显示'暂无回测结果'提示"


def test_width_stretch_is_used_for_tables_and_charts(tmp_path):
    hits = [p.name for p in APP_FILES
            if 'width="stretch"' in p.read_text(encoding="utf-8")]
    assert hits, "app/ 下没有任何 width=\"stretch\"：表格/图表会缩成窄窄一条"
