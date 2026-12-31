"""查看实验快照、比较结果和跟踪回测区间后的独立模拟资金。"""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
import io
import json
import zipfile

import pandas as pd
import streamlit as st

import lab_ui
import theme
import ui
from quant.report import charts, fmt
from quant.research.daily import run_daily
from quant.research.engine import Result, contributions, simulate
from quant.research.markets import MarketStore
from quant.research.notebook import DATA_ERRORS, Experiment, Notebook
from quant.strategy import param_label


def _label(run: Experiment) -> str:
    return f"#{run.id}　{run.title}　·　{run.plan.start} 至 {run.plan.end}"


def _select(runs, key):
    options = {r.id: r for r in runs}
    picked = st.session_state.pop("research_selected", None)
    if picked in options:
        st.session_state[key] = picked
    elif st.session_state.get(key) not in options:
        st.session_state.pop(key, None)
    return options[st.selectbox("选择实验", list(options), key=key, format_func=lambda n: _label(options[n]))]


def _spec(run):
    p = run.plan
    params = "　".join(f"{lab_ui.PARAMS.get(k, param_label(k))} {v}" for k, v in p.params.items())
    st.caption(f"{lab_ui.STRATEGIES.get(p.strategy, p.strategy)}　·　{params}　·　"
               f"{lab_ui.FREQUENCIES[p.rebalance]}调仓　·　单只上限 {p.max_weight:.0%}"
               + (f"　·　{p.trend_n} 日趋势过滤" if p.trend_n else ""))
    st.caption(f"初始资金 {p.capital:,.2f} {run.assets[0].currency}　·　费率 {p.fee_bps:g} 基点"
               f"　·　滑点 {p.slippage_bps:g} 基点　·　" + "、".join(a.symbol for a in run.assets))


def _summary(metrics: dict, unit: str):
    stats = [
        ("累计收益", metrics["total_return"], f"等权持有 {metrics['benchmark_return']:+.2%}"),
        ("超额收益", metrics["excess_return"], "收益率之差"),
        ("最大回撤", metrics["max_drawdown"], f"年化波动 {metrics['volatility']:.2%}"),
        ("夏普比率", metrics["sharpe"], "无风险利率按 0 计"),
    ]
    for col, (label, value, sub) in zip(st.columns(4), stats):
        ratio = label == "夏普比率"
        col.html(theme.metric(label, f"{value:.2f}" if ratio else f"{value:.2%}",
                              None if ratio else fmt.signed_color(value), subs=(sub,)))
    annual = "区间不足 350 天" if metrics["cagr"] is None else f"{metrics['cagr']:+.2%}"
    st.caption(f"年化收益 {annual}　·　成交 {metrics['n_trades']:,} 笔　·　费用 {metrics['fees']:,.2f}"
               f"　·　滑点成本 {metrics['slippage']:,.2f}　·　期末现金 {metrics['cash']:,.2f} {unit}")


def _table(data, labels, percentages, numbers, colors=()):
    config = {k: st.column_config.NumberColumn(label=labels[k], format="percent") for k in percentages}
    config.update({k: st.column_config.NumberColumn(label=labels[k], format="%.4f") for k in numbers})
    for key in ("as_of", "date", "signal_date"):
        if key in data:
            config[key] = st.column_config.DateColumn(labels[key], format="YYYY-MM-DD")
    ui.data_table(data, {**labels, **config}, "本期没有成交。", color_columns=colors)


def _details(out: Result, unit: str):
    _summary(out.metrics, unit)
    for warning in out.warnings:
        st.warning(warning)
    equity, allocations, attribution, trades, monthly = st.tabs(
        ["净值与回撤", "持仓与调仓", "盈亏贡献", "成交记录", "月度收益"])
    with equity:
        fig = charts.compare_chart([("策略", out.equity), ("等权持有", out.benchmark)])
        fig.update_layout(height=435)
        st.plotly_chart(fig, width="stretch", theme=None, config={"displayModeBar": False})
        st.caption("基准以等额本金在各标的首个可用开盘价买入并持有，不计交易费用。起始点表示本金。")
    with allocations:
        st.caption(f"按最近收盘信号估算，差额以 {unit} 计。正数表示加仓，负数表示减仓。"
                   "实际模拟成交使用调仓日前一个交易日的收盘信号。")
        _table(out.holdings, {"symbol": "代码", "as_of": "报价日期", "shares": "份额", "close": "复权收盘",
                             "value": "市值", "weight": "当前占比", "target_weight": "目标占比",
                             "delta_value": "估算差额"}, ["weight", "target_weight"],
               ["shares", "close", "value", "delta_value"])
    with attribution:
        st.caption(f"累计净盈亏以 {unit} 计，等于期末市值加卖出金额，减去买入金额和费用。"
                   "滑点已计入成交价。各标的净盈亏除以期初资金，合计为组合累计收益率。")
        _table(contributions(out), {"symbol": "代码", "buy": "买入金额", "sell": "卖出金额",
                                     "fee": "费用", "slippage": "滑点成本", "value": "期末市值",
                                     "pnl": "累计净盈亏", "contribution": "收益贡献"}, ["contribution"],
               ["buy", "sell", "fee", "slippage", "value", "pnl"], ["pnl", "contribution"])
    with trades:
        rows = out.trades.iloc[::-1].copy()
        rows["action"] = rows.action.map({"buy": "买入", "sell": "卖出"})
        _table(rows, {"symbol": "代码", "date": "成交日", "signal_date": "信号日", "shares": "份额",
                      "action": "方向", "price": "复权成交价", "amount": "成交额", "fee": "费用",
                      "slippage": "滑点成本"}, [], ["shares", "price", "amount", "fee", "slippage"], ["action"])
    with monthly:
        daily = out.equity.pct_change().dropna()
        returns = (1 + daily).groupby([daily.index.year, daily.index.month]).prod() - 1
        table = returns.unstack().reindex(columns=range(1, 13))
        table.columns = [f"{m} 月" for m in table]
        table.insert(0, "年份", table.index.astype(str))
        ui.data_table(table, {c: st.column_config.NumberColumn(format="percent") for c in table.columns[1:]},
                      "没有月度数据", color_columns=tuple(table.columns[1:]))
        st.caption("首尾月份按实际覆盖区间计算。")


