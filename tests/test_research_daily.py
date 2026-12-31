import os

import pandas as pd
import pytest

from quant import filelock
from quant.research import sources
from quant.research.daily import run_daily
from quant.research.engine import Plan
from quant.research.markets import Asset, MarketStore
from quant.research.notebook import Notebook
from scripts import run_research_daily as cli


STOCK = Asset("US", "XYZ", "stock")
ETF = Asset("US", "SPY", "etf")
HK = Asset("HK", "00700", "stock")
PLAN = Plan("tsmom", {"lookback": 1}, 1000., 0., 0., "daily", 1., "2024-01-02", "2024-01-03")


def _history():
    return pd.DataFrame({
        "date": ["2024-01-02", "2024-01-03", "2024-01-04"],
        "open": [10, 12, 20], "high": [11, 12, 20], "low": [10, 11, 10],
        "close": [10, 12, 10], "volume": [1500] * 3,
    })


def _watch(root, assets, title, *, active=True, demo=False):
    store, book = MarketStore(root), Notebook(root)
    run = book.save(PLAN, {a: store.load(a, demo) for a in assets}, title=title,
                    sources={a.key: store.source(a, demo) for a in assets}, demo=demo)
    book.watch(run, .2, active)
    return run


def test_offline_report_is_reproducible_and_excludes_demo_paused_or_broker_data(tmp_path, monkeypatch):
    store, book = MarketStore(tmp_path), Notebook(tmp_path)
    store.import_csv(STOCK, _history().to_csv(index=False).encode())
    track = _watch(tmp_path, [STOCK], "组合一")
    paused = _watch(tmp_path, [STOCK], "已暂停", active=False)
    demo = _watch(tmp_path, [Asset("US", "AAPL", "stock")], "合成实验", demo=True)
    monkeypatch.setattr(MarketStore, "refresh", lambda *a: pytest.fail("不能联网"))
    report = run_daily(tmp_path, offline=True)
    assert report.errors == []
    assert all(s in report.markdown for s in (
        "仅本地", "组合一", "行情至 **2024-01-04**", "模拟资产 500.00 USD", "最近一日 -50.00%",
        "累计 -50.00%", "已触发回撤提醒", "XYZ", "估算差额", "-500.00",
    ))
    assert "已暂停" not in report.markdown and "合成实验" not in report.markdown
    assert not book.monitors(False)[paused.id].metrics
    assert not book.monitors(True)[demo.id].metrics
    assert book.monitors(False)[track.id].breached
    latest = tmp_path / "output" / "research" / "latest.md"
    assert latest.read_text() == report.path.read_text() == report.markdown
    again = run_daily(tmp_path, offline=True)
    assert latest.read_text() == again.markdown
    assert again.path != report.path
    assert report.path.read_text() == report.markdown
    assert len(book.result(track.id, tracking=True).trades) == 1
    assert not list(latest.parent.glob("*.tmp"))


def test_only_yahoo_is_updated_and_failed_asset_blocks_related_strategies(tmp_path, monkeypatch):
    store, book = MarketStore(tmp_path), Notebook(tmp_path)
    monkeypatch.setattr(sources, "yahoo_bars", lambda *_: _history().iloc[:2])
    for asset in (STOCK, HK):
        store.refresh(asset)
    store.import_csv(ETF, _history().to_csv(index=False).encode())
    old = tmp_path / "data" / "cache" / "600000.parquet"
    old.parent.mkdir()
    old.write_bytes(b"untouched")
    blocked = _watch(tmp_path, [STOCK, ETF], "受限组合")
    independent = _watch(tmp_path, [HK], "独立组合")
    called = []

    def refresh(asset, start):
        called.append(asset)
        if asset == STOCK:
            raise ValueError("数据源不可达")
        return _history()

    monkeypatch.setattr(sources, "yahoo_bars", refresh)
    report = run_daily(tmp_path)
    assert set(called) == {STOCK, HK}
    assert old.read_bytes() == b"untouched"
    assert len(report.errors) == 2  # 更新失败一项，受影响的跟踪任务一项
    assert all(s in report.markdown for s in ("跳过该组合", "数据源不可达", "新增 1 根", "HKD"))
    assert "XYZ" in book.monitors(False)[blocked.id].error
    assert book.monitors(False)[blocked.id].through == PLAN.end
    assert book.monitors(False)[independent.id].through == "2024-01-04"
    monkeypatch.setattr(sources, "yahoo_bars", lambda *_: _history())
    assert not run_daily(tmp_path).errors
    assert book.monitors(False)[blocked.id].through == "2024-01-04"
    assert not book.monitors(False)[blocked.id].error


def test_offline_has_no_download_for_yahoo_and_waits_for_new_data(tmp_path, monkeypatch):
    store = MarketStore(tmp_path)
    monkeypatch.setattr(sources, "yahoo_bars", lambda *_: _history().iloc[:2])
    store.refresh(HK)
    _watch(tmp_path, [HK], "正文\n![图](https://example.org/)")
    monkeypatch.setattr(sources, "yahoo_bars", lambda *_: pytest.fail("不能联网"))
    report = run_daily(tmp_path, offline=True)
    assert not report.errors
    assert "等待 2024-01-03 之后的日线" in report.markdown
    assert "![图]" not in report.markdown
    assert "最近一日" not in report.markdown


def test_report_explains_which_asset_is_behind_and_clears_warning_after_catchup(tmp_path):
    store, book = MarketStore(tmp_path), Notebook(tmp_path)
    store.import_csv(ETF, _history().iloc[:2].to_csv(index=False).encode())
    store.import_csv(STOCK, _history().to_csv(index=False).encode())
    run = _watch(tmp_path, [ETF, STOCK], "等候更新")
    report = run_daily(tmp_path, offline=True)
    assert "SPY（2024-01-03）" in report.markdown
    assert not book.monitors(False)[run.id].metrics
    store.import_csv(ETF, _history().to_csv(index=False).encode())
    report = run_daily(tmp_path, offline=True)
    assert "SPY（2024-01-03）" not in report.markdown
    assert book.monitors(False)[run.id].through == "2024-01-04"
    assert not book.monitors(False)[run.id].warnings


def test_cli_exit_status_and_missing_source(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    assert cli.main(["--offline"]) == 0
    assert "盘后简报" in capsys.readouterr().out
    store = MarketStore(tmp_path)
    store.import_csv(ETF, _history().to_csv(index=False).encode())
    track = _watch(tmp_path, [ETF], "源缺失")
    store._path(ETF).rename(tmp_path / "moved.parquet")
    assert cli.main(["--offline"]) == 1
    assert f"组合 #{track.id}" in capsys.readouterr().err
    assert Notebook(tmp_path).monitors(False)[track.id].error


@pytest.mark.skipif(filelock.fcntl is None, reason="环境不支持进程锁")
def test_duplicate_trigger_rejected(tmp_path):
    lock = filelock.take(tmp_path / "output" / "research" / "daily.lock")
    try:
        with pytest.raises(RuntimeError, match="正在运行"):
            run_daily(tmp_path, offline=True)
        assert not (tmp_path / "output" / "research" / "latest.md").exists()
    finally:
        os.close(lock)
