"""日频截面研究。未来收益仅供事后检验，因子和分组只读当时已知的价格。"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant.research.markets import Asset


@dataclass(frozen=True)
class Study:
    values: pd.DataFrame         # 日期 × 标的，包含尚无未来收益的最新截面
    forward: pd.DataFrame
    pairs: pd.Series             # 当日因子和未来收益都已知的标的数
    rank_ic: pd.Series
    group_returns: pd.DataFrame  # 日期 × 分组，列号从低到高
    group_sizes: pd.DataFrame

    @property
    def spread(self) -> pd.Series:
        return self.group_returns.iloc[:, -1] - self.group_returns.iloc[:, 0]


def _scores(prices: pd.DataFrame, factor: str, lookback: int) -> pd.DataFrame:
    if factor == "volatility":
        if lookback < 2:
            raise ValueError("计算波动率至少需要两个日收益率。")
        return prices.pct_change(fill_method=None).rolling(lookback).std(ddof=1)
    if factor not in ("momentum", "reversal"):
        raise ValueError("请选择动量、反转或波动率。")
    change = prices.pct_change(lookback, fill_method=None)
    return change if factor == "momentum" else -change


def _groups(values: pd.DataFrame, forward: pd.DataFrame, groups: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    # 用名次在截面上的中点分组。同值取平均名次，避免按列顺序强行拆开并列标的。
    rank = values.rank(axis=1, method="average")
    bucket = ((rank - 0.5) * groups).div(values.count(axis=1), axis=0) // 1 + 1
    returns, counts = {}, {}
    for i in range(1, groups + 1):
        members = bucket == i
        counts[i] = members.sum(axis=1)
        returns[i] = forward.where(members).mean(axis=1)
    sizes = pd.DataFrame(counts)
    # 某组成分没有未来价格时剔除整个截面，防止只统计组内有报价的幸存者。
    complete = sizes.gt(0).all(axis=1) & ~(values.notna() & forward.isna()).any(axis=1)
    return pd.DataFrame(returns).where(complete, axis=0), sizes.where(complete, 0, axis=0)


def analyze(bars: Mapping[Asset, pd.DataFrame], *, factor: str = "momentum",
            lookback: int = 60, horizon: int = 5, groups: int = 3,
            start: date | None = None, end: date | None = None) -> Study:
    """统一以所选标的的交易日并集计日。起点前可预热，终点后数据不能作为标签。"""
    if len({asset.market for asset in bars}) > 1:
        raise ValueError("截面研究只能选择同一市场的标的。")
    if len({asset.symbol for asset in bars}) != len(bars):
        raise ValueError("同一代码只能选一次，请检查标的类型。")
    if any(type(n) is not int or n < 1 for n in (groups, lookback, horizon)):
        raise ValueError("分组数、回看期和前瞻期均应为正整数。")
    if len(bars) < 3 or not 2 <= groups <= len(bars):
        raise ValueError("至少选择三个标的，分组数应在两组和标的总数之间。")
    if start and end and start > end:
        raise ValueError("起始日期不能晚于结束日期。")

    lower = pd.Timestamp(start) if start else None
    upper = pd.Timestamp(end) if end else None
    prices = pd.DataFrame({a.key: df["adj_close"] for a, df in bars.items()}).sort_index()
    prices = prices.loc[:upper].astype(float)
    prices = prices.where((prices > 0) & (prices < float("inf")))
    values = _scores(prices, factor, lookback).loc[lower:]
    forward = (prices.shift(-horizon) / prices - 1).loc[lower:]

    # 配对之后才排名。提前排名再剔除缺失值会留下名次空洞，改变 Spearman 相关。
    paired = values.notna() & forward.notna()
    pairs = paired.sum(axis=1)
    scores = values.where(paired).rank(axis=1)
    outcomes = forward.where(paired).rank(axis=1)
    rank_ic = scores.corrwith(outcomes, axis=1).where(pairs >= 3)
    group_returns, group_sizes = _groups(values, forward, groups)
    return Study(values, forward, pairs, rank_ic, group_returns, group_sizes)
