"""选定单市场研究范围，编辑策略参数，生成可复核的组合实验。"""
from __future__ import annotations

from dataclasses import asdict
from datetime import date

import pandas as pd
import streamlit as st

import theme
import ui
from quant.research.engine import Plan
from quant.research.markets import Asset, KINDS, MARKETS, MarketStore
from quant.research.notebook import Notebook
from quant.strategy import param_defaults, param_label, strategy_label

STRATEGIES = {"rotation": "动量轮动", **{k: strategy_label(k) for k in ("ma_cross", "tsmom", "donchian")}}
FREQUENCIES = {"monthly": "每月", "weekly": "每周", "daily": "每天"}
PARAMS = {"top_n": "入选数量"}
_RULES = {
    "rotation": "按回看期内的涨幅排序，等权买入排名靠前的标的。负收益也可能入选。",
    "ma_cross": "短均线高于长均线时持有，否则空仓。",
    "tsmom": "回看期内收益为正时持有，否则空仓。",
    "donchian": "收盘突破前期高点且成交额达到放量要求时入场，跌破前期低点时离场。",
}


def _seed(demo: bool) -> dict:
    """接住数据中心、因子研究和实验记录的选择。用户后续修改时不再覆盖输入。"""
    seed = {}
    if run := st.session_state.pop("research_copy", None):
        if run.demo == demo:
            seed = dict(asdict(run.plan), keys=list(run.digests), title=run.title, note=run.note)
    elif args := st.session_state.pop("research_rotation", None):
        seed = dict(args, strategy="rotation", params={"lookback": args["lookback"], "top_n": args["top_n"]})
    elif focus := st.session_state.pop("research_focus", None):
        seed = {"keys": [focus] if isinstance(focus, str) else focus}
    if seed:
        for key in list(st.session_state):
            if key.startswith("lab_"):
                del st.session_state[key]
        st.session_state[f"lab_seed_{demo}"] = seed
    return st.session_state.get(f"lab_seed_{demo}", {})


def _select(assets, seed, demo):
    keys = seed.get("keys", [])
    first = Asset.from_key(keys[0]) if keys else assets[0]
    markets = list(dict.fromkeys(a.market for a in assets))
    left, mid, right = st.columns([1, 1, 3])
    market = left.selectbox("市场", markets, format_func=MARKETS.get, key=f"lab_market_{demo}",
                            index=markets.index(first.market) if first.market in markets else 0)
    pool = [a for a in assets if a.market == market]
    kinds = list(dict.fromkeys(a.kind for a in pool))
    if len(kinds) > 1:
        kinds.append("all")
    preferred = "all" if len({Asset.from_key(k).kind for k in keys}) > 1 else first.kind
    kind = mid.selectbox("类型", kinds, format_func={**KINDS, "all": "全部"}.get,
                         key=f"lab_kind_{market}_{demo}", index=kinds.index(preferred) if preferred in kinds else 0)
    options = {a.key: a for a in pool if kind == "all" or a.kind == kind}
    default = [k for k in keys if k in options]
    if keys and not set(keys).issubset({a.key for a in assets}):
        st.warning("原组合中有标的已缺少行情，请确认选择后再运行。")
    pick = right.multiselect("组合标的", list(options), default=default or list(options)[:5],
                             format_func=lambda k: options[k].label, placeholder="搜索代码",
                             max_selections=50, key=f"lab_pool_{demo}_{market}_{kind}", wrap=False)
    return [options[k] for k in pick]


def _dates(bars, seed, demo):
    first = min(b.index[0] for b in bars.values()).date()
    last = max(b.index[-1] for b in bars.values()).date()
    if last < first:
        raise ValueError("所选标的没有可用日线")
    # 演示时默认留出最后一年作样本外演练，本地使用实际可用区间。
    begin = "2023-01-01" if demo else str(first)
    end = "2024-12-31" if demo else str(last)
    def bounded(key, fallback):
        return max(first, min(last, date.fromisoformat(seed.get(key, fallback))))
    c1, c2, detail = st.columns([1, 1, 2], vertical_alignment="bottom")
    key = f"{demo}_{first}_{last}"
    start = c1.date_input("开始日", bounded("start", begin), first, last,
                          key=f"lab_start_{key}", format="YYYY-MM-DD")
    stop = c2.date_input("截止日", bounded("end", end), first, last,
                         key=f"lab_end_{key}", format="YYYY-MM-DD")
    detail.caption(f"行情覆盖 {first} 至 {last}。开始日前的数据只用于指标预热，"
                   "截止日后的数据可留给模拟跟踪。")
    if not start or not stop:
        raise ValueError("请选择完整的开始日和截止日")
    if start > stop:
        raise ValueError("截止日应在开始日当天或之后")
    return start.isoformat(), stop.isoformat()


