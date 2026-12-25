from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

import guide
import theme
import update_ui
from quant import market
from quant.data import symbols
from quant.journal import store
from quant.market import lag
from quant.market.store import MarketStore
from quant.report import fmt
from quant.runner import autorun, jobs, process, steps, view
from quant.signal import scan_meta

# 别处一律写 ui.OUTPUT 这种形式：from ui import 会绑死 import 那一刻的值，bind 改不到。
ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "output"
RUNS_DIR = OUTPUT / "runs"
CONFIG_PATH = ROOT / "config" / "settings.yaml"
CACHE_DIR = ROOT / "data" / "cache"
SYMBOLS_PATH = ROOT / "data" / "symbols.parquet"
JOURNAL_PATH = ROOT / store.TRADES_PATH


def bind(root: Path) -> None:
    """dashboard.py 每轮都要调：本模块在进程里只加载一次，测试换到另一个临时目录后 __file__ 仍指向上一个。"""
    global ROOT, OUTPUT, RUNS_DIR, CONFIG_PATH, CACHE_DIR, SYMBOLS_PATH, JOURNAL_PATH
    ROOT = root
    OUTPUT = root / "output"
    RUNS_DIR = OUTPUT / "runs"
    CONFIG_PATH = root / "config" / "settings.yaml"
    CACHE_DIR = root / "data" / "cache"
    SYMBOLS_PATH = root / "data" / "symbols.parquet"
    JOURNAL_PATH = root / store.TRADES_PATH


# 页面模块从这里取 Page 对象：import dashboard 会把主脚本再执行一遍。
_PAGES: dict[str, object] = {}


def bind_pages(pages: dict) -> None:
    _PAGES.clear()
    _PAGES.update(pages)


def page_ref(key: str):
    if key not in _PAGES:
        raise KeyError(
            f"页 {key!r} 还没登记（已登记：{sorted(_PAGES)}）。"
            f"dashboard.py 建完 st.Page 之后必须调 ui.bind_pages()。")
    return _PAGES[key]


AUTO_REFRESH_S = "2s"
LOG_TAIL_LINES = 30
LOG_BOX_HEIGHT = 220
SCAN_TABLE_HEIGHT = 600
NAME_LOOKBACK_FILES = 30

PAGE_INTRO = {
    "市场概览": guide.HOME_LEAD,
    "使用说明": guide.guide_page("guide").lead,
    "读懂回测": guide.guide_page("guide_metrics").lead,
    "边界与安全": guide.guide_page("guide_limits").lead,
    "任务控制台": "启动任务、查看进度与结果；同时只跑一个。",
    "信号": guide.SIGNALS_INTRO,
    "记账": guide.JOURNAL_INTRO,
    "持仓与盈亏": guide.JOURNAL_REPORT_INTRO,
    "信号池": "增删「信号跟踪」每天盯着的那批标的，看它们在各个策略下现在是持有还是空仓。",
    "回测报告": "历史检验的结果。表里点一行看那次的报告，勾两行并排比。",
    "个股K线": guide.KLINE_INTRO,
}


LOOPBACK_ADDRESSES = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback(address) -> bool:
    # 没设地址时 streamlit 监听所有网卡，所以空值不能算本机。
    return str(address or "").strip().lower() in LOOPBACK_ADDRESSES


RUN_STAMP = fmt.RUN_STAMP

_REQUIRED_FILES = ("metrics.json", "report.html", "trades.csv")

SCAN_COLOR_COLUMNS = ("pct_chg",)
SIGNAL_COLOR_COLUMNS = ("action",)


def page_head(page: str, *, help_center: bool = True) -> None:
    update_ui.head(ROOT, page, PAGE_INTRO[page], console=page_ref("console"),
                   manual=page_ref("guide") if help_center else None)


def metric_grid(metrics: dict, per_row: int = 4) -> None:
    if versus := fmt.versus_text(metrics):
        st.html(theme.notice(versus, help=guide.RUNS_BENCHMARK_HELP, plain=True))
    items = list(fmt.METRIC_LABELS.items())
    for start in range(0, len(items), per_row):
        row = items[start:start + per_row]
        for col, (key, label) in zip(st.columns(per_row), row):
            value = metrics.get(key)
            short = key == "cagr" and key in metrics and value is None
            # 有「？」的在最右一列：提示框要往左展开，往右会伸出页面。
            col.html(theme.metric(label, fmt.fmt_metric(key, value),
                                  fmt.metric_color(key, value),
                                  subs=(guide.RUNS_NO_CAGR,) if short else fmt.benchmark_lines(metrics, key),
                                  help=guide.METRIC_HELP.get(key, ""), help_align="end"))


