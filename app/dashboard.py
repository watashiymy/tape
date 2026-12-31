from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import chart_link  # noqa: E402
import guide  # noqa: E402
import journal_ui  # noqa: E402
import stock_search  # noqa: E402
import theme  # noqa: E402
import stops_ui  # noqa: E402
import ui  # noqa: E402
import pages_guide  # noqa: E402
import pages_research  # noqa: E402
from pages_backtest import page_backtest  # noqa: E402
from pages_console import page_console  # noqa: E402
from pages_home import page_home  # noqa: E402
from pages_journal_entry import page_journal_entry  # noqa: E402
from pages_journal_report import page_journal_report  # noqa: E402
from pages_kline import page_kline  # noqa: E402
from pages_signals import page_signals  # noqa: E402
from pages_universe import page_universe  # noqa: E402

ui.bind(ROOT)

st.set_page_config(page_title=theme.PAGE_TITLE, layout="wide",
                   initial_sidebar_state=theme.SIDEBAR_WIDTH)
theme.inject()
st.logo(theme.BRAND_LOGO, size=theme.BRAND_LOGO_SIZE)

# url_path 不能改：旧书签指向 /journal。
ENTRY_PAGE = st.Page(page_journal_entry, title="记账", icon=":material/edit_note:",
                     url_path="journal")
GUIDE_PAGE_OBJS = {
    p.key: st.Page(pages_guide.RENDERERS[p.key], title=p.title, icon=p.icon,
                   url_path=p.url_path, visibility="hidden")
    for p in guide.GUIDE_PAGES
}
# 默认落在研究工作台。A 股市场概览仍可通过 “home” 页引用访问。
RESEARCH = {
    "desk": st.Page(pages_research.page_desk, title="研究工作台", icon=":material/space_dashboard:",
                    url_path="desk", default=True),
    "data": st.Page(pages_research.page_data, title="数据中心", icon=":material/database:", url_path="data"),
    "factors": st.Page(pages_research.page_factors, title="因子研究", icon=":material/science:", url_path="factors"),
    "lab": st.Page(pages_research.page_lab, title="组合回测", icon=":material/tune:", url_path="lab"),
    "experiments": st.Page(pages_research.page_experiments, title="实验记录", icon=":material/history:", url_path="experiments"),
    "tracking": st.Page(pages_research.page_tracking, title="模拟跟踪", icon=":material/radar:", url_path="tracking"),
}
HOME_PAGE = st.Page(page_home, title="市场概览",
                    icon=":material/monitoring:", url_path="home")
CONSOLE_PAGE = st.Page(page_console, title="任务控制台",
                       icon=":material/play_circle:", url_path="console")
SIGNALS_PAGE = st.Page(page_signals, title="信号",
                       icon=":material/notifications:", url_path="signals")
POSITIONS_PAGE = st.Page(page_journal_report, title="持仓与盈亏",
                         icon=":material/account_balance_wallet:", url_path="positions")
UNIVERSE_PAGE = st.Page(page_universe, title="信号池", icon=":material/list:",
                        url_path="universe")
KLINE_PAGE = st.Page(page_kline, title="个股K线", icon=":material/candlestick_chart:",
                     url_path="kline")
PAGES = {
    "": list(RESEARCH.values()),
    "A股工具": [
        HOME_PAGE,
        CONSOLE_PAGE,
        SIGNALS_PAGE,
        UNIVERSE_PAGE,
        st.Page(page_backtest, title="回测报告", icon=":material/assessment:",
                url_path="backtest"),
        KLINE_PAGE,
    ],
    "交易日志": [
        ENTRY_PAGE,
        POSITIONS_PAGE,
    ],
    "手册": list(GUIDE_PAGE_OBJS.values()),
}
# 自带的导航固定排在侧边栏最上面，搜索框放不到它前面，所以藏起来，自己画一份。
nav = st.navigation(PAGES, position="hidden")
# 键要手写，不能遍历 PAGES 取 p.url_path：默认页的是空串，没有运行上下文时（测试直接执行本文件）连这个属性都没有。
ui.bind_pages({**RESEARCH, "home": HOME_PAGE, **GUIDE_PAGE_OBJS, "journal": ENTRY_PAGE,
               "positions": POSITIONS_PAGE, "console": CONSOLE_PAGE, "signals": SIGNALS_PAGE,
               "universe": UNIVERSE_PAGE, "kline": KLINE_PAGE})
# 必须排在 st.navigation 之后：st.switch_page 只认已注册的页。
journal_ui.jump_if_requested(ENTRY_PAGE)
chart_link.jump_if_requested(KLINE_PAGE)
with st.sidebar:
    stock_search.render()
    with st.container(key=theme.NAV_KEY):
        for group, pages in PAGES.items():
            shown = [p for p in pages if p.visibility != "hidden"]
            if not shown:
                continue
            with st.container(gap="xsmall"):
                if group:
                    st.markdown(f":small[:gray[{group}]]")
                for page in shown:
                    st.page_link(page, width="stretch")
    st.caption("仅供学习研究，不构成投资建议。")
    if not ui.is_loopback(st.get_option("server.address")):
        st.warning("面板正监听非本机地址：同一网络里的人打开这个地址就能启动任务。"
                   "请从项目根目录启动，或加 `--server.address 127.0.0.1`；"
                   "切勿用 `--server.address 0.0.0.0` 暴露到局域网。")
if nav is not ENTRY_PAGE:
    # “记账”页的确认框还挂着就切到别的页时，要在这里撤掉，否则回来时它会自己弹出来。
    journal_ui.forget_asked()
stops_ui.forget_elsewhere(getattr(nav, "url_path", ""))
nav.run()
