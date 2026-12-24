import json
import time as time_module
from datetime import date, datetime, time
from pathlib import Path

import pytest

from quant import market
from quant.market import live, sources
from quant.market.sources import FetchError

FIX = Path(__file__).resolve().parent / "fixtures" / "market"
CODES = [c for c, _ in market.INDEXES]
NOW = datetime(2026, 9, 24, 19, 30)
TRADE_DATE = date(2026, 9, 24)


def fixture_http(broken: set[str] = frozenset()):
    table = {
        "qt.gtimg.cn/q=": "tencent_quotes.bin", "hq.sinajs.cn": "sina_quotes.bin",
        "getTopicZDFenBu": "em_fenbu.bin", "getTopicZTPool": "em_ztpool.bin",
        "getTopicZBPool": "em_zbpool.bin", "newfqkline": None,
    }

    def get(url, headers=None):
        for frag in broken:
            if frag in url:
                raise FetchError(f"broken {frag}")
        if "minute/query?code=" in url:
            code = url.rsplit("=", 1)[1]
            return (FIX / f"tencent_minute_{code}.bin").read_bytes()
        if "newfqkline" in url:
            code = url.split("param=")[1].split(",")[0]
            return (FIX / f"tencent_kline_{code}.bin").read_bytes()
        for frag, name in table.items():
            if frag in url and name:
                return (FIX / name).read_bytes()
        raise AssertionError(f"没有这个 URL 的夹具: {url}")
    return get


def _drop_tencent_line(raw: bytes, key: str) -> bytes:
    text = raw.decode("gbk", errors="replace")
    lines = [seg for seg in text.split(";") if f'v_{key}=' not in seg]
    return ";".join(lines).encode("gbk")


def _zt_pool_bytes(tc: int) -> bytes:
    pool = [{"lbc": 1} for _ in range(tc)]
    return json.dumps({"rc": 0, "data": {"tc": tc, "pool": pool}}).encode("utf-8")


def test_full_round_uses_primary_sources():
    store = live.LiveStore()
    snap = live.fetch_round(fixture_http(), NOW, calendar_hint=None, store=store,
                            allow_cross_day=True)
    assert snap.quotes.source == "tencent" and not snap.quotes.fallback
    assert snap.trade_date == snap.minutes["sh000001"].trade_date
    assert snap.breadth.source == "eastmoney" and snap.breadth.scope == sources.SCOPE_EM
    assert snap.thermo.value.limit_up == snap.breadth.value.buckets[11]
    assert snap.thermo.value.zt_tc >= 0 and snap.thermo.trade_date == snap.trade_date
    assert snap.errors == []


def test_tencent_down_falls_back_to_sina_for_quotes_only():
    snap = live.fetch_round(fixture_http({"qt.gtimg.cn/q="}), NOW, None, live.LiveStore(), True)
    assert snap.quotes.source == "sina" and not snap.quotes.fallback
    assert snap.breadth.source == "eastmoney"


def test_sina_fallback_is_refused_when_a_name_does_not_match():
    def get(url, headers=None):
        if "qt.gtimg.cn/q=" in url:
            raise FetchError("down")
        raw = fixture_http()(url, headers)
        if "hq.sinajs.cn" in url:
            raw = raw.decode("gb18030").replace("上证指数", "深证成指", 1).encode("gb18030")
        return raw
    snap = live.fetch_round(get, NOW, None, live.LiveStore(), True)
    assert snap.quotes is None and any("名称" in e for e in snap.errors)


def test_eastmoney_fenbu_down_falls_back_to_tencent_breadth_and_kills_thermo():
    store = live.LiveStore()
    snap = live.fetch_round(fixture_http({"getTopicZDFenBu"}), NOW, None, store, True)
    assert snap.breadth.source == "tencent" and snap.breadth.scope == sources.SCOPE_TENCENT
    assert snap.thermo is None or snap.thermo.fallback


def test_everything_down_uses_last_good_with_its_own_stamp():
    store = live.LiveStore()
    good = live.fetch_round(fixture_http(), NOW, None, store, True)
    bad = live.fetch_round(fixture_http({"gtimg", "sinajs", "eastmoney"}),
                           NOW.replace(hour=20), None, store, allow_cross_day=True)
    assert bad.quotes.fallback and bad.quotes.value == good.quotes.value
    assert bad.quotes.ts == good.quotes.ts and bad.quotes.trade_date == good.trade_date
    assert bad.thermo.fallback and bad.thermo.value == good.thermo.value