def data_table(df: pd.DataFrame, config: dict, empty_text: str, *,
               help: str = "", color_columns: tuple[str, ...] = (), styler=None,
               height: int | str = "auto") -> None:
    if not len(df):
        st.write(empty_text)
        return
    if help:
        st.html(theme.help_line(guide.TABLE_HELP_LABEL, help))
    data = styler or (fmt.direction_styler(df, color_columns) if color_columns else df)
    st.dataframe(data, width="stretch", column_config=config, hide_index=True,
                 height=height, placeholder=fmt.MISSING)


# 表格自带的工具条浮出来时会高过表格顶边 2.75rem（44 像素，streamlit 1.67 量的），盖住正上方靠右的控件。
# 上下各一道 16 像素的间隙加上这 16 像素才让得开；不能再小，page_link 可点的范围比它占的位置上下各多 4 像素。
TOOLBAR_ROOM = 16


def toolbar_room() -> None:
    st.space(TOOLBAR_ROOM)


def symbol_names(*, quiet: bool = False) -> dict[str, str]:
    names: dict[str, str] = {}
    scan_dir = OUTPUT / "scan"
    files = sorted(scan_dir.glob("*.csv"), reverse=True) if scan_dir.exists() else []
    # 扫描 CSV 排在清单前面：清单最多旧 7 天，而且后来变成 ST 的票已经不在清单里。
    for path in files[:NAME_LOOKBACK_FILES]:
        try:
            df = pd.read_csv(path, dtype={"symbol": str})
        except (ValueError, OSError):
            continue
        if "symbol" not in df.columns or "name" not in df.columns:
            continue
        for sym, name in zip(df["symbol"], df["name"]):
            names.setdefault(str(sym), name)
    for sym, name in _listing_names(quiet).items():
        names.setdefault(sym, name)
    return names


def _listing_names(quiet: bool) -> dict[str, str]:
    try:
        loaded = symbols.load_symbols(SYMBOLS_PATH)
    except RuntimeError as e:
        if not quiet:
            st.warning(f"{e} 名称暂时只能取自扫描结果，多数标的会显示 —。")
        return {}
    if loaded is None:
        return {}
    listing, _as_of = loaded
    return {str(s): n for s, n in zip(listing["symbol"], listing["name"])}


def latest_scan() -> Path | None:
    return scan_meta.latest_scan(OUTPUT / "scan")


def scan_scope_pill(csv_path: Path) -> str:
    try:
        text, tip = scan_meta.scope_badge(scan_meta.load_meta(csv_path))
    except RuntimeError as e:
        st.warning(str(e))
        text, tip = scan_meta.UNKNOWN_SCOPE, str(e)
    return theme.pill(text, view.PILL_IDLE, tip)


def _run_key(p: Path) -> tuple[str, str]:
    # 不能直接按目录名排：策略名在前，会压过后面的时间戳。
    m = RUN_STAMP.search(p.name)
    return (m.group(1) if m else "", p.name)


def list_runs() -> list[Path]:
    if not OUTPUT.exists():
        return []
    return sorted((p for p in OUTPUT.iterdir()
                   if p.is_dir() and all((p / f).exists() for f in _REQUIRED_FILES)),
                  key=_run_key, reverse=True)


