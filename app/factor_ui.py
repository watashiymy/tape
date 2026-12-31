"""同一市场、同一研究日，比较因子排序与之后的价格变化。"""
from __future__ import annotations

from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import theme
import ui
from quant.report import charts, fmt
from quant.research import factors
from quant.research.markets import KINDS, MARKETS, Asset, MarketStore

_NAMES = {"momentum": "动量", "reversal": "反转", "volatility": "波动率"}
_NOTES = {"momentum": "过去 {n} 日的涨幅越大，动量得分越高。",
          "reversal": "取过去 {n} 日涨幅的相反数，跌得越多，反转得分越高。",
          "volatility": "过去 {n} 个日收益率的样本标准差，数值越大，波动越大。"}
_IC_HELP = ("每天对能配对的标的分别按因子和未来收益排名，计算两列名次的相关系数。"
            "并列取平均名次，少于 3 对或任一列全相同时跳过。"
            "越接近 1，高分标的后续表现越好。越接近 −1，低分标的后续表现越好。")
_GROUP_HELP = ("每天按因子值从低到高分组，同分不拆开。组内等权，各日再等权。"
               "有空组、或有得分的标的缺少未来收益时，当天全部组都跳过。")


def _selection(assets: list[Asset], demo: bool) -> tuple[list[Asset], int]:
    market_col, kind_col, pool_col, count_col = st.columns([1, 1, 2.6, 0.9])
    markets = list(dict.fromkeys(a.market for a in assets))
    first = next((m for m in markets if sum(a.market == m for a in assets) >= 3), markets[0])
    market = market_col.selectbox("市场", markets, index=markets.index(first),
                                  format_func=MARKETS.get, key=f"factor_market_{demo}")
    pool = [a for a in assets if a.market == market]
    kinds = list(dict.fromkeys(a.kind for a in pool))
    if len(kinds) > 1:
        kinds.append("all")
    first = next((k for k in kinds if sum(a.kind == k for a in pool) >= 3), kinds[-1])
    kind = kind_col.selectbox("类型", kinds, index=kinds.index(first),
                              format_func={**KINDS, "all": "全部"}.get,
                              key=f"factor_kind_{demo}_{market}")
    options = {a.key: a for a in pool if kind == "all" or a.kind == kind}
    key = f"factor_keys_{demo}_{market}_{kind}"
    previous = st.session_state.get(key, [])
    if set(previous) - options.keys():
        st.session_state[key] = [k for k in previous if k in options]
    # 真实库按主动添加、旧缓存的次序返回。旧缓存可能有几千只，避免进页就读完所有文件。
    picked = pool_col.multiselect(
        "研究标的", list(options), default=list(options)[:8], key=key,
        format_func=lambda k: options[k].label, wrap=False, select_all=50, max_selections=50,
        placeholder="至少选择 3 个标的")
    groups = count_col.selectbox("分组数", range(2, min(5, max(3, len(picked))) + 1),
                                 index=1, key="factor_groups")
    return [options[k] for k in picked], groups


