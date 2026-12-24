import pandas as pd
import pytest

from quant.strategy import REGISTRY, build_strategies, strategy_label
from quant.strategy.base import Strategy


def test_unknown_strategy_name_raises_valueerror_listing_available():
    with pytest.raises(ValueError, match="未知策略 ma_corss") as e:
        build_strategies({"ma_corss": {"fast": 20, "slow": 60}})
    for name in REGISTRY:
        assert name in str(e.value), f"报错须列出可用策略 {name}"


def test_known_strategies_still_build():
    got = build_strategies({
        "ma_cross": {"fast": 20, "slow": 60},
        "donchian": {"entry_n": 20, "exit_n": 10, "amount_n": 20, "amount_ratio": 1.5},
    })
    assert [s.name for s in got] == ["ma_cross", "donchian"]


def test_every_registered_strategy_has_a_unique_nonempty_label():
    labels: dict[str, str] = {}
    for key, cls in REGISTRY.items():
        label = getattr(cls, "label", "")
        assert isinstance(label, str) and label.strip(), f"策略 {key} 缺显示名 label"
        assert label != key, f"策略 {key} 的 label 不该照抄内部键"
        labels[key] = label
    assert len(set(labels.values())) == len(labels), f"label 有重复: {labels}"


def test_builtin_labels_use_the_industry_standard_chinese_names():
    assert strategy_label("ma_cross") == "双均线交叉"
    assert strategy_label("donchian") == "唐奇安通道突破"
    assert strategy_label("tsmom") == "时序动量"


def test_the_time_series_momentum_strategy_is_registered_under_its_key():
    from quant.strategy.tsmom import TSMomentum

    # 键名已经写进用户的扫描结果、回测目录名和账本，改名会让旧数据认不出来。
    assert REGISTRY["tsmom"] is TSMomentum
    built = build_strategies({"tsmom": {"lookback": 250}})
    assert [s.name for s in built] == ["tsmom"]
    assert built[0].lookback == 250


def test_strategy_label_returns_unknown_keys_verbatim():
    assert strategy_label("turtle") == "turtle"
    assert strategy_label("全部") == "全部"
    assert strategy_label("") == ""


def test_strategy_label_follows_registry_mutations():
    class Fake(Strategy):
        name = "fake_v99"
        label = "假策略"

        def generate_positions(self, df: pd.DataFrame) -> pd.Series:
            return pd.Series(0, index=df.index, dtype=int)

    assert strategy_label("fake_v99") == "fake_v99", "未注册时应原样返回"
    REGISTRY["fake_v99"] = Fake
    try:
        assert strategy_label("fake_v99") == "假策略"
    finally:
        del REGISTRY["fake_v99"]