def run_snapshot(run: Path) -> dict:
    try:
        snapshot = json.loads((run / "config_snapshot.json").read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return snapshot if isinstance(snapshot, dict) else {}


def run_titles(runs: list[Path]) -> dict[Path, str]:
    snapshots = {run: run_snapshot(run) for run in runs}
    groups = fmt.pool_groups(snapshots[run] for run in reversed(runs))
    return {run: fmt.run_title(run.name, snap, groups) for run, snap in snapshots.items()}


def run_symbols(run: Path) -> list[str]:
    universe = [str(s) for s in run_snapshot(run).get("universe") or []]
    if universe:
        return sorted(universe)
    # 早期的回测目录没有配置快照，只能从 kline_*.html 的文件名取代码。
    return sorted({p.stem.replace("kline_", "") for p in run.glob("kline_*.html")})


def market_store() -> MarketStore:
    return MarketStore(ROOT / "data" / "market")


PageLink = tuple[str, str, str] | tuple[str, str, str, dict]  # 页面键、链接文字、图标、网址参数
NoticeRow = tuple  # notice_row 的参数，从提示的 HTML 起按次序给，后面几项可以不给


def notice_card(rows: Sequence[NoticeRow]) -> None:
    if not rows:
        return
    with st.container(border=True):
        for row in rows:
            notice_row(*row)


def notice_row(html: str, page: str = "", label: str = "", icon: str = "", query: dict | None = None,
               actions: Callable[[], None] | None = None) -> None:
    """右边先是 actions 画的按钮，最右是链接；两样都不给就只有一句话。"""
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        # 句子要放在单独的容器里：直接放的话，句子一长，按钮会掉到下一行的左边。
        st.container().html(html)
        if not page and actions is None:
            return
        with st.container(horizontal=True, vertical_alignment="center", width="content"):
            if actions is not None:
                actions()
            if page:
                st.page_link(page_ref(page), label=label, icon=icon, query_params=query)


def resolve(path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else ROOT / p


def start_job(job_name: str, params: dict) -> None:
    try:
        argv = jobs.build_argv(job_name, params)
        process.start(job_name, argv, RUNS_DIR)
    except (ValueError, RuntimeError, OSError) as e:
        st.error(f"启动失败: {e}")
        return
    st.rerun()


def stop_job(state: process.RunState) -> None:
    process.stop(state, RUNS_DIR)
    st.rerun()


def rerun_job(job_name: str, state: process.RunState) -> None:
    # 不能直接拿 state.argv 重跑：状态文件是能手改的 JSON，反解后重建才过得了参数白名单。
    try:
        params = jobs.parse_argv(job_name, state.argv)
    except ValueError as e:
        st.error(f"无法重跑: {e}")
        return
    start_job(job_name, params)


def lag_text(late: lag.Lag) -> str:
    """数据是最近一个应该有的交易日的，返回空串。"""
    if late.bars is None:
        text = guide.HOME_LAG_DAYS if late.old else guide.HOME_LAG_UNSURE
        return text.format(n=late.days) if late.days else ""
    if not late.old:
        return ""
    return (guide.HOME_LAG_AT_LEAST if late.at_least else guide.HOME_LAG_BARS).format(n=late.bars)


def step_text(job_name: str) -> str:
    now, calendar = market.now(), market_store().load_calendar()
    if job_name == "backtest":
        return steps.backtest_status([fmt.run_label(p.name) for p in list_runs()]).text
    if job_name == "market_breadth":
        return steps.closes_status(autorun.closes(ROOT, autorun.target_day(now, calendar))).text
    status = (steps.scan_status(OUTPUT / "scan") if job_name == "market_scan"
              else steps.signal_status(OUTPUT / "signals"))
    late = "" if status.day is None else lag_text(
        lag.measure(status.day, now, calendar, market.BREADTH_READY))
    return f"{status.text}——{late}" if late else status.text


def running_row(state: process.RunState, prog, *, stop_key: str) -> str:
    note = view.no_progress_note(state)
    if note:
        prog = replace(prog, eta_s=None)
    head, detail = view.progress_lines(prog, view.elapsed_seconds(state), status=state.status)
    ratio = view.progress_ratio(prog)
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        if ratio is not None:
            st.progress(ratio, text=head)
        else:
            st.status(head, state="running")
        clicked = st.button(guide.CONSOLE_STOP, key=stop_key, icon=":material/stop:",
                            help=guide.stop_help(state.script))
    if clicked:
        stop_job(state)
    # 要排在进度行下面：放上面的话，它一冒出来就把停止按钮顶下去。
    if note:
        st.html(theme.notice(note))
    return detail


# 状态文件读不出来时用它，不能用 None：None 是「全空闲」，会被当成跑完了，报错与整页重跑来回打转。
BUSY_UNKNOWN = update_ui.UNKNOWN


def busy_changed(busy: str | None, was_busy: str) -> bool:
    return busy != BUSY_UNKNOWN and (busy or "") != was_busy


def control_bar(job_name: str) -> None:
    try:
        busy = process.any_running(RUNS_DIR)
    except RuntimeError as e:
        st.error(str(e))
        return
    (_bar_live if busy else _bar_idle)(job_name, busy or "")


def _bar(name: str) -> str | None:
    try:
        state = process.read_state(name, RUNS_DIR)
        busy = process.any_running(RUNS_DIR)
    except RuntimeError as e:
        st.error(str(e))
        return BUSY_UNKNOWN
    with st.container(border=True):
        _bar_row(name, state, busy)
        # 进度要排在按钮那一行下面：它在跑完时消失，放上面的话按钮会跟着上移到光标底下。
        if state is not None and state.status == process.RUNNING:
            _bar_running(name, state)
        elif state is not None and (found := view.failure_of(state)):
            st.html(theme.notice(guide.bar_failed(
                jobs.JOBS[name].label, view.started_text(state, date.today()), found.text)))
        if busy is not None and busy != name:
            st.caption(view.start_button_state(busy, name)[1])
        follow = view.bar_follow_up(busy, state.status if state is not None else None)
        if follow is not None:
            target, label = follow
            st.page_link(page_ref(target), label=label, icon=":material/play_circle:")
    return busy


def _bar_row(name: str, state: process.RunState | None, busy: str | None) -> None:
    disabled, _notice = view.start_button_state(busy, name)
    status_text = ""
    try:
        status_text = step_text(name)
    except RuntimeError as e:
        st.warning(str(e))
    text, action = st.columns([3, 1], vertical_alignment="center")
    text.html(theme.job_strip(jobs.JOBS[name].label, theme.pill(*view.status_pill(state)),
                              status_text))
    with action.container(horizontal=True, horizontal_alignment="right"):
        start = st.button(guide.CONSOLE_START[name], key=f"bar_start_{name}",
                          icon=":material/play_arrow:", disabled=disabled,
                          help=guide.BAR_START_HELP[name])
    if start:
        start_job(name, {})


def _bar_running(name: str, state: process.RunState) -> None:
    detail = running_row(state, jobs.JOBS[name].parser(process.read_log(state)),
                         stop_key=f"bar_stop_{name}")
    if detail:
        st.caption(detail)


@st.fragment(run_every=AUTO_REFRESH_S)
def _bar_live(job_name: str, was_busy: str) -> None:
    if busy_changed(_bar(job_name), was_busy):
        st.rerun()


@st.fragment
def _bar_idle(job_name: str, was_busy: str) -> None:
    _bar(job_name)


def run_period(run: Path, metrics: dict) -> tuple[str, ...]:
    if period := metrics.get("period"):
        return tuple(period)
    # 较早的回测没有存区间，净值表的头尾两行就是。
    try:
        rows = (run / "equity.csv").read_text(encoding="utf-8").split()[1:]
    except (ValueError, OSError):
        return ()
    return (rows[0][:10], rows[-1][:10]) if rows else ()


# 参数那一列很宽，收益要排在它前面，否则 1024 宽下看不到收益。
_OVERVIEW_COLUMNS = ("策略", "跑的时间", "股票", "总收益", "同期等权持有", "最大回撤", "夏普", "区间", "参数",
                     "趋势过滤", "ATR止损", "交易次数")
_OVERVIEW_NUMBERS = ("总收益", "同期等权持有", "最大回撤", "夏普", "交易次数")


def runs_overview(runs: list[Path]) -> pd.DataFrame:
    """数字列存成数，点表头才能按大小排；比率换成百分点，与 fmt.runs_column_config 要一起改。"""
    snapshots = {run: run_snapshot(run) for run in runs}
    groups = fmt.pool_groups(snapshots[run] for run in reversed(runs))
    rows = []
    for run, snap in snapshots.items():
        m = RUN_STAMP.search(run.name)
        try:
            metrics = json.loads((run / "metrics.json").read_text(encoding="utf-8"))
        except (ValueError, OSError):
            metrics = {}
        hold = (metrics.get("benchmarks") or {}).get("hold") or {}
        ratios = {"总收益": metrics.get("total_return"), "同期等权持有": hold.get("total_return"),
                  "最大回撤": metrics.get("max_drawdown")}
        rows.append({
            "策略": fmt.run_strategy(run.name),
            "跑的时间": fmt.run_stamp_label(m.group(1)) if m else fmt.MISSING,
            "股票": fmt.run_pool_text(snap, groups),
            "区间": " ~ ".join(d[:7] for d in run_period(run, metrics)) or fmt.MISSING,
            "参数": fmt.run_params_text(run.name, snap),
            "趋势过滤": fmt.run_overlay_text(snap, "trend_filter"),
            "ATR止损": fmt.run_overlay_text(snap, "atr_stop"),
            "夏普": metrics.get("sharpe"), "交易次数": metrics.get("n_trades"),
            **{name: None if x is None else x * 100 for name, x in ratios.items()}})
    table = pd.DataFrame(rows, columns=list(_OVERVIEW_COLUMNS))
    return table.assign(**{name: pd.to_numeric(table[name]) for name in _OVERVIEW_NUMBERS})
