from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
import requests

from quant.data.cache import BarCache
from quant.research import markets, sources
from quant.research.markets import Asset, MarketStore, parse_csv

CN = Asset("CN", "600519", "stock")
HK = Asset("HK", "00700", "stock")
US = Asset("US", "AAPL", "stock")
ETF = Asset("US", "SPY", "etf")
BTC = Asset("CRYPTO", "BTC-USD", "crypto")

HEADER = b"date,open,high,low,close,volume\n"
D1 = b"2024-08-01,10,12,9,11,200\n"
D2 = b"2024-08-02,11,13,10,12,100\n"
D3 = b"2024-08-05,12,14,11,13,50\n"


@pytest.mark.parametrize(("market", "kind", "symbol", "provider", "currency"), [
    ("CN", "stock", "600519", "600519.SS", "CNY"),
    ("CN", "etf", "159915", "159915.SZ", "CNY"),
    ("CN", "etf", "510300", "510300.SS", "CNY"),
    ("HK", "stock", "700", "0700.HK", "HKD"),
    ("HK", "etf", "02800", "2800.HK", "HKD"),
    ("US", "stock", "brk.b", "BRK-B", "USD"),
    ("US", "etf", "spy", "SPY", "USD"),
    ("CRYPTO", "crypto", "btc", "BTC-USD", "USD"),
])
def test_asset(market, kind, symbol, provider, currency):
    asset = Asset(market=market, kind=kind, symbol=symbol)
    assert Asset.from_key(asset.key) == asset
    assert sources.yahoo_symbol(asset) == provider
    assert asset.currency == currency


@pytest.mark.parametrize("key", [
    "US:stock:../../env", "US:stock:AAPL?name", "CN:etf:519", "CN:stock:１２３４５６",
    "HK:stock:", "HK:stock:1/2", "CRYPTO:stock:BTC", "US:crypto:ETH-USD", "GB:etf:SPY",
    "CRYPTO:crypto:ETH-EUR",
])
def test_reject_unsafe_or_incompatible_codes(key):
    with pytest.raises(ValueError):
        Asset.from_key(key)


def test_local_cutoff_handles_dst_and_continuous_markets():
    asof = datetime(2024, 7, 8, 7, 45, tzinfo=UTC)
    assert CN.closed_through(asof) == date(2024, 7, 8)
    assert HK.closed_through(asof) == date(2024, 7, 7)
    assert BTC.closed_through(asof) == date(2024, 7, 7)
    summer = datetime(2024, 7, 8, 20, 31, tzinfo=UTC)
    assert US.closed_through(summer) == date(2024, 7, 8)
    assert US.closed_through(summer.replace(month=1)) == date(2024, 1, 7)


def test_demo_is_reproducible_and_never_stored_as_local(tmp_path):
    store = MarketStore(tmp_path)
    assets = store.assets(True)
    assert {a.market for a in assets} == set(markets.MARKETS)
    for market in markets.MARKETS:
        kinds = ["crypto"] if market == "CRYPTO" else ["stock", "etf"]
        for kind in kinds:
            assert sum((a.market, a.kind) == (market, kind) for a in assets) >= 5
    daily = store.load(BTC, True)
    assert daily.index.day_of_week.max() == 6
    assert store.load(CN, True).index.day_of_week.max() == 4
    pd.testing.assert_frame_equal(daily, MarketStore(tmp_path).load(BTC, True))
    daily.iloc[0, 0] = -1
    assert store.load(BTC, True).iloc[0, 0] > 0
    with pytest.raises(ValueError, match="演示"):
        store.import_csv(BTC, daily.assign(synthetic=True).to_csv().encode())
    assert store.assets(False) == []
    assert not list(tmp_path.iterdir())


def test_csv_sort_adjust_and_align_weekends():
    data = (b"Date,Open,High,Low,Close,Volume,Adj Close\n"
            b"2024-08-03,12,14,8,12,10,12\n2024-08-02,10,12,9,11,200,5.5\n")
    with pytest.raises(ValueError, match="周末"):
        parse_csv(US, data)
    frame = parse_csv(BTC, data)
    assert frame.index.is_monotonic_increasing and frame.index.tz is None
    assert list(frame["adj_factor"]) == [0.5, 1.]
    assert list(frame["amount"]) == [2200, 120]


def test_optional_fields_may_be_blank_in_template():
    payload = b"date,open,high,low,close,volume,amount,adj_factor\n" + D1.rstrip() + b",,\n"
    frame = parse_csv(US, payload)
    assert frame.iloc[0]["amount"] == 2200
    assert frame.iloc[0]["adj_factor"] == 1
    with pytest.raises(ValueError, match="币种"):
        parse_csv(HK, b"currency," + HEADER + b"USD," + D1)


