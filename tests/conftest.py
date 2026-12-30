import json
import shutil
import sys
from pathlib import Path

import pandas as pd
import pytest
import streamlit as st
from streamlit.proto.WidgetStates_pb2 import WidgetState
from streamlit.testing.v1 import AppTest
from streamlit.util import calc_hash

REQUIRED = ["open", "high", "low", "close", "volume", "amount"]

APP_DIR = Path(__file__).resolve().parent.parent / "app"
APP_FILES = sorted(APP_DIR.glob("*.py"))


def copy_app(tmp_path: Path) -> Path:
    """dashboard.py 的 ROOT 由 __file__ 推出，复制后产物全落在 tmp_path；直接跑仓库那份会读到、甚至停掉真任务。
    任务脚本仍是仓库里的绝对路径：点“开始”的测试要先替换 process.start，否则会真的跑起来。
    """
    app_dir = tmp_path / "app"
    shutil.copytree(APP_DIR, app_dir, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    return app_dir / "dashboard.py"


PAGE_URL_PATHS = {
    "市场概览": "home",
    "使用说明": "guide",
    "读懂回测": "guide-metrics",
    "边界与安全": "guide-limits",
    "任务控制台": "console",
    "信号": "signals",
    "记账": "journal",
    "持仓与盈亏": "positions",
    "信号池": "universe",
    "回测报告": "backtest",
    "个股K线": "kline",
}


def goto_page(at: AppTest, title: str) -> AppTest:
    # 公开的 switch_page 只认磁盘上的页面文件，函数页只能靠设 _page_hash（url_path 的哈希）来切。
    at._page_hash = calc_hash(PAGE_URL_PATHS[title])
    return at.run()


def element_path(at: AppTest, key: str) -> tuple:
    def walk(node, trail):
        for child in getattr(node, "children", {}).values():
            if getattr(child, "key", None) == key:
                return (*trail, node)
            found = walk(child, (*trail, node))
            if found is not None:
                return found
        return None
    path = walk(at._tree, ())
    assert path is not None, f"页面上找不到 {key}"
    return path


def path_to_element(at: AppTest, target) -> tuple:
    def walk(node, trail):
        for child in getattr(node, "children", {}).values():
            if child is target:
                return (*trail, node)
            found = walk(child, (*trail, node))
            if found is not None:
                return found
        return None
    path = walk(at._tree, ())
    assert path is not None, "页面上找不到那个元素"
    return path


def _is_column_row(block) -> bool:
    return any(getattr(c, "type", "") == "column" for c in getattr(block, "children", {}).values())


def element_slot(at: AppTest, key: str) -> tuple:
    """从根往下每层的（第几个孩子, 类型）；两个控件的结果相同，就是先后出现在同一个位置。"""
    path = element_path(at, key)
    trail = []
    for parent, child in zip(path, path[1:]):
        trail.append((list(parent.children.values()).index(child), getattr(child, "type", "?")))
    last = next(i for i, c in enumerate(path[-1].children.values())
                if getattr(c, "key", None) == key)
    return (*trail, (last, "widget"))


def sits_on_the_right(at: AppTest, key: str) -> bool:
    path = element_path(at, key)
    aligned_at = None
    for i in range(len(path) - 1, -1, -1):
        node = path[i]
        kind = getattr(node, "type", "")
        if kind == "column":
            columns = list(path[i - 1].children.values())
            # 找到靠右的容器后还要查外面每一层分栏：它若在左边那一栏里，按钮右边仍空着。
            if columns[-1] is not node:
                return False
            if aligned_at is None and i == len(path) - 1:
                weights = [c.weight for c in columns]
                # 直接放在宽栏里的按钮靠在那一栏的左缘，栏宽不超过整行四分之一才算靠右。
                if weights[-1] > sum(weights) / 4:
                    return False
                aligned_at = i
        elif aligned_at is None and kind == "flex_container" and not _is_column_row(node):
            flex = node.proto.flex_container
            if flex.direction == flex.Direction.HORIZONTAL:
                if flex.justify == flex.Justify.JUSTIFY_END:
                    aligned_at = i
                # 随内容宽的横向容器只是把几个按钮捆成一组，摆在哪由外层决定，所以继续往外找。
                elif not node.proto.width_config.use_content:
                    return False
    return aligned_at is not None


def action_button_keys(at: AppTest) -> list[str]:
    """表格里 ButtonColumn 的按钮不是按钮元素，这里不包含。"""
    def walk(node):
        for child in getattr(node, "children", {}).values():
            if getattr(child, "type", "") in ("button", "download_button"):
                yield child.key
            yield from walk(child)
    return [k for k in walk(at.main) if k]


class FakePage:
    """bare 模式（importlib 直接 exec dashboard.py）没有 ScriptRunContext，真的 st.Page 什么都不画，测不到东西。"""

    def __init__(self, page, *, title=None, icon=None, url_path=None,
                 default=False, visibility="visible"):
        self.page = page
        self.title = title
        self.icon = icon
        self.url_path = url_path
        self.default = default
        self.visibility = visibility

    def run(self) -> None:
        self.page()


class NavPages(list):
    def __init__(self) -> None:
        super().__init__()
        self.groups: dict[str, list[FakePage]] = {}


def stub_navigation(monkeypatch, title: str) -> NavPages:
    pages = NavPages()

    def _page(*args, **kwargs) -> FakePage:
        return FakePage(*args, **kwargs)

    def _navigation(items, **_kwargs) -> FakePage:
        groups = dict(items) if isinstance(items, dict) else {"": list(items)}
        pages.groups = {name: list(members) for name, members in groups.items()}
        pages[:] = [p for members in pages.groups.values() for p in members]
        picked = [p for p in pages if p.title == title]
        if not picked:
            raise AssertionError(
                f"面板里没有标题为 {title!r} 的页：{[p.title for p in pages]}")
        return picked[0]

    monkeypatch.setattr(st, "Page", _page)
    monkeypatch.setattr(st, "navigation", _navigation)
    return pages


def app_module(name: str):
    """必须先 exec 过 dashboard.py：sys.modules 里可能是上一个测试留下的那份，路径指向别的 tmp 目录，
    要靠 dashboard.py 里的 ui.bind(ROOT) 重新钉住，否则断言会读错目录却照样通过。
    """
    mod = sys.modules.get(name)
    assert mod is not None, f"app 模块 {name!r} 还没被加载：先 exec 一遍 dashboard.py"
    return mod


def click_row_button(at: AppTest, column: str, row: int, label: str,
                     *, dataframe: int = 0) -> AppTest:
    """AppTest 没有 ButtonColumn 的 .click()，只能照前端的格式塞一条 WidgetState，on_click 才会真的被调用。"""
    proto = at.get("dataframe")[dataframe].proto
    assert column in proto.button_click_widgets, \
        f"第 {dataframe} 张表没有按钮列 {column!r}：{dict(proto.button_click_widgets)}"
    states = at._tree.get_widget_states()
    state: WidgetState = states.widgets.add()
    state.id = proto.button_click_widgets[column]
    state.string_trigger_value.data = json.dumps({"row": row, "label": label})
    return at._run(widget_state=states)


def select_in_table(at: AppTest, *, rows=(), columns=(), cells=(), dataframe: int = 0,
                    click: str | None = None) -> AppTest:
    """AppTest 没有 st.dataframe 的选行，只能照前端的格式塞一条 WidgetState。真的浏览器这样发：
    点格子时 rows 还是原来那行、cells 是新的；点最左边的圆圈时反过来；点表头时另外多一个 columns。
    点别的按钮时，前端会把表格现在的选中情况一起带上，用 click 来测。
    """
    element = at.get("dataframe")[dataframe]
    assert element.proto.id, f"第 {dataframe} 张表不能选（proto.id 为空）"
    states = at._tree.get_widget_states()
    if click is not None:
        pressed: WidgetState = states.widgets.add()
        pressed.id = at.button(key=click).id
        pressed.trigger_value = True
    state: WidgetState = states.widgets.add()
    state.id = element.proto.id
    state.string_value = json.dumps({"selection": {
        "rows": [*rows], "columns": [*columns], "cells": [list(c) for c in cells]}})
    return at._run(widget_state=states)


def edit_table(at: AppTest, edits: dict[int, dict], *, dataframe: int = 0,
               click: str | None = None) -> AppTest:
    """AppTest 不认识 data_editor，下一次 run() 不会带上它的状态：要按的按钮必须用 click 在同一次注入里按，
    否则编辑会丢，而“文件没变”这类断言照样通过。
    """
    element = at.get("dataframe")[dataframe]
    assert element.proto.id, \
        f"第 {dataframe} 张表不是 st.data_editor（proto.id 为空），改不动"
    states = at._tree.get_widget_states()
    state: WidgetState = states.widgets.add()
    state.id = element.proto.id
    state.string_value = json.dumps({
        "edited_rows": {str(row): values for row, values in edits.items()},
        "added_rows": [], "deleted_rows": [],
    })
    if click is not None:
        pressed: WidgetState = states.widgets.add()
        pressed.id = at.button(key=click).id
        pressed.trigger_value = True
    return at._run(widget_state=states)


def make_bars(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    for col, default in [("adj_factor", 1.0), ("trade_status", 1), ("is_st", 0)]:
        if col not in df.columns:
            df[col] = default
        else:
            # 只有部分行给了该列时，pandas 会把其余行填成 NaN：不 fillna，这些行会被当成不可交易过滤掉；
            # 不 astype，dtype 会变成 float，与线上的 int 不符，而 1.0 == 1 让断言察觉不到。
            df[col] = df[col].fillna(default).astype(type(default))
    # 必填列漏写会得到一列 NaN，而 NaN 参与比较恒为 False：信号静默不出，测试照样通过。
    missing = [c for c in REQUIRED if c not in df.columns or df[c].isna().any()]
    if missing:
        raise ValueError(f"make_bars: 必填列缺失或含 NaN: {missing}")
    return df


FIXTURES_MARKET = Path(__file__).resolve().parent / "fixtures" / "market"
FROZEN_NOW = None


def _frozen_now():
    from datetime import datetime, time
    from quant.market import sources
    m = sources.parse_tencent_minute((FIXTURES_MARKET / "tencent_minute_sh000001.bin").read_bytes(),
                                     "sh000001")
    # 19:30 已过收盘截止时刻和收盘数据的就绪时刻，首页按收盘后的样子渲染。
    return datetime.combine(m.trade_date, time(19, 30))


def fixture_http_get(url: str, headers=None) -> bytes:
    from quant.market.sources import FetchError
    if "minute/query?code=" in url:
        return (FIXTURES_MARKET / f"tencent_minute_{url.rsplit('=', 1)[1]}.bin").read_bytes()
    if "newfqkline" in url:
        return (FIXTURES_MARKET / f"tencent_kline_{url.split('param=')[1].split(',')[0]}.bin").read_bytes()
    table = {"qt.gtimg.cn/q=": "tencent_quotes.bin", "hq.sinajs.cn": "sina_quotes.bin",
             "getTopicZDFenBu": "em_fenbu.bin", "getTopicZTPool": "em_ztpool.bin",
             "getTopicZBPool": "em_zbpool.bin"}
    for frag, name in table.items():
        if frag in url:
            return (FIXTURES_MARKET / name).read_bytes()
    raise FetchError(f"离线替身没有这个 URL: {url}")


@pytest.fixture(autouse=True)
def keep_the_main_module(monkeypatch):
    """AppTest 跑脚本时把 sys.modules["__main__"] 换成那份脚本，跑完不换回来；之后用 spawn 起子进程的测试
    会在子进程里重跑它，脚本若已被删掉，子进程直接以退出码 1 结束。
    """
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])


