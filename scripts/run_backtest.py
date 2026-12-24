from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, fields
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from quant.backtest.engine import Backtester
from quant.backtest.portfolio import BacktestResult, Trade
from quant.config import OverlaysCfg, Settings, load_settings
from quant.data.baostock_provider import BaostockProvider
from quant.data.cache import BarCache
from quant.data.service import DataService
from quant.report.charts import equity_chart, kline_chart
from quant.report.metrics import compute_metrics
from quant.strategy import REGISTRY, build_strategies
from quant.strategy.base import Strategy
from quant.strategy.pipeline import target_positions

OUTPUT = Path("output")

TRADE_COLUMNS = [f.name for f in fields(Trade)]
SKIPPED_COLUMNS = ["date", "symbol", "reason"]


def write_trades(trades: list[Trade], path: Path) -> None:
    # 必须显式给 columns：零成交时 DataFrame([]) 没有列，写出的空文件会让 read_csv 报 EmptyDataError。
    pd.DataFrame([vars(t) for t in trades], columns=TRADE_COLUMNS).to_csv(path, index=False)


def equal_weight_hold(bars: dict[str, pd.DataFrame]) -> pd.Series:
    """ffill 补停牌日，fillna(1.0) 补上市之前的日子（那一份按现金算），顺序不能反。"""
    norm = [df["adj_close"] / df["adj_close"].iloc[0] for df in bars.values()]
    # sort=True：各标的上市日不同，不按日期排好序的话 ffill 会拿后面的价补前面。
    return pd.concat(norm, axis=1, sort=True).ffill().fillna(1.0).mean(axis=1)


def strategy_positions(strat: Strategy, bars: dict[str, pd.DataFrame],
                       overlays: OverlaysCfg) -> dict[str, pd.Series]:
    return {sym: target_positions(df, strat, overlays) for sym, df in bars.items()}


def config_snapshot(settings: Settings) -> dict:
    return json.loads(json.dumps(asdict(settings), ensure_ascii=False, default=str))


def write_run_outputs(run_dir: Path, metrics: dict, result: BacktestResult,
                      bars: dict[str, pd.DataFrame], benchmarks: dict[str, pd.Series],
                      snapshot: dict, *, klines: bool = False) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "config_snapshot.json").write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    result.equity.rename("equity").to_csv(run_dir / "equity.csv")
    write_trades(result.trades, run_dir / "trades.csv")
    pd.DataFrame(result.skipped, columns=SKIPPED_COLUMNS).to_csv(
        run_dir / "skipped.csv", index=False)
    equity_chart(result.equity, benchmarks).write_html(run_dir / "report.html")
    if klines:
        for sym, df in bars.items():
            sym_trades = [t for t in result.trades if t.symbol == sym]
            kline_chart(df, sym_trades, sym).write_html(run_dir / f"kline_{sym}.html")
    # metrics.json 必须最后写：面板拿它当完成标记，先写的话，中断后的半截目录会被当成完整回测。
    (run_dir / "metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/settings.yaml")
    ap.add_argument("--strategy", default=None,
                    help=f"只跑指定策略（{' / '.join(REGISTRY)}），默认全部")
    ap.add_argument("--refresh", action="store_true", help="强制全量刷新行情缓存")
    ap.add_argument("--klines", action="store_true",
                    help="额外落盘每只标的的 K 线 HTML（约 +5 MB/只；"
                         "面板不需要它，只在想离线打开/转发单个图时才加）")
    args = ap.parse_args()

    settings = load_settings(args.config)
    strategies = build_strategies(settings.strategies)
    if args.strategy:
        strategies = [s for s in strategies if s.name == args.strategy]
        if not strategies:
            if args.strategy not in REGISTRY:
                sys.exit(f"未知策略 {args.strategy!r}，可用: {list(REGISTRY)}")
            sys.exit(f"{args.strategy!r} 已注册，但不在 {args.config} 的 strategies 段里"
                     f"——把它的参数加进去（哪怕是空参数）才跑得起来")
    if not strategies:
        sys.exit("配置里没有任何策略（settings.yaml 的 strategies 段缺失或为空），拒绝空跑")

    cache = BarCache("data/cache")
    bars: dict[str, pd.DataFrame] = {}
    with BaostockProvider() as provider:
        service = DataService(provider, cache)
        for sym in settings.universe:
            df, warns = service.get_bars(sym, settings.start, refresh=args.refresh)
            for w in warns:
                print(f"[warn] {sym}: {w}")
            bars[sym] = df
            print(f"[data] {sym}: {len(df)} 根K线 ({df.index.min().date()} ~ {df.index.max().date()})")
        bench_close = provider.get_index_daily(
            settings.benchmark, settings.start, pd.Timestamp.now().date())["close"]

    benchmarks = {"沪深300(价格指数,不含分红)": bench_close, "等权买入持有": equal_weight_hold(bars)}
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    snapshot = config_snapshot(settings)

    for strat in strategies:
        positions = strategy_positions(strat, bars, settings.overlays)
        result = Backtester(bars, positions, settings).run()
        metrics = compute_metrics(result.equity, result.trades)

        run_dir = OUTPUT / f"{strat.name}_{stamp}"
        write_run_outputs(run_dir, metrics, result, bars, benchmarks, snapshot,
                          klines=args.klines)

        print(f"\n===== {strat.name} =====")
        for k, v in metrics.items():
            print(f"  {k:>18}: {v:.4f}" if isinstance(v, float) else f"  {k:>18}: {v}")
        print(f"  报告目录: {run_dir}")

    # 面板靠这一行判断整轮跑完，只能在循环外打一次。
    print(f"\n全部完成: {len(strategies)} 个策略")


if __name__ == "__main__":
    main()
