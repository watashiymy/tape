import ast
import base64
import importlib.util
import re
import sys
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from tests.conftest import (PAGE_URL_PATHS, app_module, copy_app, goto_page,
                            path_to_element, stub_navigation)

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "app" / "dashboard.py"
SOURCE = DASHBOARD.read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")

_SPEC = importlib.util.spec_from_file_location("qd_theme_nav", ROOT / "app" / "theme.py")
theme = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(theme)

EXPECTED_GROUPS = {
    "": [
        ("研究工作台", ":material/space_dashboard:", "desk"),
        ("数据中心", ":material/database:", "data"),
        ("因子研究", ":material/science:", "factors"),
        ("组合回测", ":material/tune:", "lab"),
        ("实验记录", ":material/history:", "experiments"),
        ("模拟跟踪", ":material/radar:", "tracking"),
    ],
    "A股工具": [
        ("市场概览", ":material/monitoring:", "home"),
        ("任务控制台", ":material/play_circle:", "console"),
        ("信号", ":material/notifications:", "signals"),
        ("信号池", ":material/list:", "universe"),
        ("回测报告", ":material/assessment:", "backtest"),
        ("个股K线", ":material/candlestick_chart:", "kline"),
    ],
    "交易日志": [
        ("记账", ":material/edit_note:", "journal"),
        ("持仓与盈亏", ":material/account_balance_wallet:", "positions"),
    ],
    "手册": [
        ("使用说明", ":material/menu_book:", "guide"),
        ("读懂回测", ":material/insights:", "guide-metrics"),
        ("边界与安全", ":material/shield:", "guide-limits"),
    ],
}
EXPECTED_PAGES = [page for group in EXPECTED_GROUPS.values() for page in group]


def test_the_brand_is_tape_with_a_chinese_subtitle():
    assert theme.BRAND == "TAPE"
    assert theme.BRAND_SUB == "多市场日线研究"


def test_the_brand_logo_is_a_self_contained_svg_data_uri():
    assert theme.BRAND_LOGO.startswith("data:image/svg+xml;base64,")
    svg = base64.b64decode(theme.BRAND_LOGO.split(",", 1)[1]).decode("utf-8")
    assert svg == theme.BRAND_SVG
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert f">{theme.BRAND}<" in svg and f">{theme.BRAND_SUB}<" in svg


def test_the_brand_logo_is_serif_uppercase_with_open_tracking():
    svg = theme.BRAND_SVG
    assert theme.BRAND.isupper()
    assert theme.SERIF in svg, "标题没用项目的衬线字体栈"
    assert theme.SANS in svg, "副标没用项目的无衬线字体栈"
    assert "letter-spacing" in svg, "字距没放开"
    assert theme.TEXT in svg and theme.MUTED in svg, "色值必须取自色板"


def test_the_browser_tab_is_named_after_the_brand():
    assert theme.PAGE_TITLE.startswith(theme.BRAND)
    assert theme.BRAND_SUB in theme.PAGE_TITLE
    m = re.search(r"set_page_config\(([^)]*)\)", SOURCE)
    assert m, "面板必须调用 st.set_page_config"
    assert "quant_demo" not in m.group(1), f"标签页还挂着旧名字: {m.group(1)}"
    assert "theme.PAGE_TITLE" in m.group(1), f"标签页名没走 theme: {m.group(1)}"


def test_the_sidebar_brand_replaces_the_old_plain_title():
    assert "st.logo(" in SOURCE, "品牌块必须走 st.logo（导航之上唯一的位置）"
    assert "theme.BRAND_LOGO" in SOURCE, "logo 图必须取自 theme（单一来源）"
    assert "st.sidebar.title(" not in SOURCE, "旧的 quant_demo 侧栏标题应已删掉"


def test_the_readme_calls_the_panel_by_its_name():
    assert theme.BRAND in README, "README 里没提到面板叫 TAPE"