@pytest.mark.parametrize("payload", [
    b"", b"abc", HEADER, HEADER + D1 * 2, HEADER + b"2024-08-02,10,20,2,30,400\n",
    HEADER + D1.replace(b"200", b"0"), HEADER + D1.replace(b"11", b"inf"),
    HEADER + D1.replace(b"2024", b"2124"), HEADER + b"2024-13-31,10,12,9,11,201\n",
    HEADER + D1.replace(b"200", b"-10"), HEADER + D1.replace(b"200", b"0.001,1"),
    b"symbol,date,open,high,low,close,volume\nMSFT," + D1,
    b"date,open,high,low,close,volume,volume\n" + D1,
])
def test_invalid_upload_leaves_good_file_untouched(tmp_path, payload):
    store = MarketStore(tmp_path)
    before = store.import_csv(US, HEADER + D1)
    with pytest.raises(ValueError):
        store.import_csv(US, payload)
    pd.testing.assert_frame_equal(before, store.load(US, False))


def test_csv_merge_and_replacement(tmp_path, monkeypatch):
    store = MarketStore(tmp_path)
    store.import_csv(HK, HEADER + D1 + D2)
    history = store.import_csv(HK, HEADER + D3 + D2.replace(b"100", b"350"))
    assert store.source(HK, False) == "CSV"
    assert list(history["volume"]) == [200, 350, 50]
    assert store.managed_assets() == [HK]

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(markets.pq, "write_table", fail)
    with pytest.raises(OSError):
        store.import_csv(HK, HEADER + D2)
    pd.testing.assert_frame_equal(history, store.load(HK, False))
    assert not list(tmp_path.rglob("*.tmp"))


def test_csv_adjustment_revision_requires_complete_history(tmp_path):
    store = MarketStore(tmp_path)
    old = store.import_csv(US, HEADER + D1 + D2)
    rebased = b"date,open,high,low,close,volume,adj_factor\n2024-08-01,10,12,9,11,200,0.5\n"
    with pytest.raises(ValueError, match="完整历史"):
        store.import_csv(US, rebased)
    pd.testing.assert_frame_equal(store.load(US, False), old)
    new = store.import_csv(US, rebased + D2.rstrip() + b",1\n")
    assert new.iloc[0]["adj_high"] == 6


def test_legacy_baostock_cache_is_read_only(tmp_path):
    old = parse_csv(CN, HEADER + D1 + D2)
    old["trade_status"] = [1, 0]
    store = MarketStore(tmp_path)
    cache = BarCache(tmp_path / "data/cache")
    cache.save(CN.symbol, old)
    assert store.assets(False) == [CN]
    assert not store.managed_assets()
    assert store.source(CN, False) == "baostock"
    assert len(store.load(CN, False)) == 1
    store.import_csv(CN, HEADER + D3)
    assert store.assets(False) == [CN]
    assert store.source(CN, False) == "CSV"
    pd.testing.assert_frame_equal(cache.load(CN.symbol), old)


def _reply(asset: Asset, dates: list[str], factor: float = 1.) -> dict:
    stamps = [int(datetime.fromisoformat(day).replace(
        hour=9, minute=30, tzinfo=ZoneInfo(asset.zone)).timestamp()) for day in dates]
    quote = {k: [v] * len(stamps)
             for k, v in dict(open=10, high=12, low=9, close=11, volume=20).items()}
    return {"chart": {"result": [{
        "meta": {"symbol": sources.yahoo_symbol(asset), "currency": asset.currency,
                 "instrumentType": {"stock": "EQUITY", "etf": "ETF", "crypto": "CRYPTOCURRENCY"}[asset.kind]},
        "timestamp": stamps,
        "indicators": {"quote": [quote], "adjclose": [{"adjclose": [11 * factor] * len(stamps)}]},
    }]}}


def _mock(monkeypatch, replies):
    calls = []

    def get(url, **kwargs):
        calls.append(kwargs["params"])
        data = replies.pop(0)
        if isinstance(data, Exception):
            raise data
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)

    monkeypatch.setattr(requests, "get", get)
    return calls


@pytest.mark.parametrize("asset", [CN, HK, US, ETF, BTC])
def test_online_dates_and_overlap_update(tmp_path, monkeypatch, asset):
    store = MarketStore(tmp_path)
    days = ["2024-08-01", "2024-08-02", "2024-08-05"]
    calls = _mock(monkeypatch, [_reply(asset, days[:2]), _reply(asset, days[1:])])
    store.refresh(asset)
    later = store.refresh(asset)
    assert calls[1]["period1"] > calls[0]["period1"]
    assert later.index.strftime("%Y-%m-%d").tolist() == days
    assert store.source(asset, False) == "Yahoo Finance"
    with pytest.raises(ValueError, match="其他来源"):
        store.import_csv(asset, HEADER + D1)


def test_yahoo_revisions_and_failures_never_splice_old_adjustments(tmp_path, monkeypatch):
    store = MarketStore(tmp_path)
    days = ["2024-08-01", "2024-08-02", "2024-08-05"]
    later = _reply(US, days[1:], 0.5)
    _mock(monkeypatch, [_reply(US, days[:2]), later, later,
                        requests.Timeout(), {}, _reply(HK, days), later, _reply(US, days, 0.5)])
    original = store.refresh(US)
    for message in ("不完整", "网络", "完整", "不符"):
        with pytest.raises(ValueError, match=message):
            store.refresh(US)
        pd.testing.assert_frame_equal(store.load(US, False), original)
    assert store.refresh(US)["adj_close"].tolist() == [5.5] * 3
