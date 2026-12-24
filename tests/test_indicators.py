import pandas as pd
import pytest

from quant.indicators import atr, ma, rolling_high, rolling_low
from tests.conftest import make_bars


def test_ma_hand_computed():
    s = pd.Series([1.0, 2.0, 3.0, 4.0, 11.0])  # 末尾取 11：等差数列的均值等于中位数，分不出算的是哪个
    out = ma(s, 3)
    assert pd.isna(out.iloc[1])
    assert out.iloc[2] == pytest.approx(2.0)
    assert out.iloc[4] == pytest.approx(6.0)


def test_rolling_high_low_include_current_bar():
    s = pd.Series([3.0, 1.0, 4.0, 1.0, 5.0, 0.5])
    assert rolling_high(s, 3).iloc[4] == 5.0
    assert rolling_low(s, 3).iloc[5] == 0.5
    assert pd.isna(rolling_high(s, 3).iloc[1])
    assert pd.isna(rolling_low(s, 3).iloc[1])


def test_atr_hand_computed():
    # 第二根向下跳空（TR 取缺口），第三根不跳空（TR 取振幅）：TR 的两种来源各测一次。
    df = make_bars([
        dict(date="2024-01-02", open=10, high=11, low=9, close=10, volume=1, amount=1),
        dict(date="2024-01-03", open=5, high=6, low=4, close=5, volume=1, amount=1),
        dict(date="2024-01-04", open=5, high=10, low=2, close=6, volume=1, amount=1),
    ])
    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c] * 2.0  # 和原始价不同，才看得出 atr 读的是哪一组
    out = atr(df, 2)
    # TR1 没有昨收，按振幅算 = 22 − 18 = 4；TR2 = |8 − 20| = 12；TR3 = 20 − 4 = 16。
    assert pd.isna(out.iloc[0])
    assert out.iloc[1] == pytest.approx(8.0)
    assert out.iloc[2] == pytest.approx(14.0)