def render(store: MarketStore, demo: bool) -> None:
    assets = store.assets(demo)
    if not assets:
        st.info("请先添加同一市场至少 3 个标的的日线，或切换到演示数据。")
        return
    with st.container(border=True):
        selected, groups = _selection(assets, demo)
        if len(selected) < 3:
            st.info("比较同一天的排名至少需要 3 个标的。可以调整市场和类型，或补充日线。")
            return
        try:
            bars = {a: store.load(a, demo) for a in selected}
        except (ValueError, OSError, RuntimeError) as e:
            st.error(str(e))
            return
        first = min(df.index[0].date() for df in bars.values())
        last = max(df.index[-1].date() for df in bars.values())
        name, past, future, period = st.columns([1, 1, 1, 2.3])
        factor = name.selectbox("因子", list(_NAMES), format_func=_NAMES.get, key="factor_name")
        lookback = past.number_input("回看期（日）", 2 if factor == "volatility" else 1, 2000,
                                     value=60 if factor == "momentum" else 20, key=f"factor_lookback_{factor}")
        horizon = future.number_input("前瞻期（日）", 1, 252, value=5, key="factor_horizon")
        # 与组合回测使用同一个演示区间，保留最后一年行情供后续跟踪。
        default = (date(2023, 1, 1), date(2024, 12, 31)) if demo else (first, last)
        span = period.date_input("样本区间", default, min_value=first, max_value=last,
                                 format="YYYY-MM-DD", key=f"factor_span_{demo}_{first}_{last}",
                                 help="开始前的行情可用于回看，结束后的行情不参与未来收益计算。")
        if not span or len(span) != 2:
            st.info("请选择样本区间的起止日期。")
            return
        st.caption(_NOTES[factor].format(n=lookback) +
                   f"以复权收盘价计算当日至 {horizon} 日后的涨跌幅，未来收益仅供事后检验，不可用于交易。")

    try:
        study = factors.analyze(bars, factor=factor, lookback=lookback, horizon=horizon,
                                groups=groups, start=span[0], end=span[1])
    except ValueError as e:
        st.warning(str(e))
        return
    if study.values.empty:
        st.info("所选区间没有交易日，请扩大日期范围。")
        return
    _summary(study)
    _charts(study, horizon)
    latest, grouped, daily = st.tabs(["最新排名", "分组统计", "每日明细"])
    with latest:
        _ranking(study, selected, factor, lookback, groups, span)
    with grouped:
        _group_table(study)
    with daily:
        _daily_table(study)


def _summary(study: factors.Study) -> None:
    rows = study.values
    ic = study.rank_ic.dropna()
    count = int(rows.count().sum())
    pairs = int(study.pairs.sum())
    spread = study.spread
    st.html(theme.section("截面检验", note=f"{len(rows):,} 日 · {len(rows.columns)} 个标的"))
    a, b, c, d = st.columns(4)
    a.html(theme.metric("平均 Rank IC", f"{ic.mean():+.3f}" if len(ic) else fmt.MISSING,
                        subs=(f"有效 {len(ic):,} 日",), help=_IC_HELP))
    b.html(theme.metric("高分组减低分组", fmt.fmt_pct(spread.mean()), fmt.signed_color(spread.mean()),
                        subs=(f"可比 {spread.count():,} 日",), help=_GROUP_HELP))
    c.html(theme.metric("因子覆盖率", f"{count / rows.size:.1%}",
                        subs=(f"缺失 {rows.size - count:,} 个",),
                        help="分母为交易日数乘以所选标的数。回看期不足或缺少行情均计入缺失。", help_align="end"))
    d.html(theme.metric("配对样本数", f"{pairs:,}", subs=(f"缺未来收益 {count - pairs:,} 个",),
                        help="每个有因子值且能观察到未来收益的标的日算一对。区间末尾的前瞻期尚未走完，无法配对。",
                        help_align="end"))
    if ic.empty:
        st.info("尚无有效的 Rank IC。每天至少需要 3 对样本，且因子和收益都要有差异。"
                "可以扩大样本区间、缩短回看期或前瞻期。")


def _plot(fig: go.Figure) -> None:
    fig.update_layout(height=278, margin=dict(l=62, r=18, t=14, b=36),
                      hovermode="x unified", showlegend=False)
    fig.update_yaxes(automargin=True)
    st.plotly_chart(charts._apply_dark(fig), theme=None, width="stretch",
                    config={"displayModeBar": False, "scrollZoom": False})