def test_cross_day_last_good_is_refused_in_trading_hours():
    store = live.LiveStore()
    live.fetch_round(fixture_http(), NOW, None, store, True)
    tomorrow = datetime(2026, 9, 25, 10, 0)
    bad = live.fetch_round(fixture_http({"gtimg", "sinajs", "eastmoney"}), tomorrow, None,
                           store, allow_cross_day=False)
    assert bad.quotes is None and bad.breadth is None and bad.thermo is None


def test_pools_are_skipped_without_a_trade_date():
    calls = []

    def get(url, headers=None):
        calls.append(url)
        if "minute/query" in url:
            raise FetchError("no minutes")
        return fixture_http()(url, headers)
    snap = live.fetch_round(get, NOW, calendar_hint=None, store=live.LiveStore(),
                            allow_cross_day=True)
    assert not any("Pool" in u for u in calls), "不知道交易日就不请求池子"
    assert snap.trade_date is None and snap.thermo is None
    assert snap.breadth is None, "分布拿不到日期 → 本轮按失败处理，不许贴行情的日期"


def test_calendar_hint_supplies_the_trade_date_when_minutes_fail():
    def get(url, headers=None):
        if "minute/query" in url:
            raise FetchError("no minutes")
        return fixture_http()(url, headers)
    hint = date(2026, 9, 24)
    snap = live.fetch_round(get, NOW, calendar_hint=hint, store=live.LiveStore(), allow_cross_day=True)
    assert snap.trade_date == hint and snap.thermo is not None


def test_date_reconciliation_rejects_a_stale_distribution():
    def get(url, headers=None):
        if "Pool" in url:
            # 今天的池子已清零，分布还是昨天的。
            return b'{"rc":0,"data":{"tc":0,"pool":[],"qdate":"20260925"}}'
        return fixture_http()(url, headers)
    snap = live.fetch_round(get, NOW, None, live.LiveStore(), True)
    assert snap.breadth is None and snap.thermo is None
    assert any("对不上" in e for e in snap.errors)


def test_store_reset_forgets_everything():
    store = live.LiveStore()
    live.fetch_round(fixture_http(), NOW, None, store, True)
    store.reset()
    assert store.get("quotes") is None and store.last_trade_date is None


def test_tencent_breadth_failure_does_not_discard_valid_quotes():
    def get(url, headers=None):
        raw = fixture_http()(url, headers)
        if "qt.gtimg.cn/q=" in url:
            raw = _drop_tencent_line(raw, "bkqtRank_A_sh")
        return raw
    snap = live.fetch_round(get, NOW, None, live.LiveStore(), True)
    assert snap.quotes.source == "tencent" and not snap.quotes.fallback
    assert snap.breadth.source == "eastmoney" and snap.breadth.scope == sources.SCOPE_EM
    assert any("腾讯家数" in e for e in snap.errors)


def test_tencent_breadth_and_distribution_both_broken_gives_no_breadth_but_quotes_still_ok():
    def get(url, headers=None):
        if "getTopicZDFenBu" in url:
            raise FetchError("em down")
        raw = fixture_http()(url, headers)
        if "qt.gtimg.cn/q=" in url:
            raw = _drop_tencent_line(raw, "bkqtRank_A_sh")
        return raw
    snap = live.fetch_round(get, NOW, None, live.LiveStore(), True)
    assert snap.quotes.source == "tencent" and not snap.quotes.fallback
    assert snap.breadth is None
    assert any("腾讯家数" in e for e in snap.errors)


def test_round_deadline_is_shared_across_both_phases(monkeypatch):
    # 第 1 段用掉 0.7 秒，第 2 段只剩保底的 0.5 秒（MIN_PHASE2_BUDGET_S），0.7 秒的请求必然超时。
    monkeypatch.setattr(live, "ROUND_DEADLINE_S", 0.9)

    def slow_get(url, headers=None):
        time_module.sleep(0.7)
        return fixture_http()(url, headers)

    t0 = time_module.monotonic()
    snap = live.fetch_round(slow_get, NOW, calendar_hint=None, store=live.LiveStore(),
                            allow_cross_day=True)
    elapsed = time_module.monotonic() - t0
    assert elapsed < 1.5, f"整轮花了 {elapsed:.2f} 秒，超过安全上限"
    assert any("超过整轮时限" in e for e in snap.errors)


def test_full_round_pins_exact_fixture_values():
    store = live.LiveStore()
    snap = live.fetch_round(fixture_http(), NOW, None, store, True)
    assert snap.thermo.value == live.Thermo(limit_up=52, limit_down=13, zt_tc=52, zb_tc=10, max_lbc=5)
    assert snap.breadth.value.buckets[11] == 52
    assert snap.quotes.value["sh000001"].price == pytest.approx(3888.37)
    assert snap.source_ok is True
    assert snap.sh_status == "close"
    assert snap.breadth.ts == snap.quotes.ts
    assert snap.thermo.ts == snap.quotes.ts
    assert snap.quotes.ts != NOW


