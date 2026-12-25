import ast
import importlib.util
from pathlib import Path

import pandas as pd
import pytest

from quant.config import AtrStopCfg, OverlaysCfg, TrendFilterCfg
from quant.indicators import atr, ma
from quant.signal.market_scan import MIN_BARS, classify_and_scan
from quant.signal.scan import scan
from quant.strategy.base import Strategy
from quant.strategy.donchian import Donchian
from quant.strategy.ma_cross import MaCross
from quant.strategy.pipeline import atr_trailing_stop, target_positions, trend_gate
from quant.strategy.tsmom import TSMomentum
from tests.conftest import make_bars

ROOT = Path(__file__).resolve().parent.parent


def _load_script(stem: str):
    spec = importlib.util.spec_from_file_location(
        f"{stem}_m2", ROOT / "scripts" / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_backtest = _load_script("run_backtest")
run_daily_signal = _load_script("run_daily_signal")

EXPECTED = pd.Timestamp("2024-06-28").date()

OFF = OverlaysCfg()


def stop(n: int = 4, k: float = 3.0) -> OverlaysCfg:
    return OverlaysCfg(atr_stop=AtrStopCfg(enabled=True, n=n, k=k))


def gate(n: int = 4) -> OverlaysCfg:
    return OverlaysCfg(trend_filter=TrendFilterCfg(enabled=True, n=n))


def both(gate_n: int = 4, stop_n: int = 4, k: float = 3.0) -> OverlaysCfg:
    return OverlaysCfg(trend_filter=TrendFilterCfg(enabled=True, n=gate_n),
                       atr_stop=AtrStopCfg(enabled=True, n=stop_n, k=k))


def bars(adj_closes, factors=None, end="2024-06-28") -> pd.DataFrame:
    """按后复权收盘价造行情。最高 = 最低 = 收盘，所以 TR = |收盘差|（首根为 0），ATR 能逐根手算。"""
    factors = factors or [1.0] * len(adj_closes)
    idx = pd.bdate_range(end=end, periods=len(adj_closes))
    rows = [dict(date=d.strftime("%Y-%m-%d"), open=a / f, high=a / f, low=a / f,
                 close=a / f, volume=1000, amount=1e8, adj_factor=f)
            for d, a, f in zip(idx, adj_closes, factors)]
    df = make_bars(rows)
    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c] * df["adj_factor"]
    df.attrs["symbol"], df.attrs["name"] = "600000", "浦发银行"
    return df


class Fixed(Strategy):
    name = "fixed_stub"
    label = "固定桩"

    def __init__(self, positions):
        self.positions = list(positions)

    def generate_positions(self, df: pd.DataFrame) -> pd.Series:
        return pd.Series(self.positions[:len(df)], index=df.index, dtype=int)


# 两条序列的末根 ATR(4) 都是 30，阈值 3 × 30 = 90：
# NOT_TRIGGERED：ATR = (33+29+29+29)/4，回撤 120−33 = 87，不触发
# TRIGGERED：ATR = (27+31+31+31)/4，回撤 120−27 = 93，触发
NOT_TRIGGERED = [54.0, 87.0, 120.0, 91.0, 62.0, 33.0]
TRIGGERED = [66.0, 93.0, 120.0, 89.0, 58.0, 27.0]
ENTER_AT_2 = [0, 0, 1, 1, 1, 1]


def test_atr_hand_computed_baseline_for_both_series():
    # (0+33+33+29)/4 = 23.75；(0+27+27+31)/4 = 21.25
    for closes, warm in ((NOT_TRIGGERED, 23.75), (TRIGGERED, 21.25)):
        a = atr(bars(closes), 4)
        assert a.iloc[:3].isna().all(), "ATR(4) 前 3 根必须是 NaN（首根 TR 退化为 high−low）"
        assert a.iloc[3] == pytest.approx(warm)
        assert a.iloc[5] == pytest.approx(30.0)


def test_a_drawdown_of_2p9_atr_does_not_trigger():
    df = bars(NOT_TRIGGERED)
    pos = target_positions(df, Fixed(ENTER_AT_2), stop())
    # 回撤对阈值：idx3 29 < 71.25，idx4 58 < 93，idx5 87 < 90
    assert list(pos) == [0, 0, 1, 1, 1, 1]


