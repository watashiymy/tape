import pandas as pd
import pytest
from datetime import date, timedelta

from quant.data.cache import BarCache
from quant.data.provider import DataProvider
from quant.data.service import DataService, OVERLAP_DAYS
from tests.conftest import make_bars


def _row(d, px):
    return dict(date=d, open=px, high=px * 1.01, low=px * 0.99, close=px,
                volume=1000, amount=px * 1000)


ALL_DAYS = [d.date() for d in pd.bdate_range("2024-01-01", "2024-01-31")]


class FakeProvider(DataProvider):
    def __init__(self):
        self.calls: list[tuple] = []
        self.data = make_bars([_row(str(d), 10.0 + i) for i, d in enumerate(ALL_DAYS)])

    def get_daily_bars(self, symbol, start, end):
        self.calls.append((symbol, start, end))
        mask = (self.data.index.date >= start) & (self.data.index.date <= end)
        return self.data[mask]

    def get_index_daily(self, index_code, start, end):
        raise NotImplementedError

    def get_trade_calendar(self, start, end):
        return [d for d in ALL_DAYS if start <= d <= end]

    def get_all_symbols(self, as_of):
        raise NotImplementedError


def test_first_fetch_pulls_full_range_and_caches(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    df, _ = svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    assert len(df) == len(ALL_DAYS)
    assert provider.calls[0] == ("600519", date(2024, 1, 1), date(2024, 1, 31))
    assert cache.load("600519") is not None


def test_second_fetch_is_incremental_with_overlap(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 20))
    svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    cached_max = date(2024, 1, 19)  # 1 月 20 日是周六
    assert provider.calls[1][1] == cached_max - timedelta(days=OVERLAP_DAYS)
    assert provider.calls[1][1] > date(2024, 1, 1)


def test_incremental_still_works_when_start_is_a_holiday(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    # 起点故意取非交易日：首根 K 线永远晚于它，拿首根 K 线判断有没有缺口会一直当成有。
    holiday_start = date(2023, 12, 31)
    svc.get_bars("600519", holiday_start, date(2024, 1, 31))
    df, _ = svc.get_bars("600519", holiday_start, date(2024, 1, 31))
    cached_max = ALL_DAYS[-1]
    assert provider.calls[1][1] == cached_max - timedelta(days=OVERLAP_DAYS)
    assert len(df) == len(ALL_DAYS)


def test_legacy_cache_without_meta_self_heals_after_one_full_fetch(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    holiday_start = date(2023, 12, 31)
    svc.get_bars("600519", holiday_start, date(2024, 1, 31))
    cache._meta_path("600519").unlink()
    svc.get_bars("600519", holiday_start, date(2024, 1, 31))
    assert provider.calls[1][1] == holiday_start
    svc.get_bars("600519", holiday_start, date(2024, 1, 31))
    assert provider.calls[2][1] == ALL_DAYS[-1] - timedelta(days=OVERLAP_DAYS)


def test_head_backfill_then_next_run_is_incremental(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    holiday_start = date(2023, 12, 31)
    svc.get_bars("600519", date(2024, 1, 22), date(2024, 1, 31))
    svc.get_bars("600519", holiday_start, date(2024, 1, 31))
    svc.get_bars("600519", holiday_start, date(2024, 1, 31))
    assert provider.calls[1][1] == holiday_start
    assert provider.calls[2][1] == ALL_DAYS[-1] - timedelta(days=OVERLAP_DAYS)
    assert cache.load_meta("600519")["covered_start"] == "2023-12-31"


def test_refresh_resets_covered_start_to_the_new_request(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    svc.get_bars("600519", date(2024, 1, 22), date(2024, 1, 31), refresh=True)
    assert cache.load_meta("600519")["covered_start"] == "2024-01-22"
    df, _ = svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    assert provider.calls[2][1] == date(2024, 1, 1)
    assert len(df) == len(ALL_DAYS)


def test_overlap_refetch_corrects_stale_intraday_bar(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 19))

    dirty = cache.load("600519")
    dirty.loc[dirty.index.max(), "close"] = 999.0
    cache.save("600519", dirty)
    assert cache.load("600519")["close"].iloc[-1] == 999.0

    df, _ = svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    good = provider.data.loc[pd.Timestamp("2024-01-19"), "close"]
    assert df.loc[pd.Timestamp("2024-01-19"), "close"] == good


def test_refresh_with_empty_fetch_does_not_clobber_good_cache(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    original = cache.load("600519")
    original_meta = cache.load_meta("600519")

    provider.data = provider.data.iloc[0:0]
    with pytest.raises(ValueError, match="无可用数据"):
        svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31), refresh=True)

    after = cache.load("600519")
    assert after is not None and len(after) == len(original)
    assert after["close"].tolist() == original["close"].tolist()
    assert cache.load_meta("600519") == original_meta


def test_refresh_forces_full_fetch(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31), refresh=True)
    assert provider.calls[1][1] == date(2024, 1, 1)


def test_returned_range_is_clamped_to_request(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    df, _ = svc.get_bars("600519", date(2024, 1, 8), date(2024, 1, 10))
    assert df.index.min().date() >= date(2024, 1, 8)
    assert df.index.max().date() <= date(2024, 1, 10)


def test_earlier_start_backfills_cache_head(tmp_path):
    provider, cache = FakeProvider(), BarCache(tmp_path)
    svc = DataService(provider, cache)
    svc.get_bars("600519", date(2024, 1, 22), date(2024, 1, 31))
    df, _ = svc.get_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
    assert len(df) == len(ALL_DAYS)
    assert provider.calls[1][1] == date(2024, 1, 1)
