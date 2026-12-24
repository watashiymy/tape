"""全市场扫描：收盘后扫一遍沪深主板非 ST，输出当日新增的买入信号。
耗时 = 固定开销（拉全市场清单 2-4 分钟，7 天内复用本地那份）+ 每只 0.5-2 秒。
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from quant.config import load_settings
from quant.data import symbols
from quant.data.baostock_provider import BaostockProvider, SourceUnavailable
from quant.data.cache import BarCache
from quant.data.service import DataService
from quant.signal import baseday, scan_meta
from quant.signal.market_scan import classify_and_scan, sort_signals
from quant.strategy import build_strategies

SCAN_DIR = Path("output/scan")
CACHE_DIR = Path("data/cache")
SYMBOLS_PATH = symbols.SYMBOLS_PATH
CSV_COLUMNS = ["date", "symbol", "name", "strategy", "close", "pct_chg",
               "amount", "amount_ratio_20d"]
SKIP_KEYS = ("stale", "insufficient_history", "is_st", "low_liquidity", "no_signal")
PROGRESS_EVERY = 25
MAX_FAILURES_IN_A_ROW = 20
# 每一次都已经在数据源那一层重连过几轮了，两次就够说明不是哪一只股票的问题。
MAX_OUTAGES_IN_A_ROW = 2


def require_strategies(strategy_cfg: dict[str, dict]) -> list:
    strategies = build_strategies(strategy_cfg)
    if not strategies:
        sys.exit("配置里没有任何策略（settings.yaml 的 strategies 段缺失或为空），拒绝空跑")
    return strategies


def fetch_with_retry(service, symbol: str, start, end):
    try:
        return service.get_bars(symbol, start, end)
    except SourceUnavailable:
        raise
    except Exception:
        return service.get_bars(symbol, start, end)


def resolve_expected(provider: BaostockProvider, date_arg: str | None) -> date:
    if date_arg:
        return date.fromisoformat(date_arg)
    try:
        expected = baseday.latest_trading_day(provider)
    except baseday.CalendarError as e:
        sys.exit(str(e))
    if note := baseday.weekday_note(expected):
        print(note.replace("基准为", "扫描基准为"))
    return expected


def require_trading_day(provider: BaostockProvider, expected: date) -> None:
    try:
        baseday.require_trading_day(provider, expected)
    except baseday.NotTradingDay as e:
        sys.exit(str(e))


def data_not_ready_reason(expected: date, *, scanned: int, stale: int) -> str | None:
    """scanned 要扣掉取数失败的票，否则只要失败一只，stale == scanned 就永远不成立。"""
    if scanned == 0:
        return (f"全部标的取数失败，没有一只完成判定——本轮没有任何结论（不是"
                f"「{expected} 无新信号」）。未写 CSV，见上面的失败清单")
    if stale and stale == scanned:
        return (f"全部 {scanned} 只标的的数据都停在 {expected} 之前：这是「数据未就绪」，"
                f"不是「今日无新信号」（baostock 约 17:30 后才有当日数据）。"
                f"未写 CSV，稍后再试")
    return None


def stop_early_reason(in_a_row: list[Exception], *, done: int, total: int) -> str | None:
    outages = sum(isinstance(e, SourceUnavailable) for e in in_a_row[-MAX_OUTAGES_IN_A_ROW:])
    if len(in_a_row) < MAX_FAILURES_IN_A_ROW and outages < MAX_OUTAGES_IN_A_ROW:
        return None
    last = in_a_row[-1]
    # 面板按这句的格式找原因（runner/failure.py），改字要两边一起改。
    return (f"连续 {len(in_a_row)} 只取数失败，提前停下（扫到 {done}/{total} 只，没有保存结果）。"
            f"最后一次的原因：{type(last).__name__}: {last}")


def print_failures(failures: list[tuple[str, str]]) -> None:
    if not failures:
        return
    print("失败清单（重试一次后仍失败）：")
    for sym, err in failures:
        print(f"  {sym}: {err}")


def load_universe(provider: BaostockProvider, expected: date, *,
                  refresh: bool = False) -> pd.DataFrame:
    if not refresh:
        cached = symbols.load_symbols(SYMBOLS_PATH)
        if cached is not None:
            listing, as_of = cached
            if symbols.is_fresh(as_of, date.today()):
                print(f"复用本地清单（as_of={as_of}，{len(listing)} 只，{SYMBOLS_PATH}）；"
                      f"省下拉取全市场清单的 2-4 分钟，要强制重拉加 --refresh-symbols")
                return listing
            print(f"本地清单已过期（as_of={as_of}），重新拉取全市场清单…")
        else:
            print(f"本地无全市场清单（{SYMBOLS_PATH}），首次拉取全市场清单…")
    else:
        print("按 --refresh-symbols 重新拉取全市场清单…")
    listing = provider.get_all_symbols(expected)
    symbols.save_symbols(listing, expected, SYMBOLS_PATH)
    print(f"已拉取全市场清单 {len(listing)} 只并保存到 {SYMBOLS_PATH}（as_of={expected}）")
    return listing


def main() -> None:
    # argparse 默认认前缀缩写：不关掉的话，误输入的 --refresh 会被当成 --refresh-symbols。
    ap = argparse.ArgumentParser(description="全市场每日买入信号扫描（沪深主板非 ST）",
                                 allow_abbrev=False)
    ap.add_argument("--config", default="config/settings.yaml")
    ap.add_argument("--limit", type=int, default=None, help="只扫前 N 只（试跑用）")
    ap.add_argument("--date", default=None,
                    help="以指定交易日为基准扫描（YYYY-MM-DD；缺省用最近交易日）")
    ap.add_argument("--refresh-symbols", action="store_true",
                    help="强制重拉全市场清单（默认 7 天内复用本地 data/symbols.parquet）。"
                         "注意与回测脚本的 --refresh 不是一回事，后者刷的是行情缓存")
    args = ap.parse_args()

    settings = load_settings(args.config)
    strategies = require_strategies(settings.strategies)
    scan_cfg = settings.scan
    t0 = time.monotonic()
    started_at = datetime.now()
    print("全市场扫描开始", flush=True)

    signals: list[dict] = []
    failures: list[tuple[str, str]] = []
    in_a_row: list[Exception] = []
    counts = dict.fromkeys(SKIP_KEYS, 0)
    signal_symbols = 0
    with BaostockProvider() as provider:
        expected = resolve_expected(provider, args.date)
        # load_universe 用本地清单时不校验日期，所以这里要单独查一次。
        require_trading_day(provider, expected)
        try:
            universe = load_universe(provider, expected, refresh=args.refresh_symbols)
        except ValueError as e:
            sys.exit(str(e))
        pool_total = len(universe)
        if args.limit:
            universe = universe.head(args.limit)
        total = len(universe)
        if total == 0:
            sys.exit(f"扫描池为空（{SYMBOLS_PATH} 里 0 只标的），拒绝空跑——"
                     f"加 --refresh-symbols 重拉清单，或删掉该文件后重跑")
        print(f"基准日 {expected}，扫描池 {total} 只，策略: {[s.name for s in strategies]}，"
              f"流动性门槛 20日均额 ≥ {scan_cfg.min_avg_amount:,.0f} 元")
        start = expected - timedelta(days=scan_cfg.history_days)
        service = DataService(provider, BarCache(CACHE_DIR))
        # 不能用 t0：它含拉清单的几分钟，面板据此推算的剩余时间会偏高好几倍。
        t_loop = time.monotonic()
        for i, (sym, name) in enumerate(zip(universe["symbol"], universe["name"]), 1):
            try:
                df, _warns = fetch_with_retry(service, sym, start, expected)
                df.attrs["symbol"], df.attrs["name"] = sym, name
                sigs, skip = classify_and_scan(df, strategies, expected,
                                               scan_cfg.min_avg_amount,
                                               overlays=settings.overlays)
            except Exception as e:
                failures.append((sym, f"{type(e).__name__}: {e}"))
                in_a_row.append(e)
                if stop := stop_early_reason(in_a_row, done=i, total=total):
                    print_failures(failures)
                    sys.exit(f"\n{stop}")
            else:
                in_a_row.clear()
                if skip is not None:
                    counts[skip] += 1
                elif sigs:
                    signal_symbols += 1
                    signals.extend(sigs)
                else:
                    counts["no_signal"] += 1
            if i % PROGRESS_EVERY == 0 or i == total:
                print(f"[{i}/{total}] 信号 {len(signals)} 条，失败 {len(failures)} 只，"
                      f"耗时 {time.monotonic() - t_loop:.0f}s", flush=True)
                if i == PROGRESS_EVERY:
                    early = data_not_ready_reason(expected, scanned=i - len(failures),
                                                  stale=counts["stale"])
                    if early:
                        print_failures(failures)
                        sys.exit(f"\n{early}\n（前 {i}/{total} 只即已判定，"
                                 f"没有跑完全量）")

    signals = sort_signals(signals)
    # 必须排在落盘之前：数据未就绪时写出的空 CSV 会盖掉同一天早先的真结果。
    reason = data_not_ready_reason(expected, scanned=total - len(failures),
                                   stale=counts["stale"])
    if reason:
        print_failures(failures)
        sys.exit(f"\n{reason}（扫描 {total} 只，失败 {len(failures)} 只，"
                 f"总耗时 {time.monotonic() - t0:.0f}s）")

    print(f"\n===== {expected} 全市场新增买入信号 =====")
    if not signals:
        print("今日无新信号")
    else:
        with pd.option_context("display.float_format", "{:,.2f}".format):
            print(pd.DataFrame(signals[: scan_cfg.top_n], columns=CSV_COLUMNS)
                  .to_string(index=False))
        if len(signals) > scan_cfg.top_n:
            print(f"（终端仅展示成交额前 {scan_cfg.top_n} 条，共 {len(signals)} 条，全量见 CSV）")

    print(f"\n汇总：扫描 {total} 只 → 信号 {len(signals)} 条（{signal_symbols} 只标的）；"
          f"跳过 stale={counts['stale']}"
          f" insufficient_history={counts['insufficient_history']}"
          f" is_st={counts['is_st']}"
          f" low_liquidity={counts['low_liquidity']}"
          f" no_signal={counts['no_signal']}；"
          f"失败 {len(failures)} 只；总耗时 {time.monotonic() - t0:.0f}s")
    print_failures(failures)

    SCAN_DIR.mkdir(parents=True, exist_ok=True)
    out = scan_meta.scan_csv_path(expected, args.limit, SCAN_DIR)
    meta = scan_meta.ScanMeta(
        date=expected, scanned=total, pool_total=pool_total, limit=args.limit,
        signals=len(signals), skipped=dict(counts), failed=len(failures),
        elapsed_s=time.monotonic() - t0, started_at=started_at)
    existing = scan_meta.load_meta(out)
    if existing is not None and existing.judged > meta.judged:
        out = out.with_name(f"{out.stem}_judged{meta.judged}{out.suffix}")
        print(f"\n注意：同名产物 {scan_meta.scan_csv_path(expected, args.limit, SCAN_DIR)} "
              f"那趟走完判定 {existing.judged} 只，比本趟的 {meta.judged} 只更完整；"
              f"本次**没有覆盖**它，新结果另存为 {out.name}。"
              f"确定要用新的就把那两个文件删掉再重跑。")
    pd.DataFrame(signals, columns=CSV_COLUMNS).to_csv(out, index=False)
    # 先写 CSV 再写 meta：中途挂掉时，缺范围记录好过只有范围记录、没有结果。
    saved_meta = scan_meta.save_meta(meta, out)
    # 面板靠「已保存:」这个开头找产物，meta 那一行不能用同样的开头。
    print(f"已保存: {out}")
    print(f"已记录扫描范围: {saved_meta}（{scan_meta.scope_badge(meta)[0]}）")


if __name__ == "__main__":
    main()
