"""信号跟踪：算出信号池在某个交易日的 BUY/SELL 变化，顺带更新持仓的行情。"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from quant import market
from quant.config import load_settings
from quant.data.baostock_provider import BaostockProvider, SourceUnavailable
from quant.data.cache import BarCache
from quant.data.service import DataService
from quant.journal import pnl, store
from quant.market.store import MarketStore, calendar_complete, fetch_calendar
from quant.signal import baseday
from quant.signal.scan import scan
from quant.strategy import build_strategies

SIGNAL_DIR = Path("output/signals")
MARKET_DIR = Path("data/market")
CSV_COLUMNS = ["date", "symbol", "strategy", "action", "close"]


def require_strategies(strategy_cfg: dict[str, dict]) -> list:
    strategies = build_strategies(strategy_cfg)
    if not strategies:
        sys.exit("配置里没有任何策略（settings.yaml 的 strategies 段缺失或为空），拒绝空跑")
    return strategies


def latest_data_day(bars: dict[str, pd.DataFrame]) -> date:
    if not bars:
        raise ValueError("信号池里没有任何标的有行情数据")
    return max(df.index.max().date() for df in bars.values() if len(df))


def split_by_day(bars: dict[str, pd.DataFrame], base: date
                 ) -> tuple[dict[str, pd.DataFrame], dict[str, date]]:
    usable: dict[str, pd.DataFrame] = {}
    stale: dict[str, date] = {}
    cutoff = pd.Timestamp(base)
    for sym, df in bars.items():
        # 必须截断：指定历史日期时，不截会拿最新一根 K 线算信号，文件名写的却是历史那天。
        cut = df[df.index <= cutoff]
        if len(cut) == 0 or cut.index.max().date() < base:
            stale[sym] = df.index.max().date() if len(df) else None
        else:
            usable[sym] = cut
    return usable, stale


def refresh_calendar(provider, today: date) -> None:
    """面板靠它判断行情旧不旧。没更新成不影响算信号。"""
    try:
        days, trading = fetch_calendar(provider, today)
        why = calendar_complete(days, trading, today, today, market.WINDOW_TRADING_DAYS)
        if why:
            raise ValueError(why)
        MarketStore(MARKET_DIR).save_calendar(days, trading)
    except Exception as e:
        print(f"[warn] 交易日历没更新：{type(e).__name__}: {e}")


def refresh_holdings(service: DataService, pool: Sequence[str], start: date) -> None:
    """面板拿这些收盘价核对计划止损价。没更新成不影响算信号。"""
    try:
        positions = pnl.compute_pnl(store.load_trades()).positions
    except RuntimeError as e:
        print(f"[warn] 持仓行情没更新：{e}")
        return
    updated = []
    for symbol in (p.symbol for p in positions if p.shares > 0 and p.symbol not in pool):
        try:
            service.get_bars(symbol, start)
            updated.append(symbol)
        except SourceUnavailable as e:
            print(f"[warn] {symbol}: 持仓行情没更新：{e}；数据源连不上，其余持仓不再试")
            break
        except Exception as e:
            print(f"[warn] {symbol}: 持仓行情没更新：{type(e).__name__}: {e}")
    if updated:
        print(f"已更新不在信号池里的持仓行情：{'、'.join(updated)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--date", default=None,
                    help="基准交易日 YYYY-MM-DD。留空 = 池子数据最新的那一天"
                         "（今天的还没更新就自动退到上一交易日，并在日志里说明）")
    args = ap.parse_args()

    settings = load_settings("config/settings.yaml")
    strategies = require_strategies(settings.strategies)
    requested = date.fromisoformat(args.date) if args.date else None

    bars: dict[str, pd.DataFrame] = {}
    with BaostockProvider() as provider:
        try:
            if requested is not None:
                baseday.require_trading_day(provider, requested)
            expected = baseday.latest_trading_day(provider)
        except ValueError as e:
            sys.exit(str(e))
        if requested is None and (note := baseday.weekday_note(expected)):
            print(note)
        service = DataService(provider, BarCache("data/cache"))
        for sym in settings.universe:
            df, warns = service.get_bars(sym, settings.start)
            for w in warns:
                print(f"[warn] {sym}: {w}")
            bars[sym] = df
        refresh_holdings(service, settings.universe, settings.start)
        refresh_calendar(provider, date.today())

    if requested is not None:
        base = requested
    else:
        try:
            base = latest_data_day(bars)
        except ValueError as e:
            sys.exit(str(e))
        if base < expected:
            print(f"[注意] 数据最新到 {base}，{expected} 的还没更新（baostock 约 17:30 后才有）。"
                  f"以下是 {base} 的信号；想要 {expected} 的，稍后不带参数重跑即可。")

    usable, stale = split_by_day(bars, base)
    if not usable:
        # 面板按这句的开头识别「数据未就绪」（runner/progress.py 的 _STALE），改字要两边一起改。
        latest = sorted({d for d in stale.values() if d is not None})
        print(f"全部标的数据均未更新到 {base}，稍后再试（最新: {latest}）")
        sys.exit(1)
    if stale:
        print(f"以下标的没有 {base} 的数据（多为停牌），本次跳过：")
        for s, d in stale.items():
            print(f"  {s}: 最新 {d}")

    signals = scan(usable, strategies, overlays=settings.overlays)
    print(f"\n===== {base} 信号 =====（{len(usable)} 只 × {len(strategies)} 个策略）")
    if not signals:
        print(f"{base} 无新信号")
    else:
        print(pd.DataFrame(signals).to_string(index=False))
    SIGNAL_DIR.mkdir(parents=True, exist_ok=True)
    out = SIGNAL_DIR / f"{base}.csv"
    pd.DataFrame(signals, columns=CSV_COLUMNS).to_csv(out, index=False)
    print(f"已保存: {out}")


if __name__ == "__main__":
    main()
