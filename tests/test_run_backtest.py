import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from quant.backtest.portfolio import BacktestResult, Trade
from quant.config import load_settings
from quant.data.pipeline import prepare_bars
from quant.report.kline import StrategyView, run_marks
from tests.conftest import make_bars

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "run_backtest.py"
_SPEC = importlib.util.spec_from_file_location("run_backtest", _SCRIPT)
run_backtest = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(run_backtest)


def _trade(symbol="600519", action="buy"):
    return Trade(symbol=symbol, action=action, date=pd.Timestamp("2024-01-05"),
                 price=10.0, shares=100, commission=5.0)


def test_trades_csv_keeps_header_when_no_trades(tmp_path):
    path = tmp_path / "trades.csv"
    run_backtest.write_trades([], path)
    df = pd.read_csv(path)
    assert df.empty
    assert list(df.columns) == run_backtest.TRADE_COLUMNS


def test_trades_csv_columns_match_trade_fields(tmp_path):
    path = tmp_path / "trades.csv"
    run_backtest.write_trades([_trade()], path)
    filled = pd.read_csv(path, dtype={"symbol": str})
    assert list(filled.columns) == run_backtest.TRADE_COLUMNS
    assert filled["symbol"].tolist() == ["600519"]
    assert filled["commission"].tolist() == [5.0]

    empty_path = tmp_path / "empty.csv"
    run_backtest.write_trades([], empty_path)
    assert list(pd.read_csv(empty_path).columns) == list(filled.columns)


def test_no_trade_field_is_silently_dropped(tmp_path):
    sold = Trade(symbol="600519", action="sell", date=pd.Timestamp("2024-02-05"),
                 price=12.0, shares=100, commission=5.0, stamp=0.6,
                 pnl=190.0, holding_days=31, exit_reason="atr_stop")
    path = tmp_path / "trades.csv"
    run_backtest.write_trades([sold], path)
    got = pd.read_csv(path, dtype=str).iloc[0].to_dict()
    expected = {k: str(v) for k, v in vars(sold).items()} | {"date": "2024-02-05"}
    assert got == expected


_CFG_BODY = """
universe: ["600519"]
benchmark: "000300"
backtest: {start: "2026-01-05", capital: 5000000}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax:
    - {until: "2023-08-27", rate: 0.001}
    - {from: "2023-08-28", rate: 0.0005}
  slippage: 0.001
strategies: %s
"""


def _run_script(tmp_path, strategies_yaml, extra_args=()):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(_CFG_BODY % strategies_yaml, encoding="utf-8")
    # 缓存目录是相对路径，不换 cwd 的话会写进仓库自己的 data/cache。
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--config", str(cfg), *extra_args],
        capture_output=True, text=True, timeout=60, cwd=tmp_path)


def test_empty_strategies_aborts_before_network(tmp_path):
    proc = _run_script(tmp_path, "{}")
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, f"空策略表必须以非零码退出，实际 {proc.returncode}\n{out}"
    assert "策略" in out
    assert "login" not in out, "输出出现 baostock 登录横幅，说明守卫在联网之后"


def test_unknown_strategy_filter_aborts_before_network(tmp_path):
    proc = _run_script(tmp_path, "{ma_cross: {fast: 20, slow: 60}}",
                       extra_args=["--strategy", "ma_corss"])
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert "策略" in out
    assert "login" not in out


def test_equal_weight_hold_treats_pre_listing_share_as_cash():
    idx = pd.bdate_range("2024-01-01", periods=4)
    bars = {
        "A": pd.DataFrame({"adj_close": [100.0, 150.0, 150.0, 150.0]}, index=idx),
        "B": pd.DataFrame({"adj_close": [50.0, 50.0]}, index=idx[2:]),
    }
    got = run_backtest.equal_weight_hold(bars)
    # B 上市前按 1.0 的现金算：(1 + 1) / 2 = 1，(1.5 + 1) / 2 = 1.25，之后不变。
    assert got.tolist() == pytest.approx([1.0, 1.25, 1.25, 1.25])


def _fake_run_inputs():
    idx = pd.bdate_range("2024-01-02", periods=4)
    equity = pd.Series([100.0, 101.0, 102.0, 103.0], index=idx)
    result = BacktestResult(equity=equity, trades=[_trade()], skipped=[])
    bars = {"600519": prepare_bars(make_bars(
        [dict(date=d, open=10.0, high=11.0, low=9.0, close=10.5, volume=1e6, amount=1e7) for d in idx]))[0]}
    return result, bars, {"基准": equity.copy()}


