import multiprocessing as mp

import pandas as pd
import pytest

from quant.data.cache import BarCache
from tests.conftest import make_bars


def _row(d, px):
    return dict(date=d, open=px, high=px, low=px, close=px, volume=1000, amount=px * 1000)


def _hammer_cache(cache_dir: str, n: int) -> None:
    cache = BarCache(cache_dir)
    df = make_bars([_row("2024-01-02", 10.0), _row("2024-01-03", 11.0)])
    for _ in range(n):
        cache.save("600519", df)
        loaded = cache.load("600519")
        assert loaded is not None and loaded["close"].tolist() == [10.0, 11.0]
        cache.save_meta("600519", {"covered_start": "2016-01-01"})
        assert cache.load_meta("600519") == {"covered_start": "2016-01-01"}


def test_concurrent_save_load_two_processes(tmp_path):
    ctx = mp.get_context("spawn")
    procs = [ctx.Process(target=_hammer_cache, args=(str(tmp_path), 300)) for _ in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(300)
    assert [p.exitcode for p in procs] == [0, 0]


def test_load_corrupt_parquet_raises_with_symbol_and_path(tmp_path):
    cache = BarCache(tmp_path)
    cache.save("600519", make_bars([_row("2024-01-02", 10.0)]))
    p = tmp_path / "600519.parquet"
    p.write_bytes(p.read_bytes()[:20])
    with pytest.raises(RuntimeError, match="600519") as ei:
        cache.load("600519")
    assert str(p) in str(ei.value)


def test_load_meta_corrupt_json_raises_with_symbol_and_path(tmp_path):
    cache = BarCache(tmp_path)
    cache.save_meta("600519", {"covered_start": "2016-01-01"})
    p = tmp_path / "600519.meta.json"
    p.write_bytes(p.read_bytes()[:5])
    with pytest.raises(RuntimeError, match="600519") as ei:
        cache.load_meta("600519")
    assert str(p) in str(ei.value)


def test_the_stamp_changes_whenever_either_file_does(tmp_path):
    cache = BarCache(tmp_path)
    seen = [cache.stamp("600519")]
    cache.save("600519", make_bars([_row("2024-01-02", 10.0)]))
    seen.append(cache.stamp("600519"))
    cache.save_meta("600519", {"covered_start": "2016-01-01"})
    seen.append(cache.stamp("600519"))
    cache.save("600519", make_bars([_row("2024-01-02", 10.0)]))
    seen.append(cache.stamp("600519"))
    assert len(set(seen)) == 4, seen
    assert cache.stamp("600519") == seen[-1], "文件没动，键就不该变"
    assert cache.stamp("000333") == seen[0], "没有文件时也要给得出键"


def test_save_and_load_roundtrip(tmp_path):
    cache = BarCache(tmp_path)
    df = make_bars([_row("2024-01-02", 10.0), _row("2024-01-03", 11.0)])
    cache.save("600519", df)
    loaded = cache.load("600519")
    assert loaded is not None
    assert list(loaded.index) == list(df.index)
    assert loaded["close"].tolist() == [10.0, 11.0]
    assert list(loaded.columns) == list(df.columns)
    assert loaded.dtypes.equals(df.dtypes)
    assert loaded.index.name == "date"


def test_load_missing_returns_none(tmp_path):
    assert BarCache(tmp_path).load("600519") is None


def test_meta_roundtrip_and_missing_returns_empty_dict(tmp_path):
    cache = BarCache(tmp_path)
    assert cache.load_meta("600519") == {}
    cache.save_meta("600519", {"covered_start": "2016-01-01"})
    assert cache.load_meta("600519") == {"covered_start": "2016-01-01"}
    assert cache.load_meta("600036") == {}


def test_save_meta_is_atomic_and_leaves_no_temp_file(tmp_path):
    cache = BarCache(tmp_path)
    cache.save_meta("600519", {"covered_start": "2016-01-01"})
    assert list(tmp_path.glob("*.tmp")) == []
    assert (tmp_path / "600519.meta.json").exists()


def test_meta_does_not_collide_with_bars_file(tmp_path):
    cache = BarCache(tmp_path)
    df = make_bars([_row("2024-01-02", 10.0)])
    cache.save("600519", df)
    cache.save_meta("600519", {"covered_start": "2024-01-01"})
    assert cache.load("600519") is not None
    assert cache.load("600519")["close"].tolist() == [10.0]


def test_merge_dedup_keeps_last():
    old = make_bars([_row("2024-01-02", 10.0), _row("2024-01-03", 11.0)])
    new = make_bars([_row("2024-01-03", 11.5), _row("2024-01-04", 12.0)])
    merged = BarCache.merge(old, new)
    assert len(merged) == 3
    assert merged.loc["2024-01-03", "close"] == 11.5
    assert merged.index.is_monotonic_increasing


def test_merge_from_empty_cache():
    new = make_bars([_row("2024-01-03", 11.0), _row("2024-01-02", 10.0)])
    merged = BarCache.merge(None, new)
    assert len(merged) == 2
    assert merged.index.is_monotonic_increasing


def test_merge_with_empty_new_preserves_dtypes():
    old = make_bars([_row("2024-01-02", 10.0), _row("2024-01-03", 11.0)])
    empty = pd.DataFrame(columns=old.columns, index=pd.DatetimeIndex([], name="date"))
    merged = BarCache.merge(old, empty)
    assert len(merged) == 2
    assert merged.dtypes.equals(old.dtypes)


def test_merge_mismatched_columns_raises():
    old = make_bars([_row("2024-01-02", 10.0)])
    new = make_bars([_row("2024-01-03", 11.0)]).drop(columns=["adj_factor"])
    with pytest.raises(ValueError, match="列不一致"):
        BarCache.merge(old, new)


def test_save_is_atomic_and_leaves_no_temp_file(tmp_path):
    cache = BarCache(tmp_path)
    df = make_bars([_row("2024-01-02", 10.0)])
    cache.save("600519", df)
    assert list(tmp_path.glob("*.tmp")) == []
    assert (tmp_path / "600519.parquet").exists()


def test_make_bars_fills_partially_specified_optional_columns():
    df = make_bars([
        dict(date="2024-01-02", open=10, high=10, low=10, close=10, volume=1000, amount=1e4),
        dict(date="2024-01-03", open=10, high=10, low=10, close=10, volume=0, amount=0,
             trade_status=0),
    ])
    assert df["trade_status"].tolist() == [1, 0]
    assert df["adj_factor"].tolist() == [1.0, 1.0]
    assert df["is_st"].tolist() == [0, 0]
    assert df.index.name == "date"
    # 1.0 == 1，光比上面的值看不出列变成了 float。
    assert df["trade_status"].dtype == "int64"
    assert df["is_st"].dtype == "int64"
    assert df["adj_factor"].dtype == "float64"


def test_make_bars_rejects_missing_required_column():
    with pytest.raises(ValueError, match="必填列"):
        make_bars([
            dict(date="2024-01-02", open=10, high=10, low=10, close=10, volume=1000, amount=1e4),
            dict(date="2024-01-03", open=10, high=10, low=10, close=10, volume=1000),
        ])