def _rules(seed, selected, demo):
    strategies = list(STRATEGIES)
    default = seed.get("strategy", "rotation" if len(selected) > 1 else "ma_cross")
    left, mid, right = st.columns([2, 1, 1])
    strategy = left.selectbox("策略", strategies, format_func=STRATEGIES.get, key=f"lab_strategy_{demo}",
                              index=strategies.index(default))
    freq = mid.selectbox("调仓频率", list(FREQUENCIES), format_func=FREQUENCIES.get,
                         index=list(FREQUENCIES).index(seed.get("rebalance", "monthly")),
                         key=f"lab_freq_{demo}")
    trend = right.number_input("趋势均线（日）", 0, 2000, value=seed.get("trend_n", 0),
                               help="设为 0 关闭。开启后只持有复权收盘价高于该均线的标的。",
                               key=f"lab_trend_{demo}")
    st.caption(_RULES[strategy] + "  入选标的等权分配，单只超出上限的部分留作现金。")
    defaults = ({"lookback": 60, "top_n": min(len(selected), 2)} if strategy == "rotation"
                else param_defaults(strategy))
    if strategy == seed.get("strategy"):
        defaults.update(seed["params"])
    params = {}
    for col, (name, value) in zip(st.columns(len(defaults)), defaults.items()):
        label = PARAMS.get(name, param_label(name))
        if isinstance(value, float):
            val = col.number_input(label, 0.01, 1000., value, step=.1, key=f"lab_{demo}_{strategy}_{name}")
        else:
            limit = len(selected) if name == "top_n" else 2000
            val = col.number_input(label, 1, limit, min(limit, value), key=f"lab_{demo}_{strategy}_{name}")
        params[name] = val
    return strategy, params, freq, trend


def render(store: MarketStore, demo: bool):
    assets = store.assets(demo)
    if not assets:
        st.info("请先添加日线，或切换至演示数据试跑一个组合。")
        st.page_link(ui.page_ref("data"), label="添加行情", icon=":material/database:")
        return
    seed = _seed(demo)
    st.html(theme.section("研究范围", note="同一市场 · 本币结算"))
    selected = _select(assets, seed, demo)
    if not selected:
        st.info("至少选择一只标的。")
        return
    bars = {a: store.load(a, demo) for a in selected}
    start, end = _dates(bars, seed, demo)
    st.html(theme.section("交易规则", note="收盘生成信号 · 调仓日开盘模拟成交"))
    strategy, params, freq, trend = _rules(seed, selected, demo)
    a, b, c, d = st.columns(4)
    capital = a.number_input(f"初始资金（{selected[0].currency}）", 1., 1e12, float(seed.get("capital", 100000)),
                             step=10000., key=f"lab_capital_{demo}")
    weight = b.number_input("单只上限（%）", 1., 100., 100. * seed.get("max_weight", 1.),
                            key=f"lab_weight_{demo}")
    fee = c.number_input("单边费率（基点）", 0., 1000., seed.get("fee_bps", 3.),
                         step=.5, key=f"lab_fee_{demo}")
    slip = d.number_input("单边滑点（基点）", 0., 1000., seed.get("slippage_bps", 5.),
                          step=.5, key=f"lab_slip_{demo}")
    st.caption("1 基点为 0.01%。按复权价和分数份额模拟，不含交易税、整手和涨跌停限制。"
               "沪深主板交易规则可在“A股工具”的回测报告中检验。")
    left, right = st.columns([1, 2])
    title = left.text_input("实验名称", value=seed.get("title", ""), max_chars=48,
                            placeholder=f"{MARKETS[selected[0].market]} · {STRATEGIES[strategy]}", key=f"lab_title_{demo}")
    note = right.text_input("研究假设（选填）", value=seed.get("note", ""), max_chars=2000,
                            placeholder="例如，月度轮动在扣除交易成本后能跑赢等权持有", key=f"lab_note_{demo}")
    with st.container(horizontal=True, horizontal_alignment="right"):
        start_run = st.button("运行回测并保存", key="lab_run", type="primary", icon=":material/play_arrow:")
    if start_run:
        plan = Plan(strategy, params, capital, fee, slip, freq, weight / 100, start, end, trend)
        sources = {a.key: store.source(a, demo) for a in selected}
        with st.spinner("正在模拟调仓并保存实验快照…"):
            run = Notebook(ui.ROOT).save(plan, bars, demo=demo, sources=sources, note=note,
                                         title=title.strip() or f"{MARKETS[selected[0].market]} · {STRATEGIES[strategy]}")
        st.session_state["research_selected"] = run.id
        st.session_state.pop(f"lab_seed_{demo}", None)
        st.switch_page(ui.page_ref("experiments"))