def _export(run: Experiment, result: Result, tracking=False) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        meta = {"experiment": asdict(run), "type": "tracking" if tracking else "backtest",
                "first_day": str(result.equity.index[1].date()), "through": str(result.equity.index[-1].date()),
                "metrics": result.metrics, "warnings": result.warnings}
        archive.writestr("experiment.json", json.dumps(meta, indent=2, ensure_ascii=False))
        curves = pd.DataFrame({"strategy": result.equity, "benchmark": result.benchmark})
        archive.writestr("equity.csv", curves.to_csv(index_label="date"))
        archive.writestr("contributions.csv", contributions(result).to_csv(index=False))
        for name in ("trades", "holdings"):
            archive.writestr(name + ".csv", getattr(result, name).to_csv(index=False))
    return buffer.getvalue()


def _download(run, result, tracking=False):
    data = _export(run, result, tracking)
    kind = "tracking" if tracking else "experiment"
    st.download_button("导出报告", data, f"tape_{kind}_{run.id}.zip", "application/zip",
                       icon=":material/download:", key=f"export_{kind}_{run.id}", on_click="ignore")


def _compare(book, run, runs, out):
    options = {r.id: r for r in runs if r.id != run.id}
    if not options:
        st.info("保存第二次实验后，可在这里查看两次回测的净值和指标。")
        return
    other = options[st.selectbox("对照实验", list(options), key=f"compare_{run.id}",
                                 format_func=lambda i: _label(options[i]))]
    _spec(other)
    comp = book.result(other.id)
    if run.assets[0].currency != other.assets[0].currency:
        st.caption("两次实验的计价币种不同。收益率按各自本币计算，不含汇率变化。")
    if not comp.equity.index.equals(out.equity.index):
        st.warning("两次实验的交易日不同。以下指标和曲线分别按各自完整区间计算。")
    columns = {"total_return": "累计收益", "excess_return": "超额收益", "max_drawdown": "最大回撤",
               "volatility": "年化波动", "sharpe": "夏普比率", "n_trades": "成交笔数"}
    rows = [{"实验": f"#{r.id}", **{k: r.metrics[k] for k in columns}} for r in (run, other)]
    _table(pd.DataFrame(rows), columns, list(columns)[:4], [], ["total_return", "excess_return"])
    fig = charts.compare_chart([(f"#{r.id}", o.equity) for r, o in ((run, out), (other, comp))])
    st.plotly_chart(fig, width="stretch", theme=None, config={"displayModeBar": False})


def _reproduce(book, run, out):
    with st.expander("研究笔记与数据快照"):
        note = st.text_area("研究假设与结论", value=run.note, key=f"note_{run.id}", max_chars=2000)
        st.caption(f"记录于 {run.created[:16].replace('T', ' ')} UTC · 引擎 {run.version} · "
                   "快照包含预热行情，止于本次回测截止日。")
        ui.data_table(pd.DataFrame([{"标的": a.label, "来源": run.sources[a.key],
                                     "数据指纹（SHA-256）": run.digests[a.key]} for a in run.assets]), {}, "")
        with st.container(horizontal=True, horizontal_alignment="right"):
            if st.button("核对快照", key="lab_replay", icon=":material/replay:"):
                replay = simulate(run.plan, book.snapshot(run))
                try:
                    pd.testing.assert_series_equal(out.equity, replay.equity, check_names=False, check_freq=False)
                    pd.testing.assert_series_equal(out.benchmark, replay.benchmark, check_names=False, check_freq=False)
                    pd.testing.assert_frame_equal(out.trades, replay.trades)
                    pd.testing.assert_frame_equal(out.holdings, replay.holdings)
                except AssertionError:
                    st.warning("使用当前引擎重跑后结果有差异，原记录已保留。请核对引擎版本。")
                else:
                    st.toast("快照重跑与原净值、基准、持仓和成交记录一致。")
            if st.button("保存笔记", key="experiment_note", icon=":material/save:"):
                book.annotate(run.id, note)
                st.toast("研究笔记已保存。")
                st.rerun()


