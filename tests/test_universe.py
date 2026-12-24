import pandas as pd
import pytest

from quant.universe import (add_symbol, normalize_universe, pool_symbols,
                            remove_symbol, validate_symbol)

POOL = {"600519", "000333", "600036", "601318"}


@pytest.mark.parametrize("ok", ["600519", "000333", "000001", "688981"])
def test_validate_symbol_accepts_six_digits(ok):
    assert validate_symbol(ok) == ok


@pytest.mark.parametrize("bad", ["60051", "6005190", "60051a", "6005 9", "", "  600519",
                                 "600519 ", "sh.600519"])
def test_validate_symbol_rejects_bad_format(bad):
    with pytest.raises(ValueError, match="6 位数字"):
        validate_symbol(bad)


# YAML 会把没加引号的 000333 读成八进制数 219，补零只会得到错的代码 000219。
@pytest.mark.parametrize("bad", [600519, 219, None, 600519.0, ["600519"]])
def test_validate_symbol_rejects_non_str(bad):
    with pytest.raises(TypeError, match="字符串"):
        validate_symbol(bad)


def test_normalize_universe_dedupes_keeping_first_occurrence():
    assert normalize_universe(["600519", "000333", "600519", "600036"]) == (
        "600519", "000333", "600036")


def test_normalize_universe_preserves_order_not_sorted():
    assert normalize_universe(["601318", "000333", "600036"]) == (
        "601318", "000333", "600036")


def test_normalize_universe_rejects_empty():
    with pytest.raises(ValueError, match="不能为空"):
        normalize_universe([])


def test_normalize_universe_rejects_all_duplicates_of_bad_symbol():
    with pytest.raises(ValueError, match="6 位数字"):
        normalize_universe(["600519", "abc"])


def test_normalize_universe_accepts_tuple_and_generator():
    assert normalize_universe(("600519",)) == ("600519",)
    assert normalize_universe(s for s in ["600519", "000333"]) == ("600519", "000333")


def test_add_symbol_appends_to_end():
    assert add_symbol(["600519", "000333"], "600036", POOL) == (
        "600519", "000333", "600036")


def test_add_symbol_is_idempotent():
    cur = ("600519", "000333")
    assert add_symbol(cur, "600519", POOL) == cur


def test_add_symbol_rejects_symbol_outside_scan_pool():
    with pytest.raises(ValueError, match="扫描池"):
        add_symbol(["600519"], "300750", POOL)


def test_add_symbol_rejects_bad_format_before_pool_check():
    with pytest.raises(ValueError, match="6 位数字"):
        add_symbol(["600519"], "60051", POOL)


def test_add_symbol_accepts_pool_as_list_or_series():
    assert add_symbol(["600519"], "000333", ["000333", "600519"])[-1] == "000333"
    df = pd.DataFrame({"symbol": ["000333", "600519"], "name": ["美的集团", "贵州茅台"]})
    assert add_symbol(["600519"], "000333", df["symbol"])[-1] == "000333"


def test_add_symbol_normalizes_existing_universe():
    assert add_symbol(["600519", "600519"], "000333", POOL) == ("600519", "000333")


def test_add_symbol_does_not_mutate_input():
    cur = ["600519"]
    add_symbol(cur, "000333", POOL)
    assert cur == ["600519"]


def test_pool_symbols_from_dataframe():
    df = pd.DataFrame({"symbol": ["600519", "000333"], "name": ["贵州茅台", "美的集团"]})
    assert pool_symbols(df) == {"600519", "000333"}


def test_pool_symbols_rejects_frame_without_symbol_column():
    with pytest.raises(ValueError, match="symbol"):
        pool_symbols(pd.DataFrame({"code": ["600519"]}))


def test_remove_symbol():
    assert remove_symbol(["600519", "000333", "600036"], "000333") == (
        "600519", "600036")


def test_remove_last_symbol_rejected():
    with pytest.raises(ValueError, match="至少"):
        remove_symbol(["600519"], "600519")


def test_remove_absent_symbol_raises():
    with pytest.raises(ValueError, match="不在信号池"):
        remove_symbol(["600519", "000333"], "600036")


def test_remove_symbol_does_not_need_scan_pool():
    assert remove_symbol(["600519", "000333"], "600519") == ("000333",)


def test_remove_symbol_does_not_mutate_input():
    cur = ["600519", "000333"]
    remove_symbol(cur, "600519")
    assert cur == ["600519", "000333"]