def test_a_drawdown_of_3p1_atr_triggers_on_that_very_bar():
    df = bars(TRIGGERED)
    pos = target_positions(df, Fixed(ENTER_AT_2), stop())
    # 回撤对阈值：idx3 31 < 63.75，idx4 62 < 87，idx5 93 > 90
    assert list(pos) == [0, 0, 1, 1, 1, 0]


def test_the_stop_reads_adjusted_close_not_raw_close():
    df = bars(TRIGGERED, factors=[1.0, 1.0, 1.0, 2.0, 2.0, 2.0])
    assert df["close"].iloc[3] == pytest.approx(44.5)
    pos = target_positions(df, Fixed(ENTER_AT_2), stop())
    assert list(pos) == [0, 0, 1, 1, 1, 0], "误用原始价会在除权日 idx3 就止损"


def test_the_entry_bar_can_never_stop_out_on_itself():
    # 先暴跌再入场：peak 若误取入场前的最高价，入场当根回撤就是 90，超过阈值 3 × 22.5 = 67.5。
    df = bars([100.0, 100.0, 100.0, 10.0, 10.0, 10.0])
    assert atr(df, 4).iloc[3] == pytest.approx(22.5)  # (0+0+0+90)/4
    pos = target_positions(df, Fixed([0, 0, 0, 1, 1, 1]), stop())
    assert list(pos) == [0, 0, 0, 1, 1, 1]


BLOCKED = TRIGGERED + [40.0, 60.0, 90.0, 120.0, 150.0]


def test_a_base_signal_that_stays_1_never_re_arms_after_a_stop():
    pos = target_positions(bars(BLOCKED), Fixed([0, 0] + [1] * 9), stop())
    assert list(pos) == [0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0]
    assert bars(BLOCKED)["adj_close"].iloc[-1] > 120.0, "反弹确实超过了旧 peak，才有回补的诱惑"


def test_a_fresh_0_to_1_base_entry_re_arms_the_position():
    base = [0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 1]
    pos = target_positions(bars(BLOCKED), Fixed(base), stop())
    assert list(pos) == [0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1]


# idx10 以 150 再入场，之后每根跌 30，ATR = 30，阈值 90：idx13 回撤恰好 90 不触发，idx14 回撤 120 触发。
REENTRY = BLOCKED + [120.0, 90.0, 60.0, 30.0]
REENTRY_BASE = [0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 1, 1, 1, 1, 1]


def test_the_drawdown_threshold_is_a_strict_less_than():
    pos = target_positions(bars(REENTRY), Fixed(REENTRY_BASE), stop())
    assert list(pos) == [0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 0]


# 再入场价 60 要低于旧 peak 120，才分得出 peak 有没有重新起算：
# idx8 的 ATR = (31+0+33+20)/4 = 21，阈值 63；新 peak 回撤 20 不触发，沿用旧 peak 则是 80，会误触发。
RE_LOW = TRIGGERED + [27.0, 60.0, 40.0]
RE_LOW_BASE = [0, 0, 1, 1, 1, 1, 0, 1, 1]


def test_re_entry_below_the_old_peak_starts_a_brand_new_peak():
    pos = target_positions(bars(RE_LOW), Fixed(RE_LOW_BASE), stop())
    assert list(pos) == [0, 0, 1, 1, 1, 0, 0, 1, 1]
    assert int(pos.iloc[-1]) == 1, (
        "末根被止掉 = peak 沿用了上一轮的旧高点 120（正确口径是新入场价 60，"
        "回撤 20 远不到阈值 63）")


def test_a_base_exit_clears_the_block_too():
    base = [0, 0, 1, 1, 1, 1, 0, 0, 1, 1, 1]
    pos = target_positions(bars(BLOCKED), Fixed(base), stop())
    assert list(pos) == [0, 0, 1, 1, 1, 0, 0, 0, 1, 1, 1]


def test_a_nan_atr_during_warmup_never_triggers():
    df = bars([1000.0, 1000.0, 10.0, 10.0])
    a = atr(df, 4)
    assert a.iloc[:3].isna().all() and a.iloc[3] == pytest.approx(247.5)  # (0+0+990+0)/4
    pos = target_positions(df, Fixed([1, 1, 1, 1]), stop())
    # idx2 回撤 990，但 ATR 是 NaN，不触发；idx3 阈值 3 × 247.5 = 742.5，触发。
    assert list(pos) == [1, 1, 1, 0]