@pytest.fixture(autouse=True)
def no_real_schedule(monkeypatch):
    """任何测试都不许碰这台电脑上真的定时项和系统通知。"""
    from quant.runner import autorun
    monkeypatch.setattr(autorun, "supported", lambda: False)
    monkeypatch.setenv("TAPE_LAUNCH_AGENTS_DIR", "/nonexistent/LaunchAgents")
    monkeypatch.setenv("TAPE_LAUNCHCTL", "/usr/bin/false")
    monkeypatch.setenv("TAPE_OSASCRIPT", "/usr/bin/false")


@pytest.fixture(autouse=True)
def no_real_watch(monkeypatch):
    """任何测试都不许真的启动盯盘程序，也不许留下替面板看着它的那条线程。"""
    from quant.watch import keeper

    def refused(*args, **kwargs):
        raise AssertionError("测试里要真的启动盯盘程序")

    monkeypatch.setattr(keeper, "_spawn", refused)
    monkeypatch.setattr(keeper, "keep", lambda root: False)


@pytest.fixture(autouse=True)
def offline_market(request, monkeypatch):
    """每个 AppTest 都会先渲染落地页“市场概览”，所以离线取数和冻结时钟对全部面板测试生效，不只是首页的。"""
    from quant import market
    from quant.market import live
    import requests.adapters

    monkeypatch.setattr(live, "HTTP_GET", fixture_http_get)
    frozen = _frozen_now()
    monkeypatch.setattr(market, "now", lambda: frozen)
    if request.node.get_closest_marker("network") is None:
        def _blocked(self, req, *a, **k):
            raise AssertionError(f"测试里发生了真实联网: {req.url}")
        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", _blocked)
    st.cache_data.clear()
    live.STORE.reset()
    yield
    st.cache_data.clear()
    live.STORE.reset()


