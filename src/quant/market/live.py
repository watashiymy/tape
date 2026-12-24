from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any

from quant import market
from quant.market import sources
from quant.market.sources import HttpGet, Result

ROUND_DEADLINE_S = 6.0  # 整轮时限，两段共用，不是每段各 6 秒
MIN_PHASE2_BUDGET_S = 0.5
RECONCILE_TOLERANCE = 5  # 涨停池和涨跌分布是两次请求，不是同一瞬间，允许差几只
HTTP_GET: HttpGet = sources.default_http_get


@dataclass(frozen=True)
class Block:
    value: Any
    source: str
    scope: str
    ts: datetime | None  # 数据源自己带的时刻，不是取数时刻
    trade_date: date | None
    fallback: bool = False


@dataclass(frozen=True)
class Thermo:
    limit_up: int
    limit_down: int
    zt_tc: int  # 涨停池家数，只用来算炸板率和对账
    zb_tc: int  # 炸板池家数
    max_lbc: int | None  # 最高连板数


@dataclass
class LiveSnapshot:
    fetched_at: datetime
    trade_date: date | None
    source_ok: bool  # 至少有一只指数的分时取到了
    sh_status: str | None
    minutes: dict[str, sources.Minute] = field(default_factory=dict)
    quotes: Block | None = None
    breadth: Block | None = None
    thermo: Block | None = None
    errors: list[str] = field(default_factory=list)


class LiveStore:
    def __init__(self) -> None:
        self._blocks: dict[str, Block] = {}
        self.last_trade_date: date | None = None

    def put(self, key: str, block: Block) -> None:
        self._blocks[key] = block

    def get(self, key: str) -> Block | None:
        return self._blocks.get(key)

    def reset(self) -> None:
        self._blocks.clear()
        self.last_trade_date = None


STORE = LiveStore()


def _run_all(jobs: dict[str, Any], timeout: float) -> dict[str, Result]:
    out: dict[str, Result] = {}
    # 不用 with：退出时会等超时的任务跑完，时限就没用了。
    pool = ThreadPoolExecutor(max_workers=max(1, len(jobs)))
    try:
        futs = {pool.submit(fn): key for key, fn in jobs.items()}
        done, not_done = wait(futs, timeout=timeout)
        for f in done:
            out[futs[f]] = f.result()
        for f in not_done:
            out[futs[f]] = Result(value=None, error="超过整轮时限")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


def _parse(raw: bytes, parse: Any) -> Result:
    """不发请求，只借用 fetch() 把解析异常折成 Result 的那段逻辑。"""
    return sources.fetch(lambda _url, _headers=None: raw, "", parse)


def _pick(current: Block | None, key: str, store: LiveStore, snap: LiveSnapshot,
          allow_cross_day: bool) -> Block | None:
    if current is not None:
        store.put(key, current)
        return current
    last = store.get(key)
    if last is None:
        return None
    # 交易时段不显示跨交易日的旧值。要和今天比，不能和 snap.trade_date 比：
    # 分时全失败时它是从 store 抄来的旧日期，永远相等。
    if not allow_cross_day and last.trade_date != snap.fetched_at.date():
        return None
    return Block(last.value, last.source, last.scope, last.ts, last.trade_date, fallback=True)


def without_cross_day(snap: LiveSnapshot, today: date) -> LiveSnapshot:
    """去掉跨交易日的兜底数据：本轮按「允许跨日」取，重判后却进入了不允许跨日的时段时用。"""
    def keep(block: Block | None) -> Block | None:
        if block is not None and block.fallback and block.trade_date != today:
            return None
        return block
    return replace(snap, quotes=keep(snap.quotes), breadth=keep(snap.breadth), thermo=keep(snap.thermo))