@pytest.mark.parametrize("cut", range(1, len(REENTRY) + 1))
def test_truncated_replay_reproduces_the_full_run(cut):
    full = target_positions(bars(REENTRY), Fixed(REENTRY_BASE), stop())
    trunc = target_positions(bars(REENTRY[:cut]), Fixed(REENTRY_BASE), stop())
    assert list(trunc) == list(full)[:cut]


@pytest.mark.parametrize("strat", [
    MaCross(fast=2, slow=4),
    Donchian(entry_n=3, exit_n=2, amount_n=3, amount_ratio=0.5),
    Fixed([0, 1, 0, 1, 1, 1, 0, 0, 1, 1, 1]),
])
def test_a_disabled_overlay_is_the_identity_transform(strat):
    df = bars(BLOCKED)
    pd.testing.assert_series_equal(target_positions(df, strat, OFF),
                                   strat.generate_positions(df))


# 长度要超过默认的 n=20：更短的话 ATR 全是 NaN，开关有没有被理会都测不出来。
# 末根 ATR = (19×1+51)/20 = 3.5，阈值 10.5，回撤 101−50 = 51，触发。
CRASH = [100.0 + (i % 2) for i in range(22)] + [50.0]


def test_the_enabled_flag_is_actually_consulted_not_just_warmup_luck():
    df = bars(CRASH)
    strat = Fixed([1] * len(CRASH))
    on = target_positions(df, strat, OverlaysCfg(atr_stop=AtrStopCfg(enabled=True)))
    assert list(on) == [1] * 22 + [0], "开着必须在暴跌那根触发，否则本测试没有分辨力"
    pd.testing.assert_series_equal(target_positions(df, strat, OFF),
                                   strat.generate_positions(df))


def test_the_default_overlays_config_disables_everything():
    assert OverlaysCfg().atr_stop.enabled is False


def test_the_output_contract_is_int_0_1_on_the_same_index():
    df = bars(BLOCKED)
    pos = target_positions(df, Fixed([0, 0] + [1] * 9), stop())
    assert pd.api.types.is_integer_dtype(pos)
    assert set(pos.unique()) <= {0, 1}
    assert pos.index.equals(df.index)


GATE_CLOSES = [10.0, 20.0, 30.0, 40.0, 20.0, 50.0, 30.0, 34.0, 38.0]
GATE_WANT = [0, 0, 0, 1, 0, 1, 0, 1, 0]
GATE_FACTORS = [1.0] * 4 + [2.0] * 5


def test_the_trend_gate_is_hand_computable():
    df = bars(GATE_CLOSES)
    m = ma(df["adj_close"], 4)
    assert m.iloc[:3].isna().all(), "MA(4) 前 3 根必须是 NaN，否则下面的暖机断言没意义"
    assert list(m.iloc[3:]) == [25.0, 27.5, 35.0, 35.0, 33.5, 38.0]
    assert df["adj_close"].iloc[8] == m.iloc[8] == 38.0, "手算前提：末根收盘恰好等于 MA"
    g = trend_gate(df, 4)
    assert list(g.astype(int)) == GATE_WANT


def test_the_final_position_is_the_base_signal_and_the_gate():
    base = [1, 1, 1, 0, 1, 1, 1, 0, 1]
    pos = target_positions(bars(GATE_CLOSES), Fixed(base), gate())
    assert list(pos) == [0, 0, 0, 0, 0, 1, 0, 0, 0]
    assert list(trend_gate(bars(GATE_CLOSES), 4).astype(int)) == GATE_WANT, \
        "gate 本身在 idx3/idx7 是 True，被 base 压掉才是 AND 的证据"


def test_a_base_signal_that_never_leaves_is_gated_bar_by_bar():
    pos = target_positions(bars(GATE_CLOSES), Fixed([1] * 9), gate())
    assert list(pos) == GATE_WANT


# 末根 MA(4) = (30+40+50+20)/4 = 35 > 20，离场
FORCED_EXIT = [10.0, 20.0, 30.0, 40.0, 50.0, 20.0]

