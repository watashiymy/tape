from datetime import date

import pytest

from quant.data.baostock_provider import BaostockProvider

pytestmark = pytest.mark.network


def test_fetch_real_bars_and_calendar():
    with BaostockProvider() as p:
        df = p.get_daily_bars("600519", date(2024, 1, 1), date(2024, 1, 31))
        assert len(df) > 15
        assert {"open", "close", "adj_factor", "trade_status"} <= set(df.columns)
        assert (df["close"] > 0).all()
        cal = p.get_trade_calendar(date(2024, 1, 1), date(2024, 1, 31))
        assert len(cal) == len(df)  # 600519 这个月没有停牌
        idx = p.get_index_daily("000300", date(2024, 1, 1), date(2024, 1, 31))
        assert len(idx) == len(cal)


def test_large_range_crosses_pagination_boundary():
    with BaostockProvider() as p:
        # baostock 每页 2000 行，区间要超过一页才会翻页。
        df = p.get_daily_bars("600519", date(2016, 1, 1), date(2026, 8, 14))
        assert len(df) > 2000, f"区间太小测不到翻页分支（{len(df)} 行）"
        assert df.index.is_monotonic_increasing
        assert not df.index.has_duplicates
        assert df["adj_factor"].notna().all()
        cal = p.get_trade_calendar(date(2016, 1, 1), date(2026, 8, 14))
        assert len(cal) > 2000


def test_get_all_symbols_mainboard_universe():
    with BaostockProvider() as p:
        df = p.get_all_symbols(date(2026, 8, 21))
    assert len(df) > 1000
    assert list(df.columns) == ["symbol", "name"]
    assert df["symbol"].str.match(r"^(60|00)\d{4}$").all()
    assert not df["name"].str.contains("ST").any()
    assert df["symbol"].is_unique