@pytest.fixture
def chain_elsewhere():
    """假装另一个进程里有一串任务在跑，跑到了第几件由参数定；测试结束时松开。"""
    from quant.runner import process
    turns = []

    def begin(runs_dir: Path, job: str = "market_scan", step: int = 2, total: int = 3,
              pid: int = 999999) -> process.Turn:
        turn = process.take_turn(runs_dir)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(process.os, "getpid", lambda: pid)
            turn.mark(job, step, total)
        turns.append(turn)
        return turn
    yield begin
    for turn in turns:
        try:
            turn.close()
        except OSError:
            pass


_FAKE_LAUNCHCTL = """#!/bin/sh
here="$(dirname "$0")"
echo "$@" >> "$here/calls"
case "$1" in
  print) [ -f "$here/loaded" ] || exit 113 ;;
  bootstrap) [ -f "$here/refuse" ] && { echo "Bootstrap failed: 5" >&2; exit 5; }; touch "$here/loaded" ;;
  bootout) rm -f "$here/loaded" ;;
esac
"""


@pytest.fixture
def fake_launchd(tmp_path_factory, monkeypatch) -> Path:
    """里面的 loaded 文件表示定时项已加载；放一个 refuse 文件，加载就会被拒绝。"""
    from quant.runner import autorun
    folder = tmp_path_factory.mktemp("launchd")
    command = folder / "launchctl"
    command.write_text(_FAKE_LAUNCHCTL, encoding="utf-8")
    command.chmod(0o755)
    monkeypatch.setattr(autorun, "supported", lambda: True)
    monkeypatch.setenv("TAPE_LAUNCH_AGENTS_DIR", str(folder / "LaunchAgents"))
    monkeypatch.setenv("TAPE_LAUNCHCTL", str(command))
    return folder