# 末根 MA(4) = (100+100+100+60)/4 = 90 > 60，挡住末根这次入场
GATE_BLOCK = [100.0, 100.0, 100.0, 100.0, 60.0]
GATE_BLOCK_BASE = [0, 0, 0, 0, 1]


def test_the_gate_forces_an_exit_when_the_price_drops_below_the_ma():
    pos = target_positions(bars(FORCED_EXIT), Fixed([1] * 6), gate())
    assert list(pos) == [0, 0, 0, 1, 1, 0]


def test_the_warmup_gate_holds_nothing_even_in_a_screaming_uptrend():
    # 要用连涨的前缀：横盘时收盘不高于均线，暖机期处理错了结果也是 0，测不出来。
    df = bars([10.0, 20.0, 30.0, 40.0])
    assert list(trend_gate(df, 4).astype(int)) == [0, 0, 0, 1]
    assert ma(df["adj_close"], 4).iloc[:3].isna().all()
    pos = target_positions(df, Fixed([1, 1, 1, 1]), gate())
    assert list(pos) == [0, 0, 0, 1], "暖机三根必须空仓，第 4 根 MA 成形后才谈得上持有"


def test_the_gate_reads_the_adjusted_close_not_the_raw_close():
    df = bars(GATE_CLOSES, factors=GATE_FACTORS)
    assert df["close"].iloc[4] == pytest.approx(10.0), "raw 确实腰斩了"
    assert list(trend_gate(df, 4).astype(int)) == GATE_WANT
    raw_gate = (df["close"] > ma(df["close"], 4)).astype(int)
    assert list(raw_gate) != GATE_WANT, "原始价口径必须给出不同答案，否则测不出误用"


def test_a_disabled_trend_filter_is_the_identity_transform():
    df = bars(GATE_CLOSES)
    strat = Fixed([1] * 9)
    assert list(target_positions(df, strat, gate())) == GATE_WANT != [1] * 9
    pd.testing.assert_series_equal(target_positions(df, strat, OFF),
                                   strat.generate_positions(df))


# 先 gate：idx3 入场，idx4 跌破均线离场，idx7 重新入场。
# 先止损：idx0 就入场，idx4 回撤 102−60 = 42 > 3×12 = 36，止损后封锁；
# 基础信号一直是 1，解不开封锁，idx7 和 idx8 的入场就没了。
ORDER = [100.0, 102.0, 100.0, 102.0, 60.0, 58.0, 59.0, 95.0, 130.0]
ORDER_WANT = [0, 0, 0, 1, 0, 0, 0, 1, 1]
ORDER_IF_REVERSED = [0, 0, 0, 1, 0, 0, 0, 0, 0]


def test_the_gate_is_applied_before_the_stop_not_after():
    df = bars(ORDER)
    strat = Fixed([1] * len(ORDER))
    got = target_positions(df, strat, both())
    assert list(got) == ORDER_WANT

    g = trend_gate(df, 4)
    reversed_order = (atr_trailing_stop(df, strat.generate_positions(df), n=4, k=3.0)
                      .astype(bool) & g).astype(int)
    assert list(reversed_order) == ORDER_IF_REVERSED
    assert list(got) != list(reversed_order), "顺序反了结果必须不同，否则这条测试是空的"


def test_the_gate_blocking_an_entry_leaves_the_stop_with_nothing_to_trigger_on():
    df = bars(ORDER)
    strat = Fixed([1] * len(ORDER))
    assert list(target_positions(df, strat, gate())) == ORDER_WANT
    assert list(target_positions(df, strat, both())) == ORDER_WANT


def test_the_stop_still_works_on_top_of_an_open_gate():
    df = bars(STEP_UP)
    strat = Fixed([1] * len(STEP_UP))
    # (130+140+…+310+260)/20 = 222
    assert float(ma(df["adj_close"], 20).iloc[-1]) == pytest.approx(222.0)
    assert int(trend_gate(df, 20).iloc[-1]) == 1, "末根必须在均线上方（gate 放行）"
    pos = target_positions(df, strat, both(gate_n=20, stop_n=20, k=3.0))
    assert int(pos.iloc[-2]) == 1
    assert int(pos.iloc[-1]) == 0, "gate 放行，末根这次 0 只能来自 ATR 止损"