def fetch_round(http_get: HttpGet, now: datetime, calendar_hint: date | None,
                store: LiveStore, allow_cross_day: bool) -> LiveSnapshot:
    t0 = time.monotonic()
    codes = [c for c, _ in market.INDEXES]
    snap = LiveSnapshot(fetched_at=now, trade_date=None, source_ok=False, sh_status=None)

    # 腾讯只取原始字节，行情和家数在下面分开解析：一份校验失败不连累另一份。
    jobs = {
        "tencent": lambda: sources.fetch(http_get, sources.tencent_quote_url(codes), lambda raw: raw),
        "fenbu": lambda: sources.fetch(http_get, sources.em_fenbu_url(), sources.parse_em_fenbu),
    }
    for code in codes:
        jobs[f"min:{code}"] = (lambda c=code: sources.fetch(
            http_get, sources.tencent_minute_url(c), lambda raw: sources.parse_tencent_minute(raw, c)))
    # 新浪和主源同时发出，主源失败才采用；日期要等拿到交易日之后再校验。
    jobs["sina_raw"] = lambda: sources.fetch(http_get, sources.sina_quote_url(codes),
                                             lambda raw: raw, headers=sources.SINA_HEADERS)
    res = _run_all(jobs, ROUND_DEADLINE_S)

    dates = set()
    for code in codes:
        r = res[f"min:{code}"]
        if r.ok:
            snap.minutes[code] = r.value
            dates.add(r.value.trade_date)
        else:
            snap.errors.append(f"分时 {code}: {r.error}")
    if len(dates) > 1:
        snap.errors.append(f"分时交易日期不一致: {sorted(dates)}")
        snap.minutes.clear()
        dates.clear()
    snap.source_ok = bool(dates)
    if dates:
        snap.trade_date = dates.pop()
        store.last_trade_date = snap.trade_date
        sh = snap.minutes.get("sh000001")
        snap.sh_status = sh.sh_status if sh else None
    else:
        snap.trade_date = calendar_hint or store.last_trade_date

    quotes_block = None
    tencent_breadth = None
    if res["tencent"].ok:
        raw = res["tencent"].value
        quotes_res = _parse(raw, lambda r: sources.parse_tencent_quotes(r, codes))
        breadth_res = _parse(raw, sources.parse_tencent_breadth)
        if quotes_res.ok:
            quotes = quotes_res.value
            quotes_block = Block(quotes, "tencent", "", quotes["sh000001"].ts, snap.trade_date)
        else:
            snap.errors.append(f"腾讯行情: {quotes_res.error}")
        if breadth_res.ok:
            tencent_breadth = breadth_res.value
        else:
            snap.errors.append(f"腾讯家数: {breadth_res.error}")
    else:
        snap.errors.append(f"腾讯行情: {res['tencent'].error}")

    if quotes_block is None:
        if res["sina_raw"].ok:
            try:
                quotes = sources.parse_sina_quotes(res["sina_raw"].value, codes, snap.trade_date,
                                                   names=dict(market.INDEXES))
                quotes_block = Block(quotes, "sina", "", quotes["sh000001"].ts, snap.trade_date)
            except sources.ParseError as e:
                snap.errors.append(f"新浪行情: {e}")
        else:
            snap.errors.append(f"新浪行情: {res['sina_raw'].error}")
    snap.quotes = _pick(quotes_block, "quotes", store, snap, allow_cross_day)

    zt = zb = None
    if snap.trade_date is not None:
        phase2_budget = max(MIN_PHASE2_BUDGET_S, ROUND_DEADLINE_S - (time.monotonic() - t0))
        pools = _run_all({
            "zt": lambda: sources.fetch(http_get, sources.em_pool_url("zt", snap.trade_date),
                                        lambda raw: sources.parse_em_pool(raw, "zt", snap.trade_date)),
            "zb": lambda: sources.fetch(http_get, sources.em_pool_url("zb", snap.trade_date),
                                        lambda raw: sources.parse_em_pool(raw, "zb", snap.trade_date)),
        }, phase2_budget)
        zt, zb = pools["zt"].value, pools["zb"].value
        for k in ("zt", "zb"):
            if not pools[k].ok:
                snap.errors.append(f"东财池子 {k}: {pools[k].error}")

    breadth_block = thermo_block = None
    dist = res["fenbu"].value if res["fenbu"].ok else None
    if dist is None:
        snap.errors.append(f"东财分布: {res['fenbu'].error}")
    if dist is not None and zt is not None and zb is not None:
        bucket11 = dist.buckets[11]
        if (zt.tc == 0 and bucket11 > 0) or abs(zt.tc - bucket11) > RECONCILE_TOLERANCE:
            snap.errors.append(f"分布与池子的日期对不上：涨停池 {zt.tc} vs 分布 +11 档 {bucket11}")
        else:
            stamp = quotes_block.ts if quotes_block else now
            breadth_block = Block(dist, "eastmoney", dist.scope, stamp, snap.trade_date)
            thermo_block = Block(Thermo(limit_up=bucket11, limit_down=dist.buckets[-11],
                                        zt_tc=zt.tc, zb_tc=zb.tc, max_lbc=zt.max_lbc),
                                 "eastmoney", dist.scope, stamp, snap.trade_date)
    if breadth_block is None and dist is None and tencent_breadth is not None:
        breadth_block = Block(tencent_breadth, "tencent", tencent_breadth.scope,
                              quotes_block.ts if quotes_block else now, snap.trade_date)
    snap.breadth = _pick(breadth_block, "breadth", store, snap, allow_cross_day)
    snap.thermo = _pick(thermo_block, "thermo", store, snap, allow_cross_day)
    return snap