def render(store: MarketStore, demo: bool):
    book = Notebook(ui.ROOT)
    runs = book.runs(demo)
    if not runs:
        st.info("当前行情库还没有实验。回测完成后会自动保存结果、参数和日线快照。")
        st.page_link(ui.page_ref("lab"), label="创建组合回测", icon=":material/add:")
        return
    run = _select(runs, f"experiment_{demo}")
    out = book.result(run.id)
    _spec(run)
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        _download(run, out)
        if st.button("复制参数", icon=":material/content_copy:", key="lab_copy", help="使用当前库里的最新日线"):
            st.session_state["research_copy"] = run
            st.switch_page(ui.page_ref("lab"))
        track = book.monitors(demo).get(run.id)
        if st.button("查看模拟" if track else "加入模拟跟踪", key="watch", type="primary", icon=":material/radar:"):
            if not track:
                book.watch(run, .15)
                try:
                    book.advance(run, store)
                except DATA_ERRORS:
                    # 跟踪页会展示失败原因与重试入口。
                    pass
            st.session_state["research_selected"] = run.id
            st.switch_page(ui.page_ref("tracking"))
    _reproduce(book, run, out)
    show = st.segmented_control("报告", ["本次结果", "实验对比"], default="本次结果", required=True,
                                key=f"report_{run.id}", label_visibility="collapsed")
    if show == "实验对比":
        _compare(book, run, runs, out)
    else:
        _details(out, run.assets[0].currency)


def _report():
    with st.expander("盘后更新与简报"):
        st.caption("按本地日线重算全部启用的模拟组合。勾选在线更新时，先拉取研究库中来自 Yahoo Finance 的标的。")
        with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
            online = st.checkbox("同时更新在线行情", key="daily_online")
            if st.button("生成盘后简报", icon=":material/summarize:", key="daily_run"):
                with st.spinner("正在生成简报…"):
                    report = run_daily(ui.ROOT, offline=not online)
                if report.errors:
                    st.warning("部分更新未完成，请查阅下方简报。")
        latest = ui.OUTPUT / "research" / "latest.md"
        if latest.exists():
            body = latest.read_text(encoding="utf-8")
            st.download_button("下载最新简报", body, "tape_daily.md", icon=":material/download:", on_click="ignore")
            st.markdown(body)


def tracking(store: MarketStore, demo: bool):
    book = Notebook(ui.ROOT)
    if not demo:
        _report()
    monitors = book.monitors(demo)
    runs = [r for r in book.runs(demo) if r.id in monitors]
    if not runs:
        st.info("打开一份实验报告，选择“加入模拟跟踪”。可提前结束回测，预留一段日线检验后续表现。")
        st.page_link(ui.page_ref("experiments"), label="选择实验", icon=":material/history:")
        return
    run = _select(runs, f"tracking_{demo}")
    t = monitors[run.id]
    start = date.fromisoformat(run.plan.end) + timedelta(days=1)
    st.caption(f"从 {start} 起另用初始本金，在已有日线上重放，不继承回测持仓。"
               "仅使用本地已收盘数据，不会向券商下单。暂停期间停止重算，恢复并更新时会补齐整个区间。")
    _spec(run)
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        limit = st.number_input("最大回撤提醒（%）", 1., 100., t.limit_dd * 100, key=f"drawdown_{run.id}", width=180)
        if st.button("保存阈值", key="track_limit", icon=":material/save:"):
            book.watch(run, limit / 100, t.active)
            st.rerun()
        if st.button("暂停跟踪" if t.active else "恢复跟踪", key="track_toggle",
                     icon=":material/pause:" if t.active else ":material/play_arrow:"):
            book.watch(run, t.limit_dd, not t.active)
            st.rerun()
        if st.button("按本地行情更新", icon=":material/sync:", type="primary", disabled=not t.active, key="track_update"):
            try:
                book.advance(run, store)
            except DATA_ERRORS:
                pass
            st.rerun()
    if t.error:
        st.error(f"更新失败，保留上次结果。{t.error}")
    if t.breached:
        st.warning(f"跟踪期最大回撤 {t.metrics['max_drawdown']:.2%} 已触及 −{t.limit_dd:.1%} 提醒线。")
    if not t.metrics:
        for warning in t.warnings:
            st.warning(warning)
        st.info(f"等待所有标的补齐 {run.plan.end} 之后的日线，再按本地行情更新。")
        return
    out = book.result(run.id, tracking=True)
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        st.html(theme.section("模拟表现", note=f"{'跟踪中' if t.active else '已暂停'} · 行情至 {t.through}"))
        _download(run, out, True)
    _details(out, run.assets[0].currency)