COMBO = ([100.0 + 2.0 * i for i in range(12)]
         + [120.0 - 2.0 * i for i in range(8)]
         + [108.0 + 2.4 * i for i in range(10)]
         + [128.0 - 4.0 * i for i in range(5)])

COMBO_STRATEGIES = [
    MaCross(fast=2, slow=4),
    Donchian(entry_n=3, exit_n=2, amount_n=3, amount_ratio=0.5),
    TSMomentum(lookback=3),
]
COMBO_OVERLAYS = [("全关", OFF), ("只开趋势过滤", gate(5)),
                  ("只开止损", stop(4, 3.0)), ("两个都开", both(5, 4, 3.0))]


@pytest.mark.parametrize("why, ov", COMBO_OVERLAYS)
@pytest.mark.parametrize("strat", COMBO_STRATEGIES, ids=lambda s: s.name)
def test_every_strategy_overlay_combination_keeps_the_output_contract(why, ov, strat):
    df = bars(COMBO)
    base = strat.generate_positions(df)
    assert 0 < int(base.sum()) < len(df), f"{strat.name} 在这段行情里必须有进有出"
    pos = target_positions(df, strat, ov)
    assert pd.api.types.is_integer_dtype(pos) and set(pos.unique()) <= {0, 1}
    assert pos.index.equals(df.index)
    assert (pos <= base).all(), f"{why}：叠加层把 0 变成了 1（只该只减不增）"


@pytest.mark.parametrize("why, ov", COMBO_OVERLAYS)
@pytest.mark.parametrize("strat", COMBO_STRATEGIES, ids=lambda s: s.name)
def test_every_strategy_overlay_combination_survives_a_truncated_replay(why, ov, strat):
    df = bars(COMBO)
    full = list(target_positions(df, strat, ov))
    for cut in range(1, len(COMBO) + 1):
        trunc = target_positions(bars(COMBO[:cut]), strat, ov)
        assert list(trunc) == full[:cut], f"{strat.name}/{why} 截断到 {cut} 根后历史被改写"


@pytest.mark.parametrize("strat", COMBO_STRATEGIES, ids=lambda s: s.name)
def test_the_trend_filter_actually_changes_every_strategy(strat):
    df = bars(COMBO)
    base = list(strat.generate_positions(df))
    assert list(target_positions(df, strat, gate(5))) != base, \
        f"{strat.name} 的结果没被趋势过滤改变，这组冒烟测试对它没有分辨力"


def _source_calls(path: Path) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name:
                out.append((name, node.lineno))
    return out


ENTRY_FILES = sorted((ROOT / "scripts").glob("*.py")) + \
    sorted((ROOT / "src" / "quant" / "signal").glob("*.py"))


def test_no_entry_point_calls_generate_positions_directly():
    # 只能在源码层断言：某个入口漏接叠加层时照样输出合法仓位，行为测试看不出来。
    offenders = [(p.name, ln) for p in ENTRY_FILES
                 for name, ln in _source_calls(p) if name == "generate_positions"]
    assert offenders == [], (
        f"入口层仍在直调 generate_positions：{offenders}。"
        f"目标仓位只有一个出口——quant.strategy.pipeline.target_positions")


@pytest.mark.parametrize("rel", ["scripts/run_backtest.py",
                                 "src/quant/signal/scan.py",
                                 "src/quant/signal/state.py",
                                 "src/quant/signal/market_scan.py"])
def test_every_entry_point_goes_through_the_pipeline(rel):
    names = {name for name, _ln in _source_calls(ROOT / rel)}
    assert "target_positions" in names, f"{rel} 没有经过 pipeline.target_positions"


# 按位置接收 overlays 的函数及其参数下标（从 0 数）：改了签名或新增这类函数，这里不跟着改就会漏检。
_OVERLAYS_POSITION = {"target_positions": 2, "strategy_positions": 2, "exit_reasons": 2}

_ALLOWED_OVERLAYS_ARGS = {"settings.overlays", "overlays"}


