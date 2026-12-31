"""同一市场内的日线组合研究。按复权价和分数份额记账，不接入真实委托。"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant.config import OverlaysCfg, TrendFilterCfg
from quant.report.metrics import TRADING_DAYS, compute_metrics
from quant.research.markets import Asset
from quant.strategy import build_strategies
from quant.strategy.pipeline import target_positions, trend_gate


@dataclass(frozen=True)
class Plan:
    strategy: str
    params: dict
    capital: float
    fee_bps: float
    slippage_bps: float
    rebalance: str
    max_weight: float
    start: str
    end: str
    trend_n: int = 0


@dataclass
class Result:
    equity: pd.Series
    benchmark: pd.Series
    trades: pd.DataFrame
    holdings: pd.DataFrame
    metrics: dict
    warnings: list[str]


_TRADE_COLUMNS = ("date", "signal_date", "symbol", "action", "shares",
                  "price", "amount", "fee", "slippage")


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _prepare(plan: Plan, bars: dict[Asset, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    if not bars or len({(a.market, a.currency) for a in bars}) != 1:
        raise ValueError("请选择同一市场、同一币种的标的")
    if len({a.symbol for a in bars}) != len(bars):
        raise ValueError("同一代码不可重复计入组合")
    if not _number(plan.capital) or plan.capital <= 0:
        raise ValueError("本金必须大于 0")
    if not _number(plan.max_weight) or not 0 < plan.max_weight <= 1:
        raise ValueError("单标的仓位上限应大于 0 且不超过 100%")
    if not all(_number(v) and 0 <= v < 10_000 for v in (plan.fee_bps, plan.slippage_bps)):
        raise ValueError("费率和滑点应在 0 到 10000 个基点之间，不含上限")
    if plan.rebalance not in ("daily", "weekly", "monthly"):
        raise ValueError("调仓频率只能是每日、每周或每月")
    if type(plan.trend_n) is not int or plan.trend_n < 0:
        raise ValueError("趋势过滤天数应为非负整数")
    if not isinstance(plan.params, dict) or not all(_number(v) for v in plan.params.values()):
        raise ValueError("策略参数必须是有限数值")
    start, end = (pd.Timestamp(date.fromisoformat(t)) for t in (plan.start, plan.end))
    if end < start:
        raise ValueError("结束日不能早于开始日")

    history = {}
    for asset in sorted(bars, key=lambda a: a.symbol):
        df = bars[asset]
        idx = df.index
        if (not isinstance(idx, pd.DatetimeIndex) or idx.tz is not None or idx.hasnans
                or not idx.is_unique or not idx.equals(idx.normalize())):
            raise ValueError(f"{asset.symbol} 的交易日无效或重复")
        prices = df.sort_index().loc[:end]
        if prices.empty or prices.index[-1] < start:
            raise ValueError(f"{asset.symbol} 在所选区间没有行情")
        for col in ("adj_open", "adj_close"):
            if col not in prices or not all(_number(v) and v > 0 for v in prices[col]):
                raise ValueError(f"{asset.symbol} 的复权开盘价或收盘价无效")
        if plan.strategy == "donchian" and "amount" not in prices:
            raise ValueError(f"{asset.symbol} 缺少唐奇安通道需要的成交额")
        history[asset.symbol] = prices
    return history


def _weights(plan: Plan, history: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """只用截至各日收盘时可见的数据，等权分配，触及上限后其余留作现金。"""
    if plan.strategy == "rotation":
        p = plan.params
        if (set(p) != {"lookback", "top_n"}
                or any(type(v) is not int or v < 1 for v in p.values())
                or p["top_n"] > len(history)):
            raise ValueError("轮动的回看天数和入选数量都应为正整数，入选数量不能超过标的数")
        # 横截面动量和因子检验共用日历。个别标的停牌时，回看窗口仍起于同一日。
        closes = pd.DataFrame({s: df["adj_close"] for s, df in history.items()}).sort_index()
        scores = closes.pct_change(p["lookback"], fill_method=None)
        if plan.trend_n:
            scores = scores.where(pd.DataFrame({s: trend_gate(df, plan.trend_n)
                                                for s, df in history.items()}))
        # 同分时按代码升序决定入选顺序，避免传入顺序影响结果。
        active = scores.rank(axis=1, ascending=False, method="first") <= p["top_n"]
    else:
        try:
            strategy, = build_strategies({plan.strategy: plan.params})
        except TypeError as exc:
            raise ValueError(f"策略参数不匹配，{exc}") from exc
        overlays = OverlaysCfg(trend_filter=TrendFilterCfg(bool(plan.trend_n), plan.trend_n or 200))
        active = pd.DataFrame({s: target_positions(df, strategy, overlays)
                               for s, df in history.items()}).eq(1)
    return active.div(active.sum(axis=1).clip(lower=1), axis=0).clip(upper=plan.max_weight)


def _due(frequency: str, previous: pd.Timestamp, day: pd.Timestamp) -> bool:
    if frequency == "daily":
        return True
    period = "W" if frequency == "weekly" else "M"
    return previous.to_period(period) != day.to_period(period)


def _targets(weights: list[float], values: list[float], frozen: list[bool],
             equity: float) -> list[float]:
    """停牌或缺少信号日的标的冻结持仓，其他标的按可用资金同比缩减。"""
    locked = sum(v for v, f in zip(values, frozen) if f)
    desired = sum(w for w, f in zip(weights, frozen) if not f)
    scale = min(1., max(0., 1 - locked / equity) / desired) if desired else 0.
    return [v if f else w * equity * scale for w, v, f in zip(weights, values, frozen)]


def _rebalance(plan: Plan, day: pd.Timestamp, previous: pd.Timestamp, symbols: list[str],
               opens: list[float], last: list[float], frozen: list[bool], weights: list[float],
               cash: float, shares: list[float], trades: list[tuple]) -> float:
    values = [q * (c if math.isnan(o) else o) if q else 0.
              for q, o, c in zip(shares, opens, last)]
    equity = cash + sum(values)
    targets = _targets(weights, values, frozen, equity)
    fee, slip = plan.fee_bps / 10_000, plan.slippage_bps / 10_000
    deltas = [t - v if abs(t - v) > equity * 1e-12 else 0. for t, v in zip(targets, values)]
    # 卖出后再按比例分配剩余购买力，避免字典顺序决定哪只标的吃掉全部资金。
    for buy in (False, True):
        scale = 1.
        if buy:
            budget = sum(d for d in deltas if d > 0) * (1 + slip) * (1 + fee)
            scale = min(1., cash / budget) if budget else 0.
        for i, delta in enumerate(deltas):
            if not delta or (delta > 0) != buy or scale == 0:
                continue
            units = delta * scale / opens[i] if targets[i] else -shares[i]
            price = opens[i] * (1 + slip if buy else 1 - slip)
            amount = abs(units) * price
            cost = amount * fee
            cash = max(0., cash - units * price - cost)  # 满仓时消除浮点尾差
            shares[i] += units
            trades.append((day, previous, symbols[i], "buy" if buy else "sell",
                           abs(units), price, amount, cost, abs(units) * opens[i] * slip))
    return cash


def _metrics(equity: pd.Series, benchmark: pd.Series, trades: pd.DataFrame,
             cash: float, crypto: bool) -> dict:
    summary = compute_metrics(equity, [])
    n = 365 if crypto else TRADING_DAYS
    daily = equity.pct_change().dropna()
    std = float(daily.std()) if len(daily) > 1 else 0.
    benchmark_return = float(benchmark.iloc[-1] / benchmark.iloc[0] - 1)
    return {
        **{k: summary[k] for k in ("total_return", "cagr", "max_drawdown")},
        "sharpe": float(daily.mean() / std * math.sqrt(n)) if std > 0 else 0.,
        "volatility": std * math.sqrt(n),
        "benchmark_return": benchmark_return,
        "excess_return": summary["total_return"] - benchmark_return,
        "fees": float(trades["fee"].sum()),
        "slippage": float(trades["slippage"].sum()),
        "cash": float(cash),
        "n_trades": len(trades),
    }


def simulate(plan: Plan, bars: dict[Asset, pd.DataFrame]) -> Result:
    """区间前只预热信号，首个交易日前一行记录本金。以每日开盘价估算调仓份额。

    周、月调仓取市场日历中该周、月的首个开盘。日历取组合内有报价日期的并集。
    基准的每一份本金在对应标的区间内首次开盘时买入，此前持现金，不计费用。
    """
    history = _prepare(plan, bars)
    symbols = list(history)
    weights = _weights(plan, history).sort_index()
    full = weights.index
    first = full.searchsorted(pd.Timestamp(plan.start))
    days = full[first:]
    initial = full[first - 1] if first else days[0] - pd.Timedelta(days=1)
    dates = days.insert(0, initial)
    opens = pd.DataFrame({s: df["adj_open"] for s, df in history.items()}).loc[days]
    closes = pd.DataFrame({s: df["adj_close"] for s, df in history.items()}).reindex(dates)
    # 不把缺价日当作可交易日，只有估值才沿用最近一次收盘。
    marks = closes.ffill().fillna(0.)
    frozen = opens.isna() | closes.shift(1).loc[days].isna()
    signals = weights.reindex(dates, fill_value=0.)
    warnings = []
    missing = int(opens.isna().sum().sum())
    if missing:
        warnings.append(f"组合日历中有 {missing} 条日线缺失。当天及下一次开盘冻结该标的，按最近收盘估值。")
    trades = []
    cash = plan.capital
    shares = [0.] * len(history)
    curve = [cash]
    for i, day in enumerate(days):
        prev = dates[i]
        if _due(plan.rebalance, prev, day):
            cash = _rebalance(plan, day, prev, symbols, opens.iloc[i].tolist(),
                              marks.iloc[i].tolist(), frozen.iloc[i].tolist(),
                              signals.iloc[i].tolist(), cash, shares, trades)
        curve.append(cash + sum(q * c for q, c in zip(shares, marks.iloc[i + 1].tolist())))
    if not trades:
        warnings.append("本次没有成交，请检查信号、调仓频率和指标需要的历史长度。")
    equity = pd.Series(curve, index=dates, name="equity")
    # “买入并持有”按标的分配等额本金，缺少首日报价的标的从上市日才开始计收益。
    entry = pd.Series({s: opens[s].dropna().iloc[0] for s in symbols})
    growth = closes.iloc[1:].ffill().div(entry).fillna(1.)
    benchmark = growth.mean(axis=1).mul(plan.capital).reindex(dates, fill_value=plan.capital)
    benchmark.name = "benchmark"
    records = pd.DataFrame(trades, columns=_TRADE_COLUMNS)
    latest = marks.iloc[-1].tolist()
    values = [q * c for q, c in zip(shares, latest)]
    targets = _targets(signals.iloc[-1].tolist(), values, closes.iloc[-1].isna().tolist(), curve[-1])
    holdings = pd.DataFrame({
        "symbol": symbols,
        "as_of": [df.index[-1] for df in history.values()],
        "shares": shares, "close": latest, "value": values,
        "weight": [v / curve[-1] for v in values],
        "target_weight": [v / curve[-1] for v in targets],
        "delta_value": [t - v for t, v in zip(targets, values)],
    })
    metrics = _metrics(equity, benchmark, records, cash, next(iter(bars)).market == "CRYPTO")
    return Result(equity, benchmark, records, holdings, metrics, warnings)


def contributions(out: Result) -> pd.DataFrame:
    """分解整个模拟区间的净盈亏。买卖金额含滑点，因此只另扣一次手续费。"""
    held = out.holdings.set_index("symbol")
    grouped = pd.DataFrame(index=held.index)
    for action in ("buy", "sell"):
        orders = out.trades[out.trades.action == action]
        grouped[action] = orders.groupby("symbol").amount.sum().astype(float)
    for cost in ("fee", "slippage"):
        grouped[cost] = out.trades.groupby("symbol")[cost].sum().astype(float)
    grouped = grouped.fillna(0.)
    grouped["value"] = held.value
    grouped["pnl"] = grouped.value + grouped.sell - grouped.buy - grouped.fee
    grouped["contribution"] = grouped.pnl / out.equity.iloc[0]
    return grouped.sort_values("pnl", ascending=False).reset_index()
