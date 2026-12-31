"""保存、复核、跟踪和工作台之间的边界。"""
import io
import json
import sqlite3
import zipfile
from dataclasses import replace

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant.research.engine import Plan, contributions, simulate
from quant.research.markets import MarketStore
from quant.research.notebook import Notebook
from tests.conftest import app_module, copy_app, goto_page

PLAN = Plan("rotation", {"lookback": 60, "top_n": 2}, 100000., 3., 5., "monthly", .5,
            "2023-01-01", "2024-12-31")


def _run(tmp_path):
    store = MarketStore(tmp_path)
    book = Notebook(tmp_path)
    bars = {a: store.load(a, True) for a in store.assets(True)[:4]}
    run = book.save(PLAN, bars, demo=True, title="动量", note="换手对超额有何影响？",
                    sources={a.key: store.source(a, True) for a in bars})
    return book, store, bars, run


def test_snapshot_is_immutable_includes_warmup_and_never_captures_future_data(tmp_path):
    book, store, bars, run = _run(tmp_path)
    copy = book.save(PLAN, bars, demo=True, title="复验", sources=run.sources)
    assert run.digests == copy.digests and copy.id != run.id
    book.annotate(copy.id, "独立笔记")
    assert Notebook(tmp_path).runs(True)[0].note == "独立笔记"
    assert book.runs(True)[1].note == run.note
    assert not book.runs(False)
    for frame in bars.values():
        frame["adj_close"] = 0.
    data = book.snapshot(run)
    for frame in data.values():
        assert frame.index[0] < pd.Timestamp(PLAN.start)
        assert frame.index[-1] == pd.Timestamp(PLAN.end)
        assert frame.adj_close.gt(0).all()
    out = book.result(run.id)
    repeat = simulate(run.plan, data)
    pd.testing.assert_series_equal(out.equity, repeat.equity, check_names=False, check_freq=False)
    pd.testing.assert_frame_equal(out.trades, repeat.trades)
    assert out.metrics == repeat.metrics
    breakdown = contributions(out)
    assert breakdown.pnl.sum() == pytest.approx(out.equity.iloc[-1] - PLAN.capital)
    assert breakdown.contribution.sum() == pytest.approx(out.metrics["total_return"])
    assert breakdown.slippage.sum() == pytest.approx(out.metrics["slippage"])
    with sqlite3.connect(book.path) as db:
        assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == len(bars)
        db.execute("UPDATE snapshots SET bars=?", (b"bad",))
    with pytest.raises(ValueError, match="损坏"):
        book.snapshot(run)
    assert book.result(run.id).metrics == out.metrics


def test_tracking_is_separate_waits_for_all_and_retains_last_good_on_error(tmp_path, monkeypatch):
    book, store, bars, run = _run(tmp_path)
    book.watch(run, .15)
    first = next(iter(bars))
    monkeypatch.setattr(store, "load", lambda a, demo: bars[a])
    bars[first] = bars[first].loc[:"2025-07-31"]
    book.advance(run, store)
    monitored = book.result(run.id, tracking=True)
    assert monitored.equity.index[-1] == pd.Timestamp("2025-07-31")
    assert monitored.equity.index[1] > pd.Timestamp(PLAN.end)
    assert monitored.equity.iloc[0] == PLAN.capital
    assert any(f"{first.symbol}（2025-07-31）" in msg and "2025-12-31" in msg
               for msg in monitored.warnings)
    assert book.monitors(True)[run.id].through == "2025-07-31"
    assert book.monitors(False) == {}
    book.watch(run, .05, active=False)
    with pytest.raises(ValueError, match="启用"):
        book.advance(run, store)
    book.watch(run, .05)
    bars[first] = bars[first].loc[:"2025-05-30"]
    with pytest.raises(ValueError, match="早于上次"):
        book.advance(run, store)
    assert book.monitors(True)[run.id].error
    assert book.result(run.id, tracking=True).metrics == monitored.metrics
    assert book.result(run.id).metrics == run.metrics
    monkeypatch.setattr(store, "source", lambda a, demo: "CSV")
    with pytest.raises(ValueError, match="来源已变"):
        book.advance(run, store)


def test_bad_input_does_not_save_a_partial_experiment(tmp_path):
    book, _, bars, run = _run(tmp_path)
    with pytest.raises(ValueError, match="不能超过标的数"):
        book.save(replace(PLAN, params={"lookback": 50, "top_n": 10}), bars,
                  title="不会保存", demo=True, sources=run.sources)
    assert book.runs(True) == [run]


def test_from_one_symbol_to_two_experiments_and_out_of_sample_tracking(tmp_path):
    book = Notebook(tmp_path)
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=60).run()
    assert not at.exception and not at.error
    at.button(key="desk_backtest").click().run()
    assert at.selectbox(key="lab_strategy_True").value == "ma_cross"
    assert len(at.multiselect[0].value) == 1
    at.text_input(key="lab_title_True").set_value("试验")
    at.number_input(key="lab_True_ma_cross_fast").set_value(10)
    at.button(key="lab_run").click().run()
    assert not at.exception and not at.error
    run, = book.runs(True)
    assert run.title == "试验" and run.plan.params == {"fast": 10, "slow": 60}
    assert run.plan.end == "2024-12-31"
    goto_page(at, "实验记录")
    at.button(key="lab_replay").click().run()
    assert any("一致" in t.value for t in at.toast)
    at.button(key="lab_copy").click().run()
    assert not at.exception and not at.error
    assert at.number_input(key="lab_True_ma_cross_fast").value == 10
    goto_page(at, "组合回测")
    at.number_input(key="lab_True_ma_cross_fast").set_value(15)
    at.button(key="lab_run").click().run()
    assert not at.exception and not at.error
    other, original = book.runs(True)
    assert original == run and other.plan.params["fast"] == 15
    goto_page(at, "实验记录")
    at.button(key="watch").click().run()
    assert not at.exception and not at.error
    assert book.monitors(True)[other.id].through == "2025-12-31"
    goto_page(at, "模拟跟踪")
    at.button(key="track_toggle").click().run()
    assert not book.monitors(True)[other.id].active and at.button(key="track_update").disabled
    report = app_module("experiments_ui")._export(other, book.result(other.id))
    with zipfile.ZipFile(io.BytesIO(report)) as archive:
        meta = json.loads(archive.read("experiment.json"))
        assert meta["experiment"]["demo"] and meta["metrics"] == other.metrics
        assert {"equity.csv", "trades.csv", "holdings.csv"} <= set(archive.namelist())