def _overlays_arguments(path: Path) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg == "overlays":
                out.append((ast.unparse(kw.value), kw.value.lineno))
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        pos = _OVERLAYS_POSITION.get(name)
        if pos is not None and len(node.args) > pos:
            out.append((ast.unparse(node.args[pos]), node.args[pos].lineno))
    return out


@pytest.mark.parametrize("rel", ["scripts/run_backtest.py",
                                 "scripts/run_daily_signal.py",
                                 "scripts/run_market_scan.py"])
def test_every_script_passes_the_overlays_from_the_loaded_settings(rel):
    got = _overlays_arguments(ROOT / rel)
    assert got, f"{rel} 一处叠加层实参都没有——它没在把配置递给 pipeline"
    assert "settings.overlays" in [src for src, _ln in got], (
        f"{rel} 没有把配置里的叠加层递下去，实际递的是 {got}")


def test_no_entry_point_conjures_its_own_overlays():
    bad = [(p.name, src, ln) for p in ENTRY_FILES
           for src, ln in _overlays_arguments(p)
           if src not in _ALLOWED_OVERLAYS_ARGS]
    assert bad == [], (
        f"入口层就地构造了叠加层配置：{bad}。只允许 {sorted(_ALLOWED_OVERLAYS_ARGS)}——"
        f"要么是配置里那份，要么是同名参数的转发")


def _padded(adj_closes, base, factors=None):
    n_pad = MIN_BARS + 4 - len(adj_closes)
    prefix = [adj_closes[0] + (i % 2) for i in range(n_pad)]
    prefix[-1] = adj_closes[0]
    pad_factors = [1.0] * n_pad
    return (bars(prefix + list(adj_closes),
                 factors=None if factors is None else pad_factors + list(factors)),
            [0] * n_pad + list(base))


CONSISTENCY_CASES = [
    ("止损当根", TRIGGERED, ENTER_AT_2, (1, 0)),
    ("回撤没到阈值", NOT_TRIGGERED, ENTER_AT_2, (1, 1)),
    ("止损后封锁中", BLOCKED, [0, 0] + [1] * 9, (0, 0)),
    ("基础信号新入场", BLOCKED, [0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 1], (0, 1)),
]


@pytest.mark.parametrize("why, closes, base, tail", CONSISTENCY_CASES)
def test_three_entry_points_agree_on_the_same_df_and_config(why, closes, base, tail):
    df, base = _padded(closes, base)
    strat = Fixed(base)
    ov = stop()
    want = target_positions(df, strat, ov)
    assert (int(want.iloc[-2]), int(want.iloc[-1])) == tail, "手算的末两根先对上"

    pd.testing.assert_series_equal(
        run_backtest.strategy_positions(strat, {"600000": df}, ov)["600000"], want)

    sigs = scan({"600000": df}, [strat], overlays=ov)
    if tail[0] == tail[1]:
        assert sigs == []
    else:
        assert [s["action"] for s in sigs] == ["BUY" if tail[1] > tail[0] else "SELL"]

    got, skip = classify_and_scan(df, [strat], EXPECTED, 5e7, overlays=ov)
    assert skip is None, f"这条用例不该被跳过判定拦下: {skip}"
    assert bool(got) is (tail == (0, 1))


GATE_CONSISTENCY_CASES = [
    ("趋势过滤挡住入场", GATE_BLOCK, GATE_BLOCK_BASE, gate(), (0, 0)),
    ("同一序列关掉过滤就放行", GATE_BLOCK, GATE_BLOCK_BASE, OFF, (0, 1)),
    ("跌破均线强制离场", FORCED_EXIT, [1] * len(FORCED_EXIT), gate(), (1, 0)),
    ("两层叠加：gate 重新放行才入场", ORDER[:8], [1] * 8, both(), (0, 1)),
]


@pytest.mark.parametrize("why, closes, base, ov, tail", GATE_CONSISTENCY_CASES)
def test_three_entry_points_agree_with_the_trend_filter_too(why, closes, base, ov, tail):
    df, base = _padded(closes, base)
    strat = Fixed(base)
    want = target_positions(df, strat, ov)
    assert (int(want.iloc[-2]), int(want.iloc[-1])) == tail, "手算的末两根先对上"

    pd.testing.assert_series_equal(
        run_backtest.strategy_positions(strat, {"600000": df}, ov)["600000"], want)

    sigs = scan({"600000": df}, [strat], overlays=ov)
    if tail[0] == tail[1]:
        assert sigs == []
    else:
        assert [s["action"] for s in sigs] == ["BUY" if tail[1] > tail[0] else "SELL"]

    got, skip = classify_and_scan(df, [strat], EXPECTED, 5e7, overlays=ov)
    assert skip is None, f"这条用例不该被跳过判定拦下: {skip}"
    assert bool(got) is (tail == (0, 1))


