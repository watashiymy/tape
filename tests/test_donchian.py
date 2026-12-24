import pytest

from quant.strategy.donchian import Donchian
from tests.conftest import make_bars


def _bars(closes, amounts, factors=None):
    """closes 是后复权价，原始价 = closes / factor。"""
    factors = factors or [1.0] * len(closes)
    rows = [dict(date=f"2024-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                 open=c / f, high=c / f, low=c / f, close=c / f,
                 volume=1000, amount=a, adj_factor=f)
            for i, (c, a, f) in enumerate(zip(closes, amounts, factors))]
    df = make_bars(rows)
    for col in ("open", "high", "low", "close"):
        df["adj_" + col] = df[col] * df["adj_factor"]
    return df


def test_dead_signal_regression():
    n = 40
    closes = [10.0 + i * 0.5 for i in range(n)]
    amounts = [1e6 * (1.6 ** min(i, 12)) for i in range(n)]
    pos = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts))
    assert pos.sum() > 0, "死信号：突破窗口可能误含当日（须先 shift(1) 再滚动）"
    assert pos.iloc[-1] == 1


def test_exit_on_breakdown():
    up = [10.0 + i * 0.5 for i in range(30)]
    down = [25.0 - i * 2.0 for i in range(1, 8)]
    closes = up + down
    amounts = [1e6 * (1.6 ** min(i, 12)) for i in range(len(closes))]
    pos = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts))
    # idx20 入场：成交额是前 20 日均额的 2.07 倍；idx32 出场：19.0 跌破前 10 日最低 21.0。
    assert list(pos) == [0] * 20 + [1] * 12 + [0] * 5
    assert pos.iloc[29] == 1
    assert pos.iloc[-1] == 0


def test_no_entry_without_amount_expansion():
    closes = [10.0 + i * 0.5 for i in range(40)]
    amounts = [1e6] * 40
    pos = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts))
    assert pos.sum() == 0


def test_signal_uses_adjusted_price():
    n = 45
    closes = [10.0 + i * 0.5 for i in range(n)]
    factors = [1.0] * 30 + [2.0] * 15
    # 只有 idx20 放量：错用原始价会在除权日（idx30）假出场，之后没有机会再进，差别才看得出来。
    amounts = [1e6] * 20 + [2.5e6] + [1e6] * 24
    pos = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts, factors))
    assert list(pos) == [0] * 20 + [1] * 25


def test_amount_ratio_threshold_is_enforced():
    n = 45
    closes = [10.0 + i * 0.5 for i in range(n)]
    # 恒为前 20 日均额的 1.3 倍：成交额完全平稳的话，把倍数改成 1.0 也不会入场，测不到 1.5 这个阈值。
    amounts = [1e6] * 20
    for i in range(20, n):
        amounts.append(1.3 * sum(amounts[i - 20:i]) / 20)
    pos = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts))
    assert pos.sum() == 0, "成交额只有前均额的 1.3 倍，未达 1.5 倍阈值，不应入场"


def test_amount_baseline_excludes_today():
    closes = [10.0 + i * 0.5 for i in range(30)]
    # 1.6e6 > 1.5 × 前 5 日均额 1.0e6；均额若含当日就是 1.12e6，阈值变成 1.68e6，进不了场。
    amounts = [1e6] * 20 + [1.6e6] + [1e6] * 9
    pos = Donchian(entry_n=20, exit_n=10, amount_n=5, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts))
    assert list(pos) == [0] * 20 + [1] * 10


def test_window_params_are_wired_distinctly():
    # 三个窗口取值互不相同，前 12 天的成交额也故意偏高：哪个窗口用错了，进出场的日子都会变。
    closes = ([10.0 + i * 0.5 for i in range(15)]
              + [20.0, 21.0, 22.0, 23.0, 24.0, 25.0]
              + [24.0, 23.0, 22.0, 21.0, 20.0]
              + [20.0] * 4)
    amounts = [3e6] * 12 + [1e6] * 3 + [2e6] + [1e6] * 14
    pos = Donchian(entry_n=15, exit_n=5, amount_n=3, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts))
    # idx15 入场：20.0 > 前 15 日最高 17.0，2e6 > 1.5 × 前 3 日均额 1e6；
    # idx23 出场：22.0 < 前 5 日最低 23.0。
    assert list(pos) == [0] * 15 + [1] * 8 + [0] * 7


def test_entry_requires_strictly_greater():
    # idx20 的 19.5 等于前 20 日最高；idx21 的 1.575e6 等于 1.5 × 前 20 日均额 1.05e6，都正好卡在阈值上。
    closes = [10.0 + i * 0.5 for i in range(20)] + [19.5, 20.0] + [20.0] * 8
    amounts = [1e6] * 20 + [2e6, 1.575e6] + [1e6] * 8
    pos = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts))
    assert pos.iloc[20] == 0, "收盘等于前 N 日最高不算突破，价格判据须为 >"
    assert pos.iloc[21] == 0, "成交额恰等于阈值不算放量，量能判据须为 >"
    assert pos.sum() == 0


def test_exit_requires_strictly_less():
    # 走平要超过 10 天：前 10 日最低等于收盘价时，才测得到边界。
    closes = [10.0 + i * 0.5 for i in range(20)] + [20.0] * 15
    amounts = [1e6] * 20 + [2e6] + [1e6] * 14
    pos = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5).generate_positions(
        _bars(closes, amounts))
    assert list(pos) == [0] * 20 + [1] * 15


def test_no_lookahead():
    closes = [10.0 + i * 0.5 for i in range(40)]
    amounts = [1e6 * (1.6 ** min(i, 12)) for i in range(40)]
    strat = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5)
    full = strat.generate_positions(_bars(closes, amounts))
    trunc = strat.generate_positions(_bars(closes[:-5], amounts[:-5]))
    assert (full.iloc[: len(trunc)].values == trunc.values).all()


@pytest.mark.parametrize("kw", [
    dict(entry_n=0), dict(exit_n=0), dict(amount_n=0),
    dict(entry_n=-5), dict(exit_n=-1), dict(amount_n=-3),
    dict(entry_n=20.0), dict(exit_n=10.0), dict(amount_n=20.0),
    dict(amount_ratio=0), dict(amount_ratio=-1.5), dict(amount_ratio="1.5"),
])
def test_invalid_params_raise_at_construction(kw):
    with pytest.raises(ValueError):
        Donchian(**kw)


def test_invalid_param_error_names_param_and_value():
    with pytest.raises(ValueError, match=r"exit_n.*0"):
        Donchian(exit_n=0)
    with pytest.raises(ValueError, match=r"amount_ratio.*-1\.5"):
        Donchian(amount_ratio=-1.5)


def test_valid_params_still_construct():
    s = Donchian(entry_n=20, exit_n=10, amount_n=20, amount_ratio=1.5)
    assert (s.entry_n, s.exit_n, s.amount_n, s.amount_ratio) == (20, 10, 20, 1.5)
    assert Donchian(entry_n=1, exit_n=1, amount_n=1, amount_ratio=2).amount_ratio == 2
