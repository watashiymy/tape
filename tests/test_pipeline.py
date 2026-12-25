from datetime import date

import pandas as pd
import pytest

from quant.data.pipeline import LastClose, last_close, prepare_bars
from tests.conftest import make_bars


def _row(d, px, **kw):
    base = dict(date=d, open=px, high=px * 1.01, low=px * 0.99, close=px,
                volume=1000, amount=px * 1000)
    base.update(kw)
    return base


def test_derives_adj_columns():
    raw = make_bars([_row("2024-01-02", 10.0, adj_factor=2.0)])
    df, _ = prepare_bars(raw)
    assert df.loc["2024-01-02", "adj_close"] == 20.0
    assert df.loc["2024-01-02", "adj_open"] == 20.0


def test_each_adj_column_scales_its_own_source():
    # 四个价格互不相同：有相等的话，用错了列也看不出来。
    raw = make_bars([dict(date="2024-01-02", open=10.0, high=12.0, low=9.0, close=11.0,
                          volume=1000, amount=11000, adj_factor=2.0)])
    df, _ = prepare_bars(raw)
    r = df.loc["2024-01-02"]
    assert (r["adj_open"], r["adj_high"], r["adj_low"], r["adj_close"]) == (20.0, 24.0, 18.0, 22.0)


def test_filters_suspended_rows():
    raw = make_bars([
        _row("2024-01-02", 10.0),
        _row("2024-01-03", 10.0, trade_status=0, volume=0),
        _row("2024-01-04", 11.0),
    ])
    df, _ = prepare_bars(raw)
    assert len(df) == 2
    assert "2024-01-03" not in df.index.strftime("%Y-%m-%d")


def test_dedup_and_warn():
    raw = make_bars([_row("2024-01-02", 10.0), _row("2024-01-02", 10.5)])
    df, warns = prepare_bars(raw)
    assert len(df) == 1
    assert any("重复" in w for w in warns)


def test_jump_warning_only_when_factor_unchanged():
    raw1 = make_bars([_row("2024-01-02", 10.0), _row("2024-01-03", 8.0)])
    _, warns1 = prepare_bars(raw1)
    assert any("跳变" in w for w in warns1)

    raw2 = make_bars([
        _row("2024-01-02", 10.0, adj_factor=1.0),
        _row("2024-01-03", 8.0, adj_factor=1.25),
    ])
    _, warns2 = prepare_bars(raw2)
    assert not any("跳变" in w for w in warns2)


def test_ohlc_sanity():
    bad = make_bars([_row("2024-01-02", 10.0, high=9.0, low=11.0)])
    df, warns = prepare_bars(bad)
    assert len(df) == 0
    assert any("OHLC" in w for w in warns)


def test_ohlc_sanity_catches_high_below_close():
    bad = make_bars([dict(date="2024-01-02", open=10.0, high=10.5, low=9.0, close=11.0,
                          volume=1000, amount=11000)])
    df, warns = prepare_bars(bad)
    assert len(df) == 0
    assert any("OHLC" in w for w in warns)


def test_ohlc_sanity_catches_low_above_open():
    bad = make_bars([dict(date="2024-01-02", open=9.5, high=11.0, low=9.8, close=10.0,
                          volume=1000, amount=10000)])
    df, warns = prepare_bars(bad)
    assert len(df) == 0
    assert any("OHLC" in w for w in warns)


@pytest.mark.parametrize("col", ["open", "high", "low", "close", "amount", "adj_factor"])
def test_nan_in_price_column_is_dropped_and_warns(col):
    raw = make_bars([_row("2024-01-02", 10.0), _row("2024-01-03", 10.0), _row("2024-01-04", 10.0)])
    raw.loc[pd.Timestamp("2024-01-03"), col] = float("nan")
    df, warns = prepare_bars(raw)
    assert list(df.index.strftime("%Y-%m-%d")) == ["2024-01-02", "2024-01-04"]
    assert not df[["adj_open", "adj_high", "adj_low", "adj_close"]].isna().any().any()
    assert any("缺失" in w for w in warns)