# 末根 ATR(20) = (19×10+50)/20 = 12，阈值 36，回撤 310−260 = 50，触发止损。
# 而 MA5 = 288 仍高于 MA10 = 269，基础信号没有离场，末根的 SELL 只可能来自止损。
STEP_UP = [100.0 + 10.0 * i for i in range(22)] + [260.0]

_DAILY_CFG = """
universe: ["600000"]
benchmark: "000300"
backtest: {start: "2024-01-01", capital: 5000000}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax: [{rate: 0.0005}]
  slippage: 0.001
strategies: {ma_cross: {fast: 5, slow: 10}}
overlays:
  atr_stop: {enabled: %s, n: 20, k: 3.0}
"""


def _run_daily_signal(tmp_path, monkeypatch, enabled: str) -> pd.DataFrame:
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "settings.yaml").write_text(_DAILY_CFG % enabled,
                                                       encoding="utf-8")
    df = bars(STEP_UP)

    class FakeProvider:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_trade_calendar(self, start, end): return [EXPECTED]

    class FakeService:
        def __init__(self, provider, cache): pass
        def get_bars(self, symbol, start, **kw): return df.copy(), []

    monkeypatch.setattr(run_daily_signal, "BaostockProvider", FakeProvider)
    monkeypatch.setattr(run_daily_signal, "DataService", FakeService)
    # 脚本按相对路径读写 config/、data/、output/，不切走会动到仓库里的真实产物。
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["run_daily_signal.py"])
    run_daily_signal.main()
    out = tmp_path / "output" / "signals" / f"{EXPECTED}.csv"
    assert out.exists(), f"脚本没写出 {out}"
    return pd.read_csv(out)


def test_run_daily_signal_actually_runs_the_stop_its_config_asks_for(tmp_path, monkeypatch):
    got = _run_daily_signal(tmp_path, monkeypatch, "true")
    assert list(got.columns) == run_daily_signal.CSV_COLUMNS
    assert got.to_dict("records") == [{
        "date": str(EXPECTED), "symbol": 600000, "strategy": "ma_cross",
        "action": "SELL", "close": 260.0}]


def test_run_daily_signal_says_nothing_when_the_config_turns_the_stop_off(tmp_path,
                                                                         monkeypatch):
    got = _run_daily_signal(tmp_path, monkeypatch, "false")
    assert got.empty, f"关掉止损后不该有任何信号，实际: {got.to_dict('records')}"


def test_the_stop_overlay_neither_invents_nor_erases_a_fresh_buy():
    for closes, base in ((TRIGGERED, ENTER_AT_2),
                         (BLOCKED, [0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 1])):
        df, base = _padded(closes, base)
        on, _ = classify_and_scan(df, [Fixed(base)], EXPECTED, 5e7, overlays=stop())
        off, _ = classify_and_scan(df, [Fixed(base)], EXPECTED, 5e7, overlays=OFF)
        assert [s["strategy"] for s in on] == [s["strategy"] for s in off]


def test_the_trend_filter_does_erase_a_fresh_buy_in_a_downtrend():
    df, base = _padded(GATE_BLOCK, GATE_BLOCK_BASE)
    strat = Fixed(base)
    on, skip_on = classify_and_scan(df, [strat], EXPECTED, 5e7, overlays=gate())
    off, skip_off = classify_and_scan(df, [strat], EXPECTED, 5e7, overlays=OFF)
    assert (skip_on, skip_off) == (None, None), "两趟都该完成判定，不该被跳过闸门拦下"
    assert off and [s["strategy"] for s in off] == ["fixed_stub"], \
        "关掉过滤必须报出这条 BUY，否则本测试没有分辨力"
    assert on == [], "价格在 MA(4) 下方，开着趋势过滤就不该报这次入场"
