from __future__ import annotations

import pandas as pd
import streamlit as st

import chart_link
import guide
import journal_ui
import pool
import scorecard_ui
import stops_ui
import theme
import ui
from quant.report import fmt
from quant.signal import scan_meta
from quant.strategy import strategy_label


def _row_actions(df: pd.DataFrame, names: dict[str, str], *, record_key: str,
                 chart_key: str) -> dict:
    """df 要传文件里的原始值，不能传 for_display 之后的：方向和策略换成中文后，
    卖出会被预填成买入，来源会记成「其他」，都不报错。
    """
    prefills = journal_ui.prefills(df, names)
    return {
        chart_link.COLUMN: chart_link.column(tuple(df["symbol"]), chart_key, prefills),
        journal_ui.RECORD_COLUMN: journal_ui.record_column(prefills, record_key),
    }


def _without_date(df: pd.DataFrame) -> pd.DataFrame:
    """日期已经写在小标题里。再占一列的话，1024 宽的窗口里后面的列和按钮会被挤出去。"""
    return df.drop(columns="date", errors="ignore")


def _add_column(symbols: tuple[str, ...]):
    return st.column_config.ButtonColumn(
        pool.ADD_COLUMN, on_click=pool.on_add,
        # 允许名单就用这张表自己的代码：扫描结果都出自扫描池，不必再联网核对。
        args=(symbols, ui.CONFIG_PATH, frozenset(symbols)),
        key=pool.ADD_CLICK_KEY, help=guide.POOL_ADD_HELP)


SCAN_STRATEGY_KEY = "scan_filter_strategies"


def _filter_by_strategy(df: pd.DataFrame) -> pd.DataFrame:
    """收合并过的表。筛过之后 strategy 换成筛中的那个策略，「记一笔」的来源才跟筛选一致。"""
    if "strategies" not in df.columns or df.empty:
        return df
    options = fmt.strategy_order(key for keys in df["strategies"] for key in keys)
    if len(options) < 2:
        return df
    # 只占左半边：紧挨着的表格会浮出工具条，盖住右端能点的东西。
    left, _ = st.columns([1, 1])
    picked = left.multiselect("按策略筛", options, default=[], key=SCAN_STRATEGY_KEY,
                              format_func=strategy_label, placeholder="不限",
                              help="留空 = 全部。同一只票被两个策略同时报出来只说明"
                                   "两套规则今天都满足，**不代表信号更强**。")
    if not picked:
        return df
    hits = [[k for k in keys if k in picked] for keys in df["strategies"]]
    keep = [bool(h) for h in hits]
    return df.assign(strategy=[h[0] if h else "" for h in hits])[keep].reset_index(drop=True)


def _scan_table(df: pd.DataFrame, names: dict[str, str]) -> None:
    table = _without_date(df)
    config = {**fmt.scan_column_config(),
              **_row_actions(df, names, record_key=journal_ui.SCAN_CLICK_KEY,
                             chart_key=chart_link.SCAN_CLICK_KEY)}
    try:
        table = pool.scan_table(table, pool.current(ui.CONFIG_PATH))
    except pool.CONFIG_ERRORS as e:
        st.caption(f"读不到信号池配置（{type(e).__name__}: {e}），本表暂不提供「＋ 加入」；"
                   "其余照常可用。详情见「信号池」页。")
    else:
        config[pool.ADD_COLUMN] = _add_column(tuple(str(s) for s in df["symbol"]))
    ui.data_table(chart_link.table(fmt.scan_display(journal_ui.record_table(table))), config,
                  "当日无新信号",
                  color_columns=ui.SCAN_COLOR_COLUMNS, height=ui.SCAN_TABLE_HEIGHT)


def scan_section(names: dict[str, str]) -> None:
    latest = ui.latest_scan()
    if latest is None:
        st.info(guide.EMPTY_STATES["scan"])
        return
    try:
        df = pd.read_csv(latest, dtype={"symbol": str})
    except (ValueError, OSError) as e:
        st.html(theme.section(f"全市场扫描（{scan_meta.scan_day(latest)}）",
                              ui.scan_scope_pill(latest)))
        st.error(f"扫描文件 {latest.name} 读取失败（{type(e).__name__}），"
                 f"多半是扫描中途被打断；请删除该文件后重新运行扫描。")
        return
    # 小标题里写着筛出几只，要等筛选框有了结果才写得出来，所以先占好它上面的位置。
    head = st.container()
    stocks = fmt.merge_strategies(df)
    # 表格和三列按钮要用合并、筛选后的同一份：按钮只按行号认票，两边不一致就会加错票、记错代码，而且不报错。
    shown = _filter_by_strategy(stocks)
    count = (f"报出 {len(stocks)} 只，共 {len(df)} 条信号" if len(shown) == len(stocks)
             else f"筛出 {len(shown)} / {len(stocks)} 只")
    head.html(theme.section(f"全市场扫描（{scan_meta.scan_day(latest)}）· {count}",
                            ui.scan_scope_pill(latest), help=guide.TABLE_HINTS["scan"]))
    _scan_table(shown, names)


def page_signals() -> None:
    ui.page_head("信号")
    pool.show_flash()
    ui.control_bar("daily_signal", "market_scan")
    ui.notice_card(stops_ui.breach_rows())
    names = ui.symbol_names()
    sig_dir = ui.OUTPUT / "signals"
    # is_day 不能省：手工放进来的备份（如 zzz-latest.csv）按名字排在真日期前面，会被当成最新的一份。
    files = sorted((p for p in sig_dir.glob("*.csv") if scan_meta.is_day(p)),
                   key=lambda p: p.stem, reverse=True) if sig_dir.is_dir() else []
    if not files:
        st.info(guide.EMPTY_STATES["signal"])
    else:
        _latest_signals(files, names)
    scorecard_ui.section()
    scan_section(names)


def _latest_signals(files: list, names: dict[str, str]) -> None:
    latest = files[0]
    st.html(theme.section(f"最新信号（{latest.stem}）", help=guide.TABLE_HINTS["signal"]))
    try:
        df = pd.read_csv(latest, dtype={"symbol": str})
    except (ValueError, OSError) as e:
        st.error(f"信号文件 {latest.name} 读取失败（{type(e).__name__}），"
                 f"多半是任务中途被打断；删掉该文件后重跑「信号跟踪」即可。")
        return
    ui.data_table(
        chart_link.table(fmt.for_display(
            fmt.with_names(journal_ui.record_table(_without_date(df)), names))),
        {**fmt.signal_column_config(),
         **_row_actions(df, names, record_key=journal_ui.SIGNAL_CLICK_KEY,
                        chart_key=chart_link.SIGNAL_CLICK_KEY)},
        "当日无新信号", color_columns=ui.SIGNAL_COLOR_COLUMNS)
    if len(files) == 1:
        return
    st.html(theme.section("历史信号"))
    frames = []
    for f in files[1:]:
        try:
            frames.append(pd.read_csv(f, dtype={"symbol": str}))
        except (ValueError, OSError) as e:
            st.warning(f"跳过 {f.name}（{type(e).__name__}），其余照常显示。")
    if not frames:
        st.write("无")
        return
    hist = pd.concat(frames, ignore_index=True)
    ui.data_table(
        chart_link.table(fmt.for_display(fmt.with_names(hist, names))),
        {**fmt.signal_column_config(),
         chart_link.COLUMN: chart_link.column(tuple(hist["symbol"]), chart_link.HISTORY_CLICK_KEY)},
        "无", color_columns=ui.SIGNAL_COLOR_COLUMNS)
