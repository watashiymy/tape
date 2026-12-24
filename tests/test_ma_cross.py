import pandas as pd
import pytest

from quant.strategy.ma_cross import MaCross
from tests.conftest import make_bars


def _bars(adj_closes, factors=None):
    factors = factors or [1.0] * len(adj_closes)
    rows = [dict(date=f"2024-01-{i+1:02d}", open=a / f, high=a / f, low=a / f,
                 close=a / f, volume=1000, amount=a / f * 1000, adj_factor=f)
            for i, (a, f) in enumerate(zip(adj_closes, factors))]
    df = make_bars(rows)
    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c] * df["adj_factor"]
    return df


# 开头取上涨而不是走平：走平时快慢线相等，暖机期判错了也是 0，测不出来。
ADJ = [10.0, 11.0, 12.0, 13.0, 13.0, 13.0, 13.0, 13.0, 14.0, 15.0, 16.0, 17.0]
# 中途除权一次：全程同一个因子时均线的大小关系不变，错用原始价也测不出来。
FAC = [1.0] * 8 + [2.0] * 4


def test_positions_follow_ma_state():
    pos = MaCross(fast=2, slow=4).generate_positions(_bars(ADJ, FAC))
    assert pd.api.types.is_integer_dtype(pos)  # bool 在下游 shift(1) 之后会变成 object
    assert set(pos.unique()) <= {0, 1}
    assert list(pos) == [0, 0, 0, 1, 1, 1, 0, 0, 1, 1, 1, 1]
    assert (pos.iloc[:3] == 0).all()
    assert pos.iloc[6] == 0  # 到这天连续 4 天走平，两条均线相等


ADJ_DOWN = ADJ + [16.0, 14.0, 12.0, 10.0]
FAC_DOWN = [1.0] * 8 + [2.0] * 8


def test_positions_exit_on_downtrend():
    pos = MaCross(fast=2, slow=4).generate_positions(_bars(ADJ_DOWN, FAC_DOWN))
    assert pos.iloc[11] == 1
    assert pos.iloc[-1] == 0


def test_no_lookahead():
    # 要逐个截断点查：只查一个的话，shift(-1) 这类错法可能刚好在那一点前后都是 0（n=13 就是）。
    full = MaCross(fast=2, slow=4).generate_positions(_bars(ADJ_DOWN, FAC_DOWN))
    for n in range(4, len(ADJ_DOWN)):
        trunc = MaCross(fast=2, slow=4).generate_positions(_bars(ADJ_DOWN[:n], FAC_DOWN[:n]))
        assert list(full.iloc[:n]) == list(trunc), f"截断到第 {n} 天后，历史信号被改写"


@pytest.mark.parametrize("kw", [
    dict(fast=0, slow=60),
    dict(fast=-1, slow=60), dict(fast=20, slow=0), dict(fast=20, slow=-60),
    dict(fast=20.0, slow=60), dict(fast=20, slow=60.0),
    dict(fast=20, slow=20), dict(fast=60, slow=20),
])
def test_invalid_params_raise_at_construction(kw):
    with pytest.raises(ValueError):
        MaCross(**kw)


def test_invalid_param_error_names_param_and_value():
    with pytest.raises(ValueError, match=r"fast.*0"):
        MaCross(fast=0, slow=60)
    with pytest.raises(ValueError, match=r"fast.*slow"):
        MaCross(fast=60, slow=20)


def test_valid_params_still_construct():
    s = MaCross(fast=20, slow=60)
    assert (s.fast, s.slow) == (20, 60)
    assert MaCross(fast=1, slow=2).fast == 1
