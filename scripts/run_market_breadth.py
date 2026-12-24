"""日志格式是给 runner 的接口：progress.parse_market_breadth 按它解析，改字要两边一起改。
不许打出 process.DONE_MARKERS 里「已保存」开头的那个标记：runner 按子串判成败，失败的一轮会被记成成功。
"""
from __future__ import annotations

import sys
import time as _time
from collections.abc import Callable
from datetime import date, time, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from quant import market
from quant.data.baostock_provider import BaostockError, BaostockProvider, SnapshotInvalid
from quant.market import breadth
from quant.market.store import MarketStore, calendar_complete

WINDOW_TRADING_DAYS = market.WINDOW_TRADING_DAYS
CALENDAR_BACK_DAYS, CALENDAR_AHEAD_DAYS = 500, 60
RECOMPUTE_EVERY = 5
SESSION_RETRIES = 2
ROWS_FLOOR_RATIO = 0.98  # 比相邻快照少 2% 以上，多半是数据源还没入库完
MARKET_DIR = Path("data/market")


class SessionLost(RuntimeError):
    pass


def _recompute(ms: MarketStore, window: list[date], cache: dict[date, pd.DataFrame],
               log: Callable[[str], None]) -> None:
    for d in ms.snapshot_dates():
        if d in window and d not in cache:
            cache[d] = ms.load_snapshot(d)
    snaps = {d: df for d, df in cache.items() if d in window}
    if snaps:
        ms.save_breadth(breadth.compute(snaps, window))
        for line in breadth.suspicious_suspended(snaps):
            log(f"注意：{line}")
    log(f"指标表已重算：{len(snaps)} 天")


def run(provider_factory: Callable[[], BaostockProvider], ms: MarketStore, *, today: date,
        now_t: time, log: Callable[[str], None]) -> int:
    ms.clean_tmp()
    provider = provider_factory()
    provider.__enter__()
    cache: dict[date, pd.DataFrame] = {}
    try:
        start = today - timedelta(days=CALENDAR_BACK_DAYS)
        end = today + timedelta(days=CALENDAR_AHEAD_DAYS)
        trading = frozenset(provider.get_trade_calendar(start, end))
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        last_done = _last_finished_trading_day(trading, today, now_t)
        why = calendar_complete(days, trading, today, last_done, WINDOW_TRADING_DAYS)
        if why:
            log(f"补数失败：交易日历不完整（{why}），本次不补数也不删文件")
            return 2
        ms.save_calendar(days, trading)
        window = sorted(d for d in trading if d <= last_done)[-WINDOW_TRADING_DAYS:]
        permanent = ms.permanent_gaps()
        have = set(ms.snapshot_dates())
        todo = [d for d in reversed(window) if d not in have and d not in permanent]
        log(f"待补 {len(todo)} 天")
        n, saved_since, failed_past, today_missing, session_lost = len(todo), 0, [], None, False
        for i, day in enumerate(todo, 1):
            t0 = _time.monotonic()
            try:
                outcome = _fetch_one(provider_factory, provider, day, today)
            except SessionLost as e:
                log(f"[{i}/{n}] {day} 跳过：{e}")
                session_lost = True
                break  # 不记缺口：是会话断了，不是数据源没有这天的数据
            if isinstance(outcome, str):
                log(f"[{i}/{n}] {day} 跳过：{outcome}")
                if day == today:
                    today_missing = day
                else:
                    ms.record_failure(day, failed_on=today)
                    failed_past.append(day)
                continue
            df, provider = outcome
            floor = ms.neighbour_rows(day)
            if floor is not None and len(df) < ROWS_FLOOR_RATIO * floor:
                reason = f"只有 {len(df)} 行，少于相邻快照的 98%（{floor} 行），可能入库中途"
                log(f"[{i}/{n}] {day} 跳过：{reason}")
                if day == today:
                    today_missing = day
                else:
                    ms.record_failure(day, failed_on=today)
                    failed_past.append(day)
                continue
            ms.save_snapshot(day, df)
            cache[day] = df
            log(f"[{i}/{n}] {day} {len(df)} 行 用时 {_time.monotonic() - t0:.1f}s")
            saved_since += 1
            if saved_since % RECOMPUTE_EVERY == 0:
                _recompute(ms, window, cache, log)
        _recompute(ms, window, cache, log)
        ms.apply_retention(window_first=window[0])
        if session_lost:
            log("补数失败：数据源会话失效，重新登录后仍然失败；已存的日子保留，稍后再试")
            return 3
        if failed_past:
            dates = "、".join(d.isoformat() for d in failed_past)
            log(f"补数失败：{dates} 拿不到数据（已记录，再失败一次将不再重试）")
            return 1
        done = max((d for d in window if d in set(ms.snapshot_dates())), default=None)
        tail = (f"；{today_missing} 的收盘数据还没发布，稍后再试" if today_missing else "")
        log(f"全部完成: 已补到 {done}{tail}")
        return 0
    finally:
        provider.__exit__(None, None, None)


def _last_finished_trading_day(trading: frozenset[date], today: date, now_t: time) -> date:
    include_today = today in trading and now_t >= market.BREADTH_READY
    candidates = [d for d in trading if d < today or (include_today and d == today)]
    return max(candidates)


def _fetch_one(factory, provider, day: date, today: date):
    """成功返回 (df, provider)，重新登录后 provider 是新的那个；失败返回原因字符串。"""
    attempts, relogins = 0, 0
    while True:
        try:
            df = provider.get_market_snapshot(day)
        except BaostockError as e:
            if e.is_session_error:
                if relogins >= SESSION_RETRIES:
                    raise SessionLost(f"会话失效，重新登录 {SESSION_RETRIES} 次仍失败（{e}）") from e
                relogins += 1
                provider.__exit__(None, None, None)
                provider = factory()
                provider.__enter__()
                continue
            if attempts < 1:
                attempts += 1
                continue
            return f"{e}"
        except SnapshotInvalid as e:
            if attempts < 1:
                attempts += 1
                continue
            return f"快照没通过校验（{e}）"
        if df.empty:
            if attempts < 1:
                attempts += 1
                continue
            return "当天的收盘数据还没发布" if day == today else "重试后仍为 0 行"
        return df, provider


def main() -> int:
    now = market.now()
    return run(BaostockProvider, MarketStore(MARKET_DIR), today=now.date(), now_t=now.time(),
               log=print)


if __name__ == "__main__":
    sys.exit(main())