def test_nan_close_does_not_swallow_jump_warning():
    raw = make_bars([_row("2024-01-02", 10.0), _row("2024-01-03", 10.0),
                     _row("2024-01-04", 20.0), _row("2024-01-05", 20.0)])
    raw.loc[pd.Timestamp("2024-01-03"), "close"] = float("nan")
    _, warns = prepare_bars(raw)
    assert any("跳变" in w for w in warns)


def test_suspended_rows_removed_before_adj_and_warnings():
    # 停牌行故意带 is_st=1 和离谱的因子：要是没先剔除它，就会冒出 ST 告警。
    raw = make_bars([
        _row("2024-01-02", 10.0),
        _row("2024-01-03", 10.0, trade_status=0, volume=0, is_st=1, adj_factor=99.0),
        _row("2024-01-04", 10.0),
    ])
    df, warns = prepare_bars(raw)
    assert list(df.index.strftime("%Y-%m-%d")) == ["2024-01-02", "2024-01-04"]
    assert (df["adj_factor"] == 1.0).all()
    assert not any("ST" in w for w in warns)


def test_st_period_warns_but_keeps_rows():
    raw = make_bars([
        _row("2024-01-02", 10.0),
        _row("2024-01-03", 10.0, is_st=1),
        _row("2024-01-04", 10.0, is_st=1),
    ])
    df, warns = prepare_bars(raw)
    assert len(df) == 3
    assert any("ST" in w for w in warns)


def test_last_close_pairs_the_price_with_the_day_it_was_traded():
    raw = make_bars([_row("2026-09-01", 10.0), _row("2026-09-02", 11.0)])
    assert last_close(raw) == LastClose(11.0, date(2026, 9, 2), date(2026, 9, 2), pytest.approx(0.1))


def test_last_close_of_a_suspended_stock_keeps_both_dates():
    raw = make_bars([_row("2026-09-01", 10.0),
                     _row("2026-09-02", 10.0, trade_status=0, volume=0),
                     _row("2026-09-03", 10.0, trade_status=0, volume=0)])
    assert last_close(raw) == LastClose(10.0, date(2026, 9, 1), date(2026, 9, 3)), \
        "价格是停牌前那天的，行情却已经更新到今天"


def test_last_close_does_not_depend_on_the_row_order():
    raw = make_bars([_row("2026-09-01", 10.0), _row("2026-09-02", 11.0)]).iloc[::-1]
    assert last_close(raw).price == 11.0


def test_the_day_change_uses_adjusted_prices_so_an_ex_rights_day_is_not_a_crash():
    raw = make_bars([_row("2026-09-01", 20.0), _row("2026-09-02", 10.2, adj_factor=2.0)])
    assert last_close(raw).change == pytest.approx(0.02), "10 送 10 之后收 10.20，是涨 2%"


def test_the_day_change_skips_suspended_days():
    raw = make_bars([_row("2026-09-01", 10.0), _row("2026-09-02", 10.0, trade_status=0, volume=0),
                     _row("2026-09-03", 9.5), _row("2026-09-04", 9.5, trade_status=0, volume=0)])
    got = last_close(raw)
    assert (got.day, got.change) == (date(2026, 9, 3), pytest.approx(-0.05))


def test_the_day_change_is_unknown_when_it_cannot_be_worked_out():
    two = make_bars([_row("2026-09-01", 10.0), _row("2026-09-02", 11.0)])
    for raw in (two.iloc[:1], two.drop(columns="adj_factor")):
        assert last_close(raw).change is None and last_close(raw).price > 0


@pytest.mark.parametrize("raw", [None, pd.DataFrame(), pd.DataFrame({"close": [1.0]}, index=pd.to_datetime(["2026-09-01"]))],
                         ids=["没有缓存", "空表", "缺列"])
def test_last_close_without_usable_bars_is_unknown(raw):
    got = last_close(raw)
    assert pd.isna(got.price) and got.change is None and got.day is None and got.updated is None
