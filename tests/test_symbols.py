from datetime import date

import pandas as pd
import pytest

from quant.data.symbols import SYMBOLS_PATH, is_fresh, load_symbols, save_symbols


def _listing(rows=(("000333", "美的集团"), ("600519", "贵州茅台"))) -> pd.DataFrame:
    return pd.DataFrame(list(rows), columns=["symbol", "name"])


def test_save_and_load_roundtrip(tmp_path):
    path = tmp_path / "symbols.parquet"
    df = _listing()

    save_symbols(df, date(2026, 8, 26), path)
    loaded, as_of = load_symbols(path)

    assert list(loaded["symbol"]) == ["000333", "600519"]
    assert list(loaded["name"]) == ["美的集团", "贵州茅台"]
    assert as_of == date(2026, 8, 26)


def test_symbol_column_stays_a_string(tmp_path):
    path = tmp_path / "symbols.parquet"
    save_symbols(_listing([("000333", "美的集团")]), date(2026, 8, 26), path)

    loaded, _ = load_symbols(path)

    assert loaded["symbol"].tolist() == ["000333"]
    assert isinstance(loaded["symbol"].iloc[0], str)


def test_as_of_is_preserved_verbatim_not_replaced_by_today(tmp_path):
    path = tmp_path / "symbols.parquet"
    save_symbols(_listing(), date(2020, 1, 2), path)

    _, as_of = load_symbols(path)

    assert as_of == date(2020, 1, 2)
    assert as_of != date.today()


def test_save_creates_the_parent_directory(tmp_path):
    path = tmp_path / "data" / "symbols.parquet"
    save_symbols(_listing(), date(2026, 8, 26), path)
    assert path.exists()


def test_save_is_atomic_and_leaves_no_temp_file(tmp_path):
    path = tmp_path / "symbols.parquet"
    save_symbols(_listing(), date(2026, 8, 26), path)
    assert list(tmp_path.glob("*.tmp")) == []
    assert path.exists()


def test_save_overwrites_the_previous_listing(tmp_path):
    path = tmp_path / "symbols.parquet"
    save_symbols(_listing(), date(2026, 8, 26), path)
    save_symbols(_listing([("601318", "中国平安")]), date(2026, 8, 27), path)

    loaded, as_of = load_symbols(path)

    assert list(loaded["symbol"]) == ["601318"]
    assert as_of == date(2026, 8, 27)


def test_save_rejects_a_frame_without_symbol_and_name(tmp_path):
    path = tmp_path / "symbols.parquet"
    with pytest.raises(ValueError, match="name"):
        save_symbols(pd.DataFrame({"symbol": ["600519"]}), date(2026, 8, 26), path)
    assert not path.exists()


def test_load_missing_file_returns_none(tmp_path):
    assert load_symbols(tmp_path / "symbols.parquet") is None


def test_load_corrupt_file_raises_loudly_with_the_path(tmp_path):
    path = tmp_path / "symbols.parquet"
    save_symbols(_listing(), date(2026, 8, 26), path)
    path.write_bytes(path.read_bytes()[:20])

    with pytest.raises(RuntimeError) as ei:
        load_symbols(path)
    assert str(path) in str(ei.value), "报错必须带上路径，否则不知道该删哪个文件"
    assert "删除" in str(ei.value), "报错要告诉用户怎么自愈（删掉即可自动重拉）"


def test_load_a_parquet_without_the_as_of_metadata_raises_loudly(tmp_path):
    path = tmp_path / "symbols.parquet"
    _listing().to_parquet(path)

    with pytest.raises(RuntimeError) as ei:
        load_symbols(path)
    assert str(path) in str(ei.value)


@pytest.mark.parametrize("age_days,expected", [
    (0, True),
    (1, True),
    (7, True),
    (8, False),
    (365, False),
])
def test_is_fresh_boundaries(age_days, expected):
    today = date(2026, 8, 27)
    as_of = date.fromordinal(today.toordinal() - age_days)
    assert is_fresh(as_of, today) is expected


def test_is_fresh_rejects_a_future_as_of():
    assert is_fresh(date(2026, 8, 28), date(2026, 8, 27)) is False


def test_is_fresh_max_age_is_configurable():
    today = date(2026, 8, 27)
    assert is_fresh(date(2026, 8, 26), today, max_age_days=0) is False
    assert is_fresh(today, today, max_age_days=0) is True


def test_default_path_is_under_data():
    assert SYMBOLS_PATH.parts[-2:] == ("data", "symbols.parquet")