def test_metrics_json_is_written_last_as_completion_marker(tmp_path, monkeypatch):
    result, bars, benchmarks = _fake_run_inputs()
    run_dir = tmp_path / "ma_cross_20260824_000000"

    def boom(self, *a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr("plotly.graph_objects.Figure.to_html", boom, raising=True)
    with pytest.raises(KeyboardInterrupt):
        run_backtest.write_run_outputs(run_dir, {"total_return": 0.1}, result,
                                       bars, benchmarks, snapshot={})
    assert not (run_dir / "metrics.json").exists(), \
        "被打断的半截目录不该有 metrics.json——完成标记必须最后写"


def test_write_run_outputs_writes_full_set(tmp_path):
    result, bars, benchmarks = _fake_run_inputs()
    run_dir = tmp_path / "run"
    run_backtest.write_run_outputs(run_dir, {"total_return": 0.1}, result, bars,
                                   benchmarks, snapshot={"capital": 5000000.0})
    for f in ("config_snapshot.json", "equity.csv", "trades.csv", "skipped.csv",
              "report.html", "metrics.json"):
        assert (run_dir / f).exists(), f"缺 {f}"
    assert json.loads((run_dir / "metrics.json").read_text(encoding="utf-8")) \
        == {"total_return": 0.1}
    assert json.loads((run_dir / "config_snapshot.json").read_text(encoding="utf-8")) \
        == {"capital": 5000000.0}
    assert '<body style="margin:0' in (run_dir / "report.html").read_text(encoding="utf-8"), \
        "嵌进面板的净值图会比上下的表格窄一圈"


def test_single_stock_charts_are_saved_only_when_asked_for(tmp_path):
    result, bars, benchmarks = _fake_run_inputs()
    off = tmp_path / "off"
    run_backtest.write_run_outputs(off, {"total_return": 0.1}, result, bars,
                                   benchmarks, snapshot={})
    assert list(off.glob("kline_*.html")) == []
    assert (off / "report.html").exists(), "净值报告仍要落（面板 iframe 内嵌它）"

    on = tmp_path / "on"
    views = {"600519": StrategyView("双均线交叉")}
    run_backtest.write_run_outputs(on, {"total_return": 0.1}, result, bars,
                                   benchmarks, snapshot={}, klines=views)
    [page] = on.glob("kline_*.html")
    html = page.read_text(encoding="utf-8")
    assert page.name == "kline_600519.html" and "600519 双均线交叉" in html
    [mark, *_] = run_marks(result.trades)
    assert mark.text in html, "没有标出这次回测的成交"


def test_config_snapshot_serializes_dates_and_costs(tmp_path):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(_CFG_BODY % "{ma_cross: {fast: 20, slow: 60}}", encoding="utf-8")
    snap = run_backtest.config_snapshot(load_settings(cfg))
    assert snap["universe"] == ["600519"]
    assert snap["benchmark"] == "000300"
    assert snap["start"] == "2026-01-05"
    assert snap["capital"] == 5000000.0
    assert snap["costs"]["commission_rate"] == 0.00025
    assert snap["costs"]["commission_min"] == 5.0
    assert snap["costs"]["slippage"] == 0.001
    assert snap["costs"]["stamp_tax"][0] == \
        {"rate": 0.001, "until": "2023-08-27", "frm": None}
    assert snap["strategies"] == {"ma_cross": {"fast": 20, "slow": 60}}
    json.dumps(snap, ensure_ascii=False)


def test_config_snapshot_carries_the_overlays(tmp_path):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(_CFG_BODY % "{ma_cross: {fast: 20, slow: 60}}"
                   + "overlays:\n  atr_stop: {enabled: true, n: 20, k: 3.0}\n"
                   + "  trend_filter: {enabled: true, n: 200}\n",
                   encoding="utf-8")
    snap = run_backtest.config_snapshot(load_settings(cfg))
    assert snap["overlays"] == {"trend_filter": {"enabled": True, "n": 200},
                                "atr_stop": {"enabled": True, "n": 20, "k": 3.0}}
    json.dumps(snap, ensure_ascii=False)


def test_equal_weight_hold_normalizes_each_symbol_to_one():
    idx = pd.bdate_range("2024-01-01", periods=3)
    bars = {
        "A": pd.DataFrame({"adj_close": [100.0, 110.0, 120.0]}, index=idx),
        "B": pd.DataFrame({"adj_close": [10.0, 10.0, 10.0]}, index=idx),
    }
    got = run_backtest.equal_weight_hold(bars)
    assert got.iloc[0] == pytest.approx(1.0)
    assert got.iloc[1] == pytest.approx((1.1 + 1.0) / 2)
    assert got.iloc[2] == pytest.approx((1.2 + 1.0) / 2)