def test_reconciliation_tolerance_boundary_at_5_and_6():
    def make_get(zt_tc):
        def get(url, headers=None):
            if "getTopicZTPool" in url:
                return _zt_pool_bytes(zt_tc)
            return fixture_http()(url, headers)
        return get

    # 夹具里分布的 +11 档是 52，容差是 5 只：58 差 6，57 差 5。
    rejected = live.fetch_round(make_get(58), NOW, None, live.LiveStore(), True)
    assert rejected.breadth is None and rejected.thermo is None
    assert any("对不上" in e for e in rejected.errors)

    accepted = live.fetch_round(make_get(57), NOW, None, live.LiveStore(), True)
    assert accepted.breadth is not None and accepted.thermo is not None
    assert accepted.thermo.value.zt_tc == 57


def test_calendar_hint_beats_stores_last_trade_date_for_pool_requests():
    store = live.LiveStore()
    live.fetch_round(fixture_http(), NOW, None, store, True)
    assert store.last_trade_date == TRADE_DATE

    hint = date(2026, 9, 20)
    calls = []

    def get(url, headers=None):
        calls.append(url)
        if "minute/query" in url:
            raise FetchError("no minutes")
        return fixture_http()(url, headers)

    snap = live.fetch_round(get, NOW, calendar_hint=hint, store=store, allow_cross_day=True)
    assert snap.trade_date == hint
    pool_urls = [u for u in calls if "Pool" in u]
    assert pool_urls and all(f"date={hint:%Y%m%d}" in u for u in pool_urls)
    assert not any(f"date={TRADE_DATE:%Y%m%d}" in u for u in pool_urls)


def test_inconsistent_minute_dates_clears_minutes_and_marks_source_not_ok():
    def get(url, headers=None):
        raw = fixture_http()(url, headers)
        if "minute/query?code=sh000001" in url:
            doc = json.loads(raw)
            doc["data"]["sh000001"]["data"]["date"] = "20260923"
            raw = json.dumps(doc).encode("utf-8")
        return raw
    snap = live.fetch_round(get, NOW, None, live.LiveStore(), True)
    assert snap.minutes == {}
    assert snap.source_ok is False
    assert any("不一致" in e for e in snap.errors)


def test_store_last_trade_date_written_only_after_a_successful_round():
    store = live.LiveStore()
    assert store.last_trade_date is None
    live.fetch_round(fixture_http(), NOW, None, store, True)
    assert store.last_trade_date == TRADE_DATE


def _block(trade_date: date, fallback: bool) -> live.Block:
    return live.Block("v", "tencent", "", datetime.combine(trade_date, time(15, 0)), trade_date,
                      fallback=fallback)


def test_without_cross_day_drops_only_fallback_blocks_from_another_day():
    today, yesterday = date(2026, 9, 25), TRADE_DATE
    snap = live.LiveSnapshot(fetched_at=datetime.combine(today, time(10, 0)), trade_date=today,
                             source_ok=True, sh_status=None,
                             quotes=_block(yesterday, fallback=True),
                             breadth=_block(today, fallback=True),
                             thermo=_block(yesterday, fallback=False))
    out = live.without_cross_day(snap, today)
    assert out.quotes is None
    assert out.breadth == snap.breadth
    assert out.thermo == snap.thermo
    assert (out.fetched_at, out.trade_date, out.source_ok) == (snap.fetched_at, today, True)


def test_without_cross_day_does_not_mutate_the_original():
    today = date(2026, 9, 25)
    old = _block(TRADE_DATE, fallback=True)
    snap = live.LiveSnapshot(fetched_at=datetime.combine(today, time(10, 0)), trade_date=today,
                             source_ok=True, sh_status=None, quotes=old, breadth=old, thermo=old)
    out = live.without_cross_day(snap, today)
    assert out is not snap
    assert (out.quotes, out.breadth, out.thermo) == (None, None, None)
    assert (snap.quotes, snap.breadth, snap.thermo) == (old, old, old)


def test_without_cross_day_leaves_missing_blocks_missing():
    today = date(2026, 9, 25)
    snap = live.LiveSnapshot(fetched_at=datetime.combine(today, time(10, 0)), trade_date=None,
                             source_ok=False, sh_status=None)
    out = live.without_cross_day(snap, today)
    assert (out.quotes, out.breadth, out.thermo) == (None, None, None)
