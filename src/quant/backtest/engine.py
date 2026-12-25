from __future__ import annotations

from collections.abc import Mapping
from datetime import date

import pandas as pd

from quant.backtest.costs import commission, stamp_tax
from quant.backtest.portfolio import BacktestResult, OpenTrade, Slot, Trade
from quant.config import Settings

LIMIT_UP_RATIO = 1.095  # 主板涨跌停 ±10%，按开盘价偏离昨收 ±9.5% 近似判定
LIMIT_DOWN_RATIO = 0.905


class Backtester:
    def __init__(self, bars: dict[str, pd.DataFrame],
                 positions: dict[str, pd.Series], settings: Settings, *,
                 start: date | None = None, exits: Mapping[str, pd.Series] | None = None):
        """start 之前的行情只用来算指标，不买卖；到 start 那天目标仓位已经是 1 的，当天开盘就买。"""
        for sym, pos in positions.items():
            assert pos.index.equals(bars[sym].index), f"{sym}: 信号与行情索引不一致"
        self.bars = bars
        self.settings = settings
        self.start = None if start is None else pd.Timestamp(start)
        # T-1 收盘算出的目标仓位，T 日开盘才执行；不 shift 就成了用当天收盘价决定当天开盘的买卖。
        self.desired = {s: p.shift(1).fillna(0).astype(int) for s, p in positions.items()}
        # ffill：跌停卖不掉会顺延好几天，写的仍是让它离场的那天的原因。
        self.exits = {s: r.ffill().shift(1) for s, r in (exits or {}).items()}

    def run(self) -> BacktestResult:
        symbols = list(self.bars)
        budget = self.settings.capital / len(symbols)
        slots = {s: Slot(symbol=s, cash=budget, budget=budget) for s in symbols}
        calendar = sorted(set().union(*[set(df.index) for df in self.bars.values()]))
        equity: dict[pd.Timestamp, float] = {}
        trades: list[Trade] = []
        skipped: list[tuple] = []

        for t in calendar:
            trading = self.start is None or t >= self.start
            if not trading:
                equity.clear()  # 起始日之前只留最后一天：净值从那天的本金算起，才不会漏掉第一天的盈亏
            for sym in symbols:
                slot, df = slots[sym], self.bars[sym]
                if t not in df.index:
                    continue
                row = df.loc[t]
                self._apply_factor(slot, row)
                want = int(self.desired[sym].loc[t])
                if trading and want == 1 and slot.shares == 0:
                    self._try_buy(slot, row, t, trades, skipped)
                elif want == 0 and slot.shares > 0:
                    self._try_sell(slot, row, t, trades, skipped)
                slot.last_close = float(row["close"])
                slot.last_factor = float(row["adj_factor"])
            equity[t] = sum(sl.cash + sl.shares * (sl.last_close or 0.0)
                            for sl in slots.values())
        left = [OpenTrade(sl.symbol, sl.entry_date, sl.shares, sl.last_close,
                          sl.shares * sl.last_close - sl.cost_basis)
                for sl in slots.values() if sl.shares > 0]
        return BacktestResult(pd.Series(equity).sort_index(), trades, skipped, left)

    def _apply_factor(self, slot: Slot, row: pd.Series) -> None:
        f = float(row["adj_factor"])
        if slot.last_factor is None or f == slot.last_factor:
            return
        # 除权除息：股数按因子比率调整（等于分红再投资），昨收折算成除权参考价。
        # 不折算昨收的话，10 送 10 的价格缺口会被当成跌停。
        ratio = f / slot.last_factor
        if slot.shares > 0:
            slot.shares *= ratio
        if slot.last_close is not None:
            slot.last_close /= ratio

    def _limit_up(self, row: pd.Series, prev_close: float | None) -> bool:
        if prev_close is None:
            return False
        one_word = row["high"] == row["low"] and row["close"] > prev_close
        return float(row["open"]) >= prev_close * LIMIT_UP_RATIO or bool(one_word)

    def _limit_down(self, row: pd.Series, prev_close: float | None) -> bool:
        if prev_close is None:
            return False
        one_word = row["high"] == row["low"] and row["close"] < prev_close
        return float(row["open"]) <= prev_close * LIMIT_DOWN_RATIO or bool(one_word)

    def _try_buy(self, slot: Slot, row: pd.Series, t: pd.Timestamp,
                 trades: list[Trade], skipped: list[tuple]) -> None:
        if self._limit_up(row, slot.last_close):
            skipped.append((t, slot.symbol, "涨停无法买入，顺延"))
            return
        cfg = self.settings.costs
        px = float(row["open"]) * (1 + cfg.slippage)
        # 取固定额度与现金的较小者：赚到的钱留作现金，不放大下一轮仓位。
        spendable = min(slot.cash, slot.budget)
        qty = int(spendable // (px * 100)) * 100
        while qty >= 100 and qty * px + commission(qty * px, cfg) > spendable:
            qty -= 100
        if qty < 100:
            skipped.append((t, slot.symbol, "资金不足一手，放弃"))
            return
        fee = commission(qty * px, cfg)
        slot.cash -= qty * px + fee
        slot.shares = float(qty)
        slot.entry_date = t
        slot.cost_basis = qty * px + fee
        trades.append(Trade(slot.symbol, "buy", t, px, float(qty), fee))

    def _try_sell(self, slot: Slot, row: pd.Series, t: pd.Timestamp,
                  trades: list[Trade], skipped: list[tuple]) -> None:
        if slot.entry_date is not None and slot.entry_date >= t:
            skipped.append((t, slot.symbol, "T+1 当日不可卖"))
            return
        if self._limit_down(row, slot.last_close):
            skipped.append((t, slot.symbol, "跌停无法卖出，顺延"))
            return
        cfg = self.settings.costs
        px = float(row["open"]) * (1 - cfg.slippage)
        notional = slot.shares * px
        fee = commission(notional, cfg)
        tax = stamp_tax(notional, t.date(), cfg)
        proceeds = notional - fee - tax
        pnl = proceeds - slot.cost_basis
        holding = (t - slot.entry_date).days if slot.entry_date is not None else None
        slot.cash += proceeds
        reason = self.exits[slot.symbol].loc[t] if slot.symbol in self.exits else None
        trades.append(Trade(slot.symbol, "sell", t, px, slot.shares, fee, tax, pnl, holding, reason))
        slot.shares = 0.0
        slot.entry_date = None
        slot.cost_basis = 0.0
