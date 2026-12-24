import pandas as pd
import pytest

from quant.strategy.tsmom import TSMomentum
from tests.conftest import make_bars


def _bars(adj_closes, factors=None):
    factors = factors or [1.0] * len(adj_closes)
    idx = pd.bdate_range(end="2024-06-28", periods=len(adj_closes))
    rows = [dict(date=d.strftime("%Y-%m-%d"), open=a / f, high=a / f, low=a / f,
                 close=a / f, volume=1000, amount=1e8, adj_factor=f)
            for d, a, f in zip(idx, adj_closes, factors)]
    df = make_bars(rows)
    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c] * df["adj_factor"]
    return df


# lookback=4：前 4 根暖机，之后每根和 4 根前比，收益依次是 +10%、−5%、0%、+10%、−18%、+10.5%。
ADJ = [10.0, 20.0, 30.0, 40.0, 11.0, 19.0, 30.0, 44.0, 9.0, 21.0]
# 过了暖机期的第一根（idx4）正好是除权日：错用原始价会把 +10% 读成 −45%。
FAC = [1.0] * 4 + [2.0] * 6
WANT = [0, 0, 0, 0, 1, 0, 0, 1, 0, 1]


def test_positions_follow_the_lookback_return():
    pos = TSMomentum(lookback=4).generate_positions(_bars(ADJ, FAC))
    assert pd.api.types.is_integer_dtype(pos), \
        "契约是 {0,1} int：bool 会让下游 shift(1) 变 object，float 会被引擎静默取整"
    assert set(pos.unique()) <= {0, 1}
    assert pos.index.equals(_bars(ADJ, FAC).index)
    assert list(pos) == WANT


def test_the_warmup_holds_nothing_instead_of_pretending():
    pos = TSMomentum(lookback=4).generate_positions(_bars(ADJ, FAC))
    assert list(pos.iloc[:4]) == [0, 0, 0, 0]
    assert ADJ[3] > ADJ[0], "前缀必须是上涨的，否则这条断言没有分辨力"


def test_a_flat_lookback_return_is_not_held():
    pos = TSMomentum(lookback=4).generate_positions(_bars(ADJ, FAC))
    assert ADJ[6] == ADJ[2], "手算前提：这两根后复权价必须完全相等"
    assert int(pos.iloc[6]) == 0


def test_the_lookback_window_is_exactly_lookback_bars_back():
    df = _bars(ADJ, FAC)
    got = list(TSMomentum(lookback=4).generate_positions(df))
    assert got == WANT
    c = df["adj_close"]
    for off in (3, 5):
        neighbour = list((c / c.shift(off) - 1.0 > 0).astype(int))
        assert got != neighbour, f"与 shift({off}) 的结果一样，这条序列分不开窗口偏移"


def test_momentum_uses_the_adjusted_price_so_a_dividend_is_not_a_crash():
    df = _bars(ADJ, FAC)
    assert df["close"].iloc[4] == pytest.approx(5.5), "raw 确实腰斩了"
    pos = TSMomentum(lookback=4).generate_positions(df)
    assert list(pos) == WANT
    c = df["close"]
    assert list((c / c.shift(4) - 1.0 > 0).astype(int)) != WANT, \
        "原始价口径必须与正确答案不同，否则这条测试测不出误用"


def test_no_lookahead():
    full = TSMomentum(lookback=4).generate_positions(_bars(ADJ, FAC))
    for n in range(1, len(ADJ) + 1):
        trunc = TSMomentum(lookback=4).generate_positions(_bars(ADJ[:n], FAC[:n]))
        assert list(trunc) == list(full)[:n], f"截断到第 {n} 根后，历史信号被改写"


def test_a_long_flat_then_rising_path_enters_only_after_a_full_year():
    closes = [100.0] * 250 + [101.0, 99.0]
    pos = TSMomentum().generate_positions(_bars(closes))
    assert list(pos[:250]) == [0] * 250
    assert int(pos.iloc[250]) == 1, "101 > 250 根前的 100 → 持有"
    assert int(pos.iloc[251]) == 0, "99 < 250 根前的 100 → 空仓"


@pytest.mark.parametrize("lookback", [
    0,
    -1,
    250.0,
    "250",
    True,  # bool 是 int 的子类，不单独挡的话会当成 shift(1)
])
def test_invalid_params_raise_at_construction(lookback):
    with pytest.raises(ValueError):
        TSMomentum(lookback=lookback)


def test_invalid_param_error_names_param_and_value():
    with pytest.raises(ValueError, match=r"lookback.*0"):
        TSMomentum(lookback=0)


def test_valid_params_still_construct():
    assert TSMomentum().lookback == 250, "默认 ≈12 个月（设计 §3.2）"
    assert TSMomentum(lookback=1).lookback == 1
