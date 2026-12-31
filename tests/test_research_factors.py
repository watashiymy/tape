from datetime import date

import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from quant.research.factors import analyze
from quant.research.markets import Asset, MarketStore
from tests.conftest import APP_DIR, app_module


def _bars(*prices):
    dates = pd.bdate_range("2024-01-02", periods=len(prices[0]))
    return {Asset("US", symbol, "stock"):
            pd.DataFrame({"adj_close": row, "close": 100.0}, index=dates).dropna()
            for symbol, row in zip("ABCDE", prices, strict=False)}


def test_prices_are_adjusted_and_only_history_can_cross_the_sample_boundary():
    bars = _bars([100, 90, 81, 95], [100, 100, 100, 105], [100, 110, 132, 90])
    sample = analyze(bars, lookback=1, horizon=1, start=date(2024, 1, 3), end=date(2024, 1, 4))
    assert sample.values.iloc[0].tolist() == pytest.approx([-.1, 0, .1])
    assert sample.forward.iloc[0].tolist() == pytest.approx([-.1, 0, .2])
    assert sample.rank_ic.iloc[0] == pytest.approx(1)
    assert sample.group_returns.iloc[0].tolist() == pytest.approx([-.1, 0, .2])
    assert sample.spread.iloc[0] == pytest.approx(.3)
    assert sample.pairs.tolist() == [3, 0]
    assert sample.values.iloc[-1].notna().all()
    assert sample.forward.iloc[-1].isna().all()
    assert pd.isna(sample.rank_ic.iloc[-1])
    extended = analyze(bars, lookback=1, horizon=2)
    pd.testing.assert_frame_equal(extended.values.iloc[1:3], sample.values)
    assert extended.forward.iloc[1, 2] == pytest.approx(90 / 110 - 1)


def test_trading_calendar_is_shared_and_missing_prices_do_not_move_the_horizon():
    # B 缺了第 3 日。其余三只排序正好相反，配对前排名会因缺了第二名而偏离 −1。
    bars = _bars([100, 100, 103, 102], [100, 110, None, 200],
                 [100, 120, 122.4, 125], [100, 130, 131.3, 131])
    result = analyze(bars, lookback=1, horizon=1)
    assert result.pairs.tolist() == [0, 3, 3, 0]
    assert result.rank_ic.iloc[1] == pytest.approx(-1)
    assert result.forward.iloc[:, 1].isna().tolist() == [False, True, True, True]
    assert result.values.iloc[:, 1].isna().tolist() == [True, False, True, True]
    assert result.group_returns.iloc[1].isna().all()
    assert result.group_sizes.iloc[1].sum() == 0
    assert result.group_returns.iloc[2].notna().all()


def test_ties_share_a_rank_and_groups_do_not_depend_on_column_order():
    bars = _bars([100, 100, 120], [100, 100, 90], [100, 110, 115.5], [100, 120, 156])
    result = analyze(bars, lookback=1, horizon=1)
    # 名次 (1.5, 1.5, 3, 4) 对 (3, 1, 2, 4)。
    assert result.rank_ic.iloc[1] == pytest.approx(3 / (4.5 * 5) ** .5)
    assert result.group_returns.iloc[1].tolist() == pytest.approx([.05, .05, .3])
    assert result.group_sizes.iloc[1].tolist() == [2, 1, 1]
    other = analyze(dict(reversed(bars.items())), lookback=1, horizon=1)
    pd.testing.assert_frame_equal(other.group_returns, result.group_returns)


def test_flat_ranks_and_too_few_pairs_are_undefined():
    bars = _bars([100, 100, 110, 110, 120], [100, 100, 120, 120, 110],
                 [100, 100, 130, 130, None])
    result = analyze(bars, lookback=1, horizon=1)
    assert result.rank_ic.isna().all()
    assert result.group_returns.iloc[1].isna().all()
    assert result.group_returns.iloc[2].eq(0).all()
    assert result.pairs.iloc[3] == 2