def _declared_pages(tmp_path, monkeypatch, title: str = "使用说明"):
    pages = stub_navigation(monkeypatch, title)
    monkeypatch.delitem(sys.modules, "theme", raising=False)
    spec = importlib.util.spec_from_file_location(
        f"dashboard_nav_{title}", copy_app(tmp_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, pages


def test_pages_are_declared_in_the_designed_order_with_icons(tmp_path, monkeypatch):
    _, pages = _declared_pages(tmp_path, monkeypatch)
    actual = [(p.title, p.icon, p.url_path) for p in pages]
    assert actual == EXPECTED_PAGES


def test_navigation_groups_match_the_design(tmp_path, monkeypatch):
    _, pages = _declared_pages(tmp_path, monkeypatch)
    actual = {name: [(p.title, p.icon, p.url_path) for p in members]
              for name, members in pages.groups.items()}
    assert actual == EXPECTED_GROUPS


def test_the_manual_is_hidden_from_the_sidebar_but_still_registered(tmp_path, monkeypatch):
    _, pages = _declared_pages(tmp_path, monkeypatch)
    assert [p.title for p in pages.groups["手册"]] == ["使用说明", "读懂回测", "边界与安全"]
    hidden = [p.title for p in pages if p.visibility == "hidden"]
    assert hidden == ["使用说明", "读懂回测", "边界与安全"], hidden


def test_the_sidebar_menu_lists_the_visible_pages_under_their_groups(tmp_path):
    assert 'st.navigation(PAGES, position="hidden")' in SOURCE, "自带的导航没藏起来，侧栏里会有两份菜单"
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    links = [(e.proto.label, e.proto.icon) for e in at.sidebar.get("page_link")]
    visible = {name: pages for name, pages in EXPECTED_GROUPS.items() if name != "手册"}
    assert links == [(title, icon) for pages in visible.values() for title, icon, _ in pages]
    headings = [re.sub(r"\W|small|gray", "", m.value) for m in at.sidebar.markdown]
    assert headings == [name for name in visible if name]


def test_every_menu_row_sits_in_the_container_the_stylesheet_sizes_rows_in(tmp_path):
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    links = at.sidebar.get("page_link")
    assert links
    for link in links:
        around = [getattr(node, "key", None) for node in path_to_element(at, link)]
        assert theme.NAV_KEY in around, f"“{link.proto.label}”不在菜单容器里，行高回到框架原来的"


def test_the_journal_group_holds_exactly_the_two_split_pages(tmp_path, monkeypatch):
    _, pages = _declared_pages(tmp_path, monkeypatch)
    assert [p.title for p in pages.groups["交易日志"]] == ["记账", "持仓与盈亏"]
    assert "交易日志" not in {p.title for p in pages}, "老的整页不该还挂在侧栏上"


def test_the_record_jump_targets_the_entry_subpage(tmp_path, monkeypatch):
    mod, pages = _declared_pages(tmp_path, monkeypatch)
    assert mod.ENTRY_PAGE.title == "记账"
    assert mod.ENTRY_PAGE is pages.groups["交易日志"][0], \
        "跳转目标必须就是侧栏里那一页（另造一个同名 Page 会跳到未注册的页上）"
    assert "journal_ui.jump_if_requested(ENTRY_PAGE)" in SOURCE, \
        "跳页钩子没接到 ENTRY_PAGE 上"


def test_the_research_desk_is_the_first_page(tmp_path, monkeypatch):
    _, pages = _declared_pages(tmp_path, monkeypatch)
    assert pages[0].title == "研究工作台"


def test_the_research_desk_is_the_only_default_page(tmp_path, monkeypatch):
    _, pages = _declared_pages(tmp_path, monkeypatch)
    assert [p.title for p in pages if p.default] == ["研究工作台"]


def test_url_paths_are_unique_and_match_the_test_helper(tmp_path, monkeypatch):
    _, pages = _declared_pages(tmp_path, monkeypatch)
    paths = [p.url_path for p in pages]
    assert len(set(paths)) == len(paths), f"URL 路径有重复: {paths}"
    assert {p.title: p.url_path for p in pages} == PAGE_URL_PATHS


def test_navigation_uses_the_native_api_not_a_radio():
    assert "st.navigation(" in SOURCE and "st.Page(" in SOURCE
    radios = [n for n in ast.walk(ast.parse(SOURCE))
              if isinstance(n, ast.Attribute) and n.attr == "radio"]
    assert radios == [], "侧栏圆点选择器应已删掉"


def test_a_page_intro_is_only_written_for_a_page_that_exists(tmp_path, monkeypatch):
    _, pages = _declared_pages(tmp_path, monkeypatch)
    intro = app_module("ui").PAGE_INTRO
    assert set(intro) == {"记账", "持仓与盈亏"} and set(intro) < {p.title for p in pages}


def test_the_sidebar_has_no_radio_widget_left(tmp_path):
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    assert at.sidebar.radio == [], "侧栏还留着圆点选择器"


def test_the_research_desk_is_the_landing_page(tmp_path):
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    heads = [e.proto.body for e in at.get("html") if 'class="qd-head"' in e.proto.body]
    assert len(heads) == 1, heads
    assert 'class="qd-title">研究工作台<' in heads[0], heads[0]


@pytest.mark.parametrize("title", [p[0] for p in EXPECTED_PAGES])
def test_every_page_renders_without_exception(tmp_path, title):
    at = goto_page(AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(),
                   title)
    assert not at.exception, f"页面 {title} 抛异常: {at.exception}"
    heads = [e.proto.body for e in at.get("html") if 'class="qd-head"' in e.proto.body]
    assert any(f'class="qd-title">{title}<' in h for h in heads), \
        f"切到 {title} 却渲染出了别的页: {heads}"


def test_page_ref_fails_loudly_on_an_unregistered_key(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "qd_ui_pageref", Path(__file__).resolve().parent.parent / "app" / "ui.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qd_ui_pageref"] = mod
    spec.loader.exec_module(mod)

    with pytest.raises(KeyError, match="还没登记"):
        mod.page_ref("no-such-page")

    sentinel = object()
    mod.bind_pages({"guide": sentinel})
    assert mod.page_ref("guide") is sentinel
    mod.bind_pages({})
    with pytest.raises(KeyError):
        mod.page_ref("guide")