def _charts(study: factors.Study, horizon: int) -> None:
    if not study.rank_ic.notna().any() and not study.spread.notna().any():
        return
    left, right = st.columns([3, 2])
    with left:
        st.html(theme.subhead("每日 Rank IC 与 20 日均值", help=_IC_HELP))
        ic = study.rank_ic
        if ic.notna().any():
            fig = go.Figure()
            fig.add_bar(x=ic.index, y=ic, name="Rank IC", marker_color=theme.MUTED,
                        opacity=0.55, hovertemplate="%{y:.3f}")
            mean = ic.rolling(20).mean()
            fig.add_scatter(x=ic.index, y=mean, mode="lines", name="20 日均值",
                            line=dict(color=theme.PRIMARY, width=2), hovertemplate="%{y:.3f}")
            fig.update_yaxes(range=[-1.05, 1.05], dtick=0.5)
            fig.update_xaxes(nticks=5, tickformat="%Y-%m", automargin=True, hoverformat="%Y-%m-%d")
            _plot(fig)
    with right:
        st.html(theme.subhead(f"分组平均未来收益 · {horizon} 日"))
        means = study.group_returns.mean()
        if means.isna().all():
            st.caption("尚无各组均有完整收益的日期。请减少分组或增加样本。")
        else:
            fig = go.Figure()
            fig.add_bar(x=_labels(study), y=means,
                        marker_color=[fmt.direction_color(x) for x in means],
                        text=[fmt.fmt_pct(x) for x in means], textposition="outside",
                        cliponaxis=False, hovertemplate="%{y:+.3%}<extra></extra>")
            lo, hi = min(0, means.min()), max(0, means.max())
            pad = (hi - lo) * .16 or .001
            fig.update_yaxes(tickformat=".2%", nticks=5, range=[lo - pad, hi + pad])
            fig.update_xaxes(showgrid=False)
            _plot(fig)
    st.caption("按所选标的的交易日并集计日，缺价不补。高低组之差未扣交易成本，"
               "多日前瞻期会重叠，不能把各日收益直接累加。")


def _labels(study: factors.Study) -> list[str]:
    labels = [f"第 {n} 组" for n in study.group_returns]
    labels[0], labels[-1] = "低分组", "高分组"
    return labels


def _ranking(study: factors.Study, assets: list[Asset], factor: str, lookback: int,
             groups: int, span: tuple[date, date]) -> None:
    values = study.values
    latest = values.iloc[-1]
    st.caption(f"{latest.name:%Y-%m-%d} 收盘 · {latest.count()} 个标的有因子值，按因子从高到低排列。"
               "缺失的标的保留空位。")
    name = _NAMES[factor]
    frame = pd.DataFrame({
        "名次": latest.rank(ascending=False, method="min").astype("Int64"),
        "标的": {a.key: a.label for a in assets}, name: latest * 100,
        "有效因子日": values.count(), "缺失日": values.isna().sum(),
        "配对样本数": (values.notna() & study.forward.notna()).sum(),
    }).sort_values(["名次", "标的"])
    ui.data_table(frame, {name: st.column_config.NumberColumn(format="%.3f%%")}, "")
    if factor == "momentum":
        # 无缺失、无并列时与最高分组的标的数相同，半个名额归入高分组。
        top_n = int(len(assets) / groups + 0.5)
        with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
            st.container().caption(f"带入所选标的、区间与 {lookback} 日动量参数，默认持有前 {top_n} 名。"
                                   "可在回测页调整持仓数量、区间与交易成本。")
            if st.button("回测动量轮动", icon=":material/arrow_forward:", key="factor_rotation",
                         type="primary", disabled=not values.notna().any().any()):
                st.session_state["research_rotation"] = {
                    "keys": [a.key for a in assets], "lookback": lookback, "top_n": top_n,
                    "start": span[0].isoformat(), "end": span[1].isoformat()}
                st.switch_page(ui.page_ref("lab"))


def _group_table(study: factors.Study) -> None:
    st.caption(_GROUP_HELP)
    data = study.group_returns.dropna()
    frame = pd.DataFrame({"分组": _labels(study), "平均收益": data.mean() * 100,
                          "收益中位数": data.median() * 100, "正收益占比": data.gt(0).mean() * 100,
                          "有效日数": data.count(), "标的日数": study.group_sizes.sum()})
    ui.data_table(frame, {c: st.column_config.NumberColumn(format="%.2f%%")
                          for c in ("平均收益", "收益中位数", "正收益占比")}, "")


def _daily_table(study: factors.Study) -> None:
    groups = study.group_returns * 100
    groups.columns = _labels(study)
    frame = pd.DataFrame({"研究日": study.values.index.date, "有得分": study.values.count(axis=1),
                          "配对数": study.pairs, "Rank IC": study.rank_ic})
    columns = {c: st.column_config.NumberColumn(format="%.2f%%") for c in groups}
    columns["Rank IC"] = st.column_config.NumberColumn(format="%.3f")
    ui.data_table(frame.join(groups).iloc[::-1], columns, "", height=350)