def test_volatility_and_reversal_use_trailing_daily_prices():
    bars = _bars([100, 110, 99, 120], [100, 100, 100, 95], [100, 90, 81, 70])
    vol = analyze(bars, lookback=2, horizon=1, factor="volatility")
    assert vol.values.iloc[2].tolist() == pytest.approx([.02 ** .5, 0, 0])
    mom = analyze(bars, lookback=2, horizon=1)
    rev = analyze(bars, lookback=2, horizon=1, factor="reversal")
    pd.testing.assert_frame_equal(rev.values, -mom.values)
    assert rev.rank_ic.iloc[2] == pytest.approx(-mom.rank_ic.iloc[2])
    assert rev.spread.iloc[2] == pytest.approx(-mom.spread.iloc[2])


def test_no_cross_market_or_duplicate_symbol_samples():
    bars = _bars([1, 2], [2, 3], [3, 4])
    example = next(iter(bars.values()))
    with pytest.raises(ValueError, match="同一市场"):
        analyze({**bars, Asset("CN", "000333", "stock"): example})
    with pytest.raises(ValueError, match="同一代码"):
        analyze({**bars, Asset("US", "A", "etf"): example})


@pytest.mark.parametrize("params", [{"lookback": 0}, {"horizon": -1}, {"groups": 4},
                                    {"factor": "volatility", "lookback": 1}, {"factor": "unknown"}])
def test_invalid_controls(params):
    with pytest.raises(ValueError):
        analyze(_bars([1, 2], [2, 3], [3, 4]), **params)


def _page(root, demo):
    from pathlib import Path
    import factor_ui
    from quant.research.markets import MarketStore
    factor_ui.render(MarketStore(Path(root)), demo)


def test_demo_controls_and_rotation_handoff(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(APP_DIR))
    at = AppTest.from_function(_page, args=(str(tmp_path), True), default_timeout=30).run()
    assert not at.exception
    assert len(at.get("plotly_chart")) == 2
    assert at.number_input(key="factor_lookback_momentum").value == 60
    assert at.date_input[0].value == (date(2023, 1, 1), date(2024, 12, 31))
    assert any("不可用于交易" in c.value for c in at.caption)
    at.selectbox(key="factor_market_True").select("US")
    at.selectbox(key="factor_name").select("reversal")
    at.selectbox(key="factor_groups").select(5)
    at.date_input[0].set_value((date(2024, 1, 2), date(2024, 1, 31))).run()
    assert not at.exception
    ranks, groups, daily = [d.value for d in at.get("dataframe")]
    assert "反转" in ranks and len(groups) == 5
    assert all(key.startswith("US:") for key in at.multiselect[0].value)
    assert daily.iloc[0]["研究日"] == date(2024, 1, 31)
    assert daily.iloc[:5]["配对数"].eq(0).all()
    assert not at.button

    at.selectbox(key="factor_name").select("momentum").run()
    at.number_input(key="factor_lookback_momentum").set_value(10).run()
    called = []
    monkeypatch.setattr(app_module("ui"), "page_ref", lambda key: key)
    monkeypatch.setattr(st, "switch_page", called.append)
    at.button(key="factor_rotation").click().run()
    assert not at.exception and called == ["lab"]
    assert at.session_state["research_rotation"] == {
        "keys": at.multiselect[0].value, "lookback": 10, "top_n": 1,
        "start": "2024-01-02", "end": "2024-01-31"}


def test_empty_store_has_no_demo_fallback(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(APP_DIR))
    at = AppTest.from_function(_page, args=(str(tmp_path), False), default_timeout=30).run()
    assert not at.exception and at.info and not at.get("dataframe")


def test_large_cache_only_loads_selected_assets(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(APP_DIR))
    assets = [Asset("CN", f"{i:06}", "stock") for i in range(100)]
    loaded = []

    def load(self, asset, demo):
        assert not demo
        loaded.append(asset)
        return pd.DataFrame({"adj_close": [10, 11, 15]}, index=pd.bdate_range("2024-02-02", periods=3))

    monkeypatch.setattr(MarketStore, "assets", lambda self, demo: assets)
    monkeypatch.setattr(MarketStore, "load", load)
    at = AppTest.from_function(_page, args=(str(tmp_path), False), default_timeout=30).run()
    assert not at.exception and at.info
    assert loaded == assets[:8] and at.multiselect[0].proto.max_selections == 50
    assert at.button(key="factor_rotation").disabled
    loaded.clear()
    at.multiselect[0].set_value([a.key for a in assets[-2:]]).run()
    assert not at.exception and at.info and not loaded
