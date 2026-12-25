import ast
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
import streamlit as st
from streamlit.proto.Block_pb2 import Block as BlockProto
from streamlit.testing.v1 import AppTest

from quant.report import fmt
from quant.runner import jobs
from tests.conftest import (APP_FILES, action_button_keys, app_module, copy_app, goto_page,
                            make_bars, sits_on_the_right, stub_navigation)

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "app" / "dashboard.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCAN_LOG = (FIXTURES / "market_scan_sample.log").read_text(encoding="utf-8")
PAGES = ["回测报告", "个股K线", "信号", "任务控制台"]
CONSOLE_JOBS = ("market_scan", "daily_signal", "backtest")

SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
TRADES_HEADER = ("symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n")
# 名字叫 REAL，其实是示例值；本项目的实测结果在 app/guide.py 的 FACTS 里。
REAL_METRICS = {"total_return": 1.161, "cagr": 0.0789, "max_drawdown": -0.3512,
                "sharpe": 0.9621, "n_trades": 243, "win_rate": 0.41975,
                "profit_factor": 1.34, "avg_holding_days": 12.5}


def _page(tmp_path: Path, page: str = "回测报告") -> AppTest:
    return goto_page(
        AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), page)


def _htmls(at: AppTest) -> list[str]:
    """theme.inject() 的 <style> 也走 st.html：不滤掉的话，CSS 里的类名会让「页面上有某个类」的断言永远成立。"""
    return [b for e in at.get("html")
            if not (b := e.proto.body).lstrip().startswith("<style>")]


def _blob(at: AppTest) -> str:
    return "\n".join(_htmls(at))


def _run_dir(root: Path, name: str = "ma_cross_20260826_112606", *,
             metrics: dict | None = None, trades: str = "",
             klines: tuple[str, ...] = ()) -> Path:
    run = root / "output" / name
    run.mkdir(parents=True, exist_ok=True)
    (run / "metrics.json").write_text(
        json.dumps(REAL_METRICS if metrics is None else metrics), encoding="utf-8")
    (run / "report.html").write_text("<html><body>报告</body></html>", encoding="utf-8")
    (run / "trades.csv").write_text(TRADES_HEADER + trades, encoding="utf-8")
    for sym in klines:
        (run / f"kline_{sym}.html").write_text("<html></html>", encoding="utf-8")
    return run


def _cache_bars(root: Path, symbol: str) -> None:
    cache = root / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    df = make_bars([
        {"date": f"2026-08-{d:02d}", "open": 10.0, "high": 11.0, "low": 9.5,
         "close": 10.5, "volume": 1000, "amount": 1e7} for d in (20, 21, 24, 25)
    ])
    df.to_parquet(cache / f"{symbol}.parquet")


def _fake_run(root: Path, job: str, status: str, *, log: str = "", exit_code=None,
              pid: int | None = None) -> None:
    runs = root / "output" / "runs"
    (runs / "logs").mkdir(parents=True, exist_ok=True)
    log_path = runs / "logs" / f"{job}.log"
    log_path.write_text(log, encoding="utf-8")
    started = datetime.now() - timedelta(minutes=15)
    (runs / f"{job}.json").write_text(json.dumps({
        "script": job, "run_id": f"{job}_20260825_100000_000",
        # running 时 pid 必须是活着的进程，否则 read_state 会把它改判成 failed，所以用测试进程自己的。
        "pid": os.getpid() if pid is None else pid,
        "argv": [sys.executable, "-u", jobs.JOBS[job].script],
        "log_path": str(log_path), "started_at": started.isoformat(timespec="seconds"),
        "status": status, "exit_code": exit_code,
        "finished_at": None if status == "running"
        else datetime.now().isoformat(timespec="seconds"),
    }, ensure_ascii=False), encoding="utf-8")


def _descend(block):
    yield block
    for child in getattr(block, "children", {}).values():
        yield from _descend(child)


def _keys_under(block) -> set[str]:
    return {k for e in _descend(block) if (k := getattr(e, "key", None))}


def _bodies_under(block) -> list[str]:
    return [b for e in _descend(block)
            if (b := getattr(getattr(e, "proto", None), "body", None))]


@pytest.mark.parametrize("page", PAGES)
def test_every_page_opens_with_a_page_head(tmp_path, page):
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    heads = [h for h in _htmls(at) if 'class="qd-head"' in h]
    assert len(heads) == 1, f"{page} 应有且仅有一个页头，实际 {len(heads)}"
    head = heads[0]
    assert f'class="qd-title">{page}<span class="qd-help-dot' in head, head
    assert "qd-sub" not in head, f"{page} 的页名旁又有常驻的说明小字了: {head}"
    tip = head.split('class="qd-help-tip">', 1)[1]
    assert len(tip.split("</span>", 1)[0]) > 10, f"{page} 页名后面的圆点里没有话: {head}"
    assert "**" not in head and "\n" not in head, f"{page} 的页头说明没渲染干净: {head}"


@pytest.mark.parametrize("page", PAGES)
def test_page_head_pill_says_idle_when_nothing_runs(tmp_path, page):
    at = _page(tmp_path, page)
    head = [h for h in _htmls(at) if 'class="qd-head"' in h][0]
    assert "qd-pill-idle" in head and "空闲" in head, head


@pytest.mark.parametrize("page", PAGES)
def test_page_head_pill_names_the_running_job(tmp_path, page):
    _fake_run(tmp_path, "market_scan", "running", log="[1800/3010] 信号 58 条\n")
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    head = [h for h in _htmls(at) if 'class="qd-head"' in h][0]
    assert "qd-pill-running" in head, head
    assert "全市场扫描" in head and "运行中" in head, head


@pytest.mark.parametrize("page", PAGES)
def test_page_head_pill_admits_when_the_state_is_unknown(tmp_path, page):
    runs = tmp_path / "output" / "runs"
    runs.mkdir(parents=True)
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    head = [h for h in _htmls(at) if 'class="qd-head"' in h][0]
    assert "未知" in head, head
    assert "空闲" not in head, head


def test_metric_grid_is_two_rows_of_four(tmp_path):
    _run_dir(tmp_path)
    at = _page(tmp_path)
    assert not at.exception, at.exception
    quarter = [c for c in at.get("column")
               if abs(c.proto.weight - 0.25) < 1e-6
               and any('class="qd-metric"' in b for b in _bodies_under(c))]
    assert len(quarter) == len(fmt.METRIC_LABELS) == 8, \
        f"应是 2×4 = 8 个等宽指标卡列，实际 {len(quarter)}"


def test_every_metric_is_rendered_as_our_own_card(tmp_path):
    _run_dir(tmp_path)
    at = _page(tmp_path)
    blob = _blob(at)
    for key, label in fmt.METRIC_LABELS.items():
        assert f'class="qd-metric-label">{label}<' in blob, f"缺 {label} 卡"
    assert blob.count('class="qd-metric-value"') == 8, "八项指标应各出一张卡"
    sharpe = next(h for h in re.findall(r'<div class="qd-metric-label">.*?</div>', blob, re.S)
                  if "夏普比率" in h)
    assert "无风险利率为 0" in sharpe and "qd-help-end" in sharpe, \
        f"夏普按无风险利率 0 算，要在它的「？」里说；它在最右一列，提示框要往左展开: {sharpe}"
    assert at.metric == [], "指标卡已改成 .qd-metric，不该再有 st.metric"


def test_total_return_is_red_and_drawdown_is_green(tmp_path):
    _run_dir(tmp_path)
    at = _page(tmp_path)
    blob = _blob(at)
    assert f'style="color: {fmt.UP}">116.10%' in blob, blob
    assert f'style="color: {fmt.DOWN}">-35.12%' in blob, blob


def test_non_directional_metrics_have_no_color(tmp_path):
    _run_dir(tmp_path)
    blob = _blob(_page(tmp_path))
    assert 'class="qd-metric-value">0.96<' in blob, blob
    assert 'class="qd-metric-value">41.98%<' in blob, blob


def test_negative_total_return_turns_green(tmp_path):
    _run_dir(tmp_path, metrics={"total_return": -0.2, "n_trades": 3})
    blob = _blob(_page(tmp_path))
    assert f'style="color: {fmt.DOWN}">-20.00%' in blob, blob


def test_trade_count_still_renders_as_an_integer(tmp_path):
    _run_dir(tmp_path)
    assert 'class="qd-metric-value">243<' in _blob(_page(tmp_path))


def test_missing_metrics_show_a_dash_not_none(tmp_path):
    _run_dir(tmp_path, metrics={"n_trades": 0, "win_rate": None})
    blob = _blob(_page(tmp_path))
    assert f'class="qd-metric-value">{fmt.MISSING}<' in blob
    assert "None" not in blob and "nan" not in blob


def _captured_tables(tmp_path, page, monkeypatch) -> list[tuple]:
    """渲染后再从 AppTest 读回来的只是一张普通表，看不到 Styler 和 column_config，只能在调用处截。"""
    import importlib.util

    calls: list[tuple] = []
    monkeypatch.delitem(sys.modules, "theme", raising=False)
    stub_navigation(monkeypatch, page)
    monkeypatch.setattr(st, "dataframe", lambda data, *a, **k: calls.append((data, k)))
    monkeypatch.setattr(st, "plotly_chart", lambda *a, **k: None)
    spec = importlib.util.spec_from_file_location(
        f"dashboard_tables_{page}", copy_app(tmp_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return calls


def test_trades_table_carries_the_column_config(tmp_path, monkeypatch):
    _run_dir(tmp_path, trades="000333,buy,2016-04-05,10.0,100,5.0,0.0,,\n")
    tables = _captured_tables(tmp_path, "回测报告", monkeypatch)
    data, kwargs = next((d, k) for d, k in tables if "symbol" in d.columns)
    assert kwargs["width"] == "stretch"
    assert set(kwargs["column_config"]) == {*fmt.trades_column_config(), "K线"}
    assert data["symbol"].tolist() == ["000333"], "前导零仍不许被吃掉"


def test_report_html_is_embedded_between_metrics_and_trades(tmp_path):
    _run_dir(tmp_path)
    at = _page(tmp_path)
    assert len(at.get("iframe")) == 1, "回测报告页应恰好嵌一次 report.html"


def test_signal_table_shows_direction_in_chinese_not_buy_sell(tmp_path):
    sig = tmp_path / "output" / "signals"
    sig.mkdir(parents=True)
    (sig / "2026-08-25.csv").write_text(
        "date,symbol,strategy,action,close\n"
        "2026-08-25,000333,ma_cross,BUY,10.0\n2026-08-25,600519,donchian,SELL,1500.0\n",
        encoding="utf-8")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    shown = at.get("dataframe")[0].value
    assert shown["action"].tolist() == ["买入", "卖出"], shown["action"].tolist()
    assert shown["strategy"].tolist() == ["双均线交叉", "唐奇安通道突破"]
    assert (sig / "2026-08-25.csv").read_text(encoding="utf-8").count("BUY") == 1, "文件本身不动"


def test_runs_overview_is_arrow_compatible_when_only_some_runs_have_a_snapshot(tmp_path):
    import json

    import pyarrow as pa

    new = _run_dir(tmp_path, name="ma_cross_20260905_100000")
    (new / "config_snapshot.json").write_text(
        json.dumps({"universe": ["600519", "000333"], "overlays": {}}), encoding="utf-8")
    _run_dir(tmp_path, name="donchian_20260826_112606")
    at = _page(tmp_path, "回测报告")
    assert not at.exception, at.exception
    overview = at.get("dataframe")[0].value
    assert set(overview["股票"]) == {"A 组 · 2 只", fmt.MISSING}, overview["股票"].tolist()
    assert all(isinstance(v, str) for v in overview["股票"])
    pa.Table.from_pandas(overview)


def test_symbol_selector_shows_code_and_name(tmp_path):
    _run_dir(tmp_path, klines=("600519",))
    _cache_bars(tmp_path, "600519")
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-25.csv").write_text(
        SCAN_HEADER + "2026-08-25,600519,贵州茅台,donchian,1500.0,1.2,5e8,2.0\n",
        encoding="utf-8")
    at = _page(tmp_path, "个股K线")
    assert not at.exception, at.exception
    options = at.selectbox(key="kline_symbol").options
    assert "600519 贵州茅台" in options, options


def test_symbol_selector_falls_back_to_the_bare_code(tmp_path):
    _run_dir(tmp_path, klines=("600519",))
    _cache_bars(tmp_path, "600519")
    at = _page(tmp_path, "个股K线")
    assert not at.exception, at.exception
    options = at.selectbox(key="kline_symbol").options
    assert list(options) == ["600519"], options


def test_kline_page_summarises_trades_of_this_symbol(tmp_path):
    _run_dir(tmp_path, trades="600519,buy,2016-04-05,10.0,100,5.0,0.0,,\n"
                              "600519,sell,2016-06-05,12.0,100,5.0,1.2,195.0,61\n",
             klines=("600519",))
    _cache_bars(tmp_path, "600519")
    at = _page(tmp_path, "个股K线")
    at = at.selectbox(key="kline_run").select_index(0).run()
    assert not at.exception, at.exception
    blob = _blob(at)
    assert '>成交笔数</div><div class="qd-metric-value">2<' in blob, blob
    assert f'>已平仓盈亏</div><div class="qd-metric-value" style="color: {fmt.UP}">195' \
        in blob, f"盈亏为正应上红: {blob}"


def test_the_profit_card_on_the_kline_page_is_wider_than_the_counts(tmp_path):
    _run_dir(tmp_path, trades="600519,buy,2016-04-05,10.0,100,5.0,0.0,,\n", klines=("600519",))
    _cache_bars(tmp_path, "600519")
    at = _page(tmp_path, "个股K线")
    at = at.selectbox(key="kline_run").select_index(0).run()
    assert not at.exception, at.exception
    cards = {label: c.proto.weight for c in at.get("column") for b in _bodies_under(c)
             for label in ("成交笔数", "买入笔数", "卖出笔数", "已平仓盈亏") if f">{label}</div>" in b}
    assert len(cards) == 4, cards
    # 1024 宽的窗口里四栏等宽的话，每栏只放得下七个字，盈亏常有八九个。
    assert cards["已平仓盈亏"] >= 1.5 * max(v for k, v in cards.items() if k != "已平仓盈亏") - 1e-6, cards


def test_kline_summary_of_an_open_position_shows_no_fake_zero(tmp_path):
    _run_dir(tmp_path, trades="600519,buy,2016-04-05,10.0,100,5.0,0.0,,\n",
             klines=("600519",))
    _cache_bars(tmp_path, "600519")
    at = _page(tmp_path, "个股K线")
    at = at.selectbox(key="kline_run").select_index(0).run()
    assert not at.exception, at.exception
    blob = _blob(at)
    assert f'>已平仓盈亏</div><div class="qd-metric-value">{fmt.MISSING}<' in blob, blob
    assert '>已平仓盈亏</div><div class="qd-metric-value">0<' not in blob, blob


def test_kline_page_offers_day_week_month_year(tmp_path):
    import json

    _run_dir(tmp_path, klines=("600519",))
    _cache_bars(tmp_path, "600519")
    at = _page(tmp_path, "个股K线")
    assert not at.exception, at.exception
    freq = at.button_group(key="kline_freq")
    assert list(freq.options) == ["日K", "周K", "月K", "年K"]
    assert freq.value == "D"
    span = at.button_group(key="kline_span")
    assert list(span.options) == ["120 根", "250 根", "500 根", "全部"]
    assert span.value == "120", "默认只画最近 120 根：一次画全部就是「太细太密」"
    assert len(_kline_components(at)) == 1
    at = span.set_value("all").run()
    assert not at.exception, at.exception
    at = freq.set_value("W").run()
    assert not at.exception, at.exception
    spec = _kline_args(at)["spec"]
    candles = [tr for tr in spec["data"] if tr["type"] == "candlestick"][0]
    # 行情是 08-20、21（周四、五）和 08-24、25（周一、二），周 K 正好两根。
    assert len(candles["x"]) == 2, candles["x"]


def _kline_components(at: AppTest) -> list:
    return [e for e in at.get("component_instance")
            if e.proto.component_name.endswith(".tape_kline")]


def _kline_args(at: AppTest) -> dict:
    import json
    return json.loads(_kline_components(at)[0].proto.json_args)


def test_kline_page_enables_scroll_zoom_and_explains_the_gestures(tmp_path):
    _run_dir(tmp_path, klines=("600519",))
    _cache_bars(tmp_path, "600519")
    at = _page(tmp_path, "个股K线")
    assert not at.exception, at.exception
    args = _kline_args(at)
    assert args["config"].get("scrollZoom") is True, args["config"]
    assert args["config"].get("responsive") is True
    head = [h for h in _htmls(at) if 'class="qd-head"' in h][0]
    tip = head.split('class="qd-help-tip">', 1)[1]
    assert "双指" in tip and "双击" in tip and "▲" in tip, tip
    captions = " ".join(c.value for c in at.caption)
    assert "双指" not in captions and "▲" not in captions, captions


def test_kline_page_does_not_use_st_plotly_chart(tmp_path):
    _run_dir(tmp_path, klines=("600519",))
    _cache_bars(tmp_path, "600519")
    at = _page(tmp_path, "个股K线")
    assert not at.exception, at.exception
    assert at.get("plotly_chart") == [], "K 线又走回 st.plotly_chart 了"
    args = _kline_args(at)
    assert args["plotly_js"].startswith("../") and args["plotly_js"].endswith("/plotly.min.js")
    assert args["height"] == 640 and args["bg"]
    assert [tr["type"] for tr in args["spec"]["data"]][0] == "candlestick"


def test_kline_page_still_reports_a_missing_cache_clearly(tmp_path):
    _run_dir(tmp_path, klines=("600519",))
    _cache_bars(tmp_path, "000333")
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    at.query_params["symbol"] = "600519"
    at = goto_page(at, "个股K线")
    assert not at.exception, at.exception
    assert any("600519" in w.value for w in at.warning), [w.value for w in at.warning]


def test_scan_table_gets_column_config_and_direction_colors(tmp_path, monkeypatch):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-25.csv").write_text(
        SCAN_HEADER + "2026-08-25,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n",
        encoding="utf-8")
    (data, kwargs), = _captured_tables(tmp_path, "信号", monkeypatch)
    assert set(kwargs["column_config"]) == (
        set(fmt.scan_column_config()) | {app_module("journal_ui").RECORD_COLUMN,
                                         app_module("chart_link").COLUMN})
    data._compute()
    column = data.data.columns.get_loc("pct_chg")
    assert dict(data.ctx[(0, column)]) == {"color": fmt.DOWN}, "跌 -5.09% 应是绿的"
    assert data.data["symbol"].tolist() == ["000020"], "前导零仍不许被吃掉"


def test_signal_table_gets_the_signal_column_config(tmp_path, monkeypatch):
    sig = tmp_path / "output" / "signals"
    sig.mkdir(parents=True)
    (sig / "2026-08-25.csv").write_text(
        "date,symbol,strategy,action,close\n2026-08-25,000333,ma_cross,buy,10.0\n",
        encoding="utf-8")
    (data, kwargs), = _captured_tables(tmp_path, "信号", monkeypatch)
    assert set(kwargs["column_config"]) == (
        set(fmt.signal_column_config()) | {app_module("journal_ui").RECORD_COLUMN,
                                           app_module("chart_link").COLUMN})
    assert data.data["symbol"].tolist() == ["000333"]


def test_scan_block_title_is_a_serif_section_with_the_date(tmp_path):
    scan = tmp_path / "output" / "scan"
    scan.mkdir(parents=True)
    (scan / "2026-08-21.csv").write_text(
        SCAN_HEADER + "2026-08-21,000020,深华发A,ma_cross,11.74,-5.09,2.9e8,4.22\n",
        encoding="utf-8")
    at = _page(tmp_path, "信号")
    assert not at.exception, at.exception
    sections = [h for h in _htmls(at) if 'class="qd-section"' in h]
    assert any("2026-08-21" in s for s in sections), sections


def test_no_column_holds_a_whole_card(tmp_path):
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    for name in CONSOLE_JOBS:  # 卡片不在的话，下面的「不在同一列」恒成立
        assert at.button(f"start_{name}") and at.button(f"rerun_{name}"), name
    for col in at.get("column"):
        keys = _keys_under(col)
        for name in CONSOLE_JOBS:
            assert not {f"start_{name}", f"rerun_{name}"} <= keys, \
                f"「{jobs.JOBS[name].label}」整张卡片被塞进了一个列里: {sorted(keys)}"


def test_the_backtest_card_sits_in_its_own_zone_below_the_pipeline(tmp_path):
    at = _page(tmp_path, "任务控制台")
    order = [k if (k := getattr(e, "key", None)) else
             (getattr(getattr(e, "proto", None), "body", None) or "")
             for e in _descend(at.main)]

    def first(needle: str) -> int:
        hits = [i for i, item in enumerate(order) if needle in item]
        assert hits, f"页面上找不到 {needle!r}"
        return hits[0]

    assert first("start_market_scan") < first("start_daily_signal") < first("研究工具") \
        < first("start_backtest"), "回测应在「研究工具」区标题之下、两张流水线卡片之后"


def test_card_title_carries_a_status_pill(tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log="[1800/3010] 信号 58 条\n")
    at = _page(tmp_path, "任务控制台")
    titles = [h for h in _htmls(at) if 'class="qd-task-title"' in h]
    assert len(titles) == len(CONSOLE_JOBS), titles
    scan = next(t for t in titles if f'>{jobs.JOBS["market_scan"].label}<' in t)
    assert "qd-pill-running" in scan, scan
    assert at.subheader == [], "卡片标题是我们自己包的 .qd-task-title，不该再有 st.subheader"


def test_failed_card_pill_is_red_and_carries_the_exit_code(tmp_path):
    _fake_run(tmp_path, "backtest", "failed", exit_code=3, log="Traceback\n")
    blob = _blob(_page(tmp_path, "任务控制台"))
    assert "qd-pill-failed" in blob and "退出码 3" in blob, blob


def test_stopped_card_pill_is_grey_not_red(tmp_path):
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15, log=SCAN_LOG[:200])
    blob = _blob(_page(tmp_path, "任务控制台"))
    assert "qd-pill-idle" in blob and "已停止" in blob, blob
    assert "qd-pill-failed" not in blob, blob


def test_tampered_status_in_the_state_file_is_escaped(tmp_path):
    _fake_run(tmp_path, "backtest", "<img src=x onerror=alert(1)>")
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    blob = _blob(at)
    assert "<img" not in blob, blob
    assert "&lt;img" in blob, blob


def test_progress_is_split_into_headline_and_detail(tmp_path):
    _fake_run(tmp_path, "market_scan", "running",
              log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    bars = at.get("progress")
    assert len(bars) == 1, f"运行中且有 current/total 时应有一个进度条，实际 {len(bars)}"
    text = bars[0].proto.text
    assert text == "扫描中，1800/3010（60%）", text
    details = [c.value for c in at.main.caption]
    assert any("已用" in d and "预计剩余" in d and "信号 58 条" in d for d in details), details


def test_stopped_run_shows_no_eta_in_any_line(tmp_path):
    _fake_run(tmp_path, "market_scan", "stopped", exit_code=-15,
              log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    bars = at.get("progress")
    assert len(bars) == 1, "停在 60% 也该看得见停在哪儿"
    everything = " ".join([bars[0].proto.text, *(c.value for c in at.main.caption)])
    assert "1800/3010" in everything and "已用" in everything, everything
    assert "预计剩余" not in everything, f"任务已停止却还在报 ETA: {everything}"
    assert "扫描中" not in everything, f"任务已停止却还说「扫描中」: {everything}"
    assert at.get("status") == [], "已终止的任务不该再转圈"


def _fixed_height_containers(tree: ast.AST) -> list[ast.With]:
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            call = item.context_expr
            if (isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "container"
                    and any(kw.arg == "height" and not (isinstance(kw.value, ast.Constant)
                                                         and isinstance(kw.value.value, str))
                            for kw in call.keywords)):
                out.append(node)
    return out


def test_log_boxes_have_a_fixed_height(tmp_path):
    """AppTest 看不到 st.code 的高度（它的 proto 里没有这一项），只能在源码里查。"""
    seen = 0
    for p in APP_FILES:
        tree = ast.parse(p.read_text(encoding="utf-8"))
        boxed = {id(n) for w in _fixed_height_containers(tree) for n in ast.walk(w)}
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "code"):
                continue
            seen += 1
            heights = [kw.value for kw in call.keywords if kw.arg == "height"]
            assert heights, f"{p.name} L{call.lineno} 的 st.code 没给 height（日志区会无限长）"
            grows = isinstance(heights[0], ast.Constant) and heights[0].value == "content"
            assert not grows or id(call) in boxed, \
                f"{p.name} L{call.lineno} 的 st.code 随内容长，外面却没有定高的容器"
    assert seen, "面板里没有 st.code 调用？日志区没了"


def test_the_log_tail_follows_the_newest_line(tmp_path):
    _fake_run(tmp_path, "market_scan", "running", log="\n".join(SCAN_LOG.splitlines()[:20]))
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    ui = app_module("ui")
    followers = [b for b in _descend(at.main)
                 if getattr(b, "type", "") == "flex_container" and b.proto.autoscroll]
    assert len(followers) == 1, f"日志尾部应恰好有一个自动滚到底的容器，实际 {len(followers)} 个"
    assert followers[0].proto.height_config.pixel_height == ui.LOG_BOX_HEIGHT, \
        "自动滚动只在定高的容器里才生效"
    codes = [e.value for e in _descend(followers[0]) if getattr(e, "type", "") == "code"]
    assert len(codes) == 1 and codes[0].endswith("[1800/3010] 信号 58 条，失败 0 只，耗时 673s"), codes


def test_console_metric_cards_replace_st_metric(tmp_path):
    for name in ("ma_cross_20260826_112606", "donchian_20260826_112606"):
        _run_dir(tmp_path, name, metrics={"n_trades": 243})
    _fake_run(tmp_path, "backtest", "success", exit_code=0,
              log=(FIXTURES / "backtest_sample.log").read_text(encoding="utf-8"))
    at = _page(tmp_path, "任务控制台")
    assert not at.exception, at.exception
    assert _blob(at).count('class="qd-metric-value">243<') == 2, \
        "两个策略的报告目录各出一组指标卡"
    assert at.metric == []


@pytest.mark.parametrize("files", [
    ["metrics.json"],
    ["metrics.json", "report.html"],
], ids=["只有metrics", "缺trades"])
def test_half_written_run_dir_still_gets_the_friendly_hint(tmp_path, files):
    run = tmp_path / "output" / "ma_cross_20260824_151600"
    run.mkdir(parents=True)
    for f in files:
        (run / f).write_text('{"n_trades": 1}' if f.endswith("json") else "<html></html>",
                             encoding="utf-8")
    for page in ("回测报告", "个股K线"):
        at = _page(tmp_path, page)
        assert not at.exception, f"{page} 被半截目录（{files}）崩了: {at.exception}"
        assert at.info, f"{page} 应显示'暂无回测结果'提示"


def test_truncated_metrics_json_still_says_delete_the_dir(tmp_path):
    run = tmp_path / "output" / "ma_cross_20260824_151600"
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"total_return": 0.48', encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "trades.csv").write_text(TRADES_HEADER, encoding="utf-8")
    at = _page(tmp_path)
    assert not at.exception, at.exception
    errors = [e.value for e in at.error]
    assert any("重跑" in e and "删掉" in e and run.name in e for e in errors), errors


def test_empty_output_still_guides_the_user(tmp_path):
    for page in PAGES:
        at = _page(tmp_path, page)
        assert not at.exception, f"{page}: {at.exception}"


def _ui_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("qd_ui_symbols", ROOT / "app" / "ui.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qd_ui_symbols"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_run_symbols_prefers_the_config_snapshot(tmp_path):
    ui_mod = _ui_module()
    run = tmp_path / "ma_cross_20260902_120000"
    run.mkdir()
    (run / "config_snapshot.json").write_text(
        json.dumps({"universe": ["601899", "000333", "600519"]}), encoding="utf-8")
    assert ui_mod.run_symbols(run) == ["000333", "600519", "601899"]


def test_run_symbols_falls_back_to_kline_filenames_for_old_runs(tmp_path):
    ui_mod = _ui_module()
    run = tmp_path / "old_run"
    run.mkdir()
    (run / "kline_600519.html").write_text("<html></html>", encoding="utf-8")
    (run / "kline_000333.html").write_text("<html></html>", encoding="utf-8")
    assert ui_mod.run_symbols(run) == ["000333", "600519"]

    (run / "config_snapshot.json").write_text("{ broken", encoding="utf-8")
    assert ui_mod.run_symbols(run) == ["000333", "600519"], "快照损坏时该退回文件名"


def test_run_symbols_returns_empty_rather_than_inventing_one(tmp_path):
    ui_mod = _ui_module()
    run = tmp_path / "empty_run"
    run.mkdir()
    assert ui_mod.run_symbols(run) == []


HELP_CENTER = "帮助中心"
NON_MANUAL_PAGES = ["市场概览", "任务控制台", "信号", "记账", "持仓与盈亏", "信号池", "回测报告", "个股K线"]


@pytest.mark.parametrize("page", NON_MANUAL_PAGES)
def test_every_page_has_a_help_center_link_on_its_title_row(tmp_path, page):
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    links = [el for el in at.get("page_link") if el.proto.label == HELP_CENTER]
    assert len(links) == 1, [el.proto.label for el in at.get("page_link")]
    assert links[0].proto.page == "guide", links[0].proto
    cols = at.get("column")
    head_cols = [c for c in cols if any('class="qd-head"' in b for b in _bodies_under(c))]
    link_cols = [c for c in cols if any(getattr(e, "proto", None) is links[0].proto for e in _descend(c))]
    assert len(head_cols) == 1 and len(link_cols) == 1, (len(head_cols), len(link_cols))
    assert abs(head_cols[0].proto.weight - 0.8) < 1e-6, head_cols[0].proto.weight
    assert abs(link_cols[0].proto.weight - 0.2) < 1e-6, link_cols[0].proto.weight
    # 光看栏宽不够：链接挪到页头下面另开一组 [4, 1] 也满足，所以还要确认两者在同一组分栏里。
    rows = [list(b.children.values()) for b in _descend(at._tree)
            if getattr(b, "children", None)
            and all(getattr(k, "type", None) == "column" for k in b.children.values())
            and any('class="qd-head"' in x for x in _bodies_under(b))
            and any(getattr(e, "proto", None) is links[0].proto for e in _descend(b))]
    assert len(rows) == 1 and rows[0][0] is head_cols[0] and rows[0][1] is link_cols[0], len(rows)
    assert head_cols[0].gap == "small", head_cols[0].gap
    assert head_cols[0].proto.vertical_alignment == BlockProto.Column.VerticalAlignment.TOP, \
        head_cols[0].proto
    box = [e for e in _descend(link_cols[0]) if type(e).__name__ == "Block"]
    assert box and box[0].proto.flex_container.justify == BlockProto.FlexContainer.Justify.JUSTIFY_END, \
        [b.proto for b in box]


@pytest.mark.parametrize("page", NON_MANUAL_PAGES + ["使用说明", "读懂回测", "边界与安全"])
def test_page_head_lead_is_plain_text(tmp_path, page):
    at = _page(tmp_path, page)
    head = [h for h in _htmls(at) if 'class="qd-head"' in h][0]
    assert "**" not in head, head


_GLYPHS = "▶⏹■↻↶＋−+✔✓↓⬇"


def _leading_text(label: ast.expr) -> str | None:
    if isinstance(label, ast.Constant) and isinstance(label.value, str):
        return label.value
    if isinstance(label, ast.JoinedStr) and label.values \
            and isinstance(label.values[0], ast.Constant):
        return str(label.values[0].value)
    return None


def test_buttons_carry_icons_as_icons_not_as_leading_characters():
    seen = 0
    for p in APP_FILES:
        for call in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            # 只看得见写成字面量的文字：两个导出按钮的文字是变量，由 test_dashboard_journal 核对。
            if not (isinstance(call, ast.Call)
                    and getattr(call.func, "attr", "") in ("button", "download_button")
                    and call.args):
                continue
            seen += 1
            text = _leading_text(call.args[0])
            assert not (text and text[0] in _GLYPHS), \
                f"{p.name} L{call.lineno}: 按钮文字以字符图标开头 {text!r}，改用 icon="
    assert seen >= 10, f"只扫到 {seen} 个按钮调用，像是扫描本身出了问题"


FUNCTION_PAGES = ["市场概览", "任务控制台", "信号", "信号池", "记账", "持仓与盈亏", "回测报告", "个股K线"]


def _with_settings(tmp_path: Path) -> Path:
    """没有 settings.yaml 的话，「记账」页不给录入表单、「信号池」页整页降级，按钮一个都数不到，检查就是空跑。"""
    import shutil
    (tmp_path / "config").mkdir(exist_ok=True)
    shutil.copy(ROOT / "config" / "settings.yaml", tmp_path / "config" / "settings.yaml")
    return tmp_path


@pytest.mark.parametrize("page", FUNCTION_PAGES)
def test_every_action_button_sits_on_the_right(tmp_path, page):
    at = _page(_with_settings(tmp_path), page)
    assert not at.exception, at.exception
    for key in action_button_keys(at):
        assert sits_on_the_right(at, key), f"{page} 页的按钮 {key} 不在右边"


def test_the_button_sweep_really_sees_the_buttons(tmp_path):
    _with_settings(tmp_path)
    seen = {page: action_button_keys(_page(tmp_path, page))
            for page in ("市场概览", "任务控制台", "信号", "信号池", "记账")}
    assert seen["市场概览"] == ["home_breadth_start"], seen
    assert seen["信号池"] == ["universe_load_pool"], seen
    assert seen["信号"] == ["bar_start_daily_signal", "bar_start_market_scan"], seen
    assert {"trial_market_scan", "start_market_scan", "rerun_market_scan",
            "start_backtest", "rerun_backtest"} <= set(seen["任务控制台"]), seen
    assert {"journal_submit", "journal_other_submit", "journal_restore"} <= set(seen["记账"]), seen


def test_the_right_side_check_can_tell_left_from_right(tmp_path):
    at = _page(_with_settings(tmp_path), "记账")
    assert sits_on_the_right(at, "journal_submit")
    assert not sits_on_the_right(at, "journal_symbol"), "第一栏里的输入框不该算靠右"
    assert not sits_on_the_right(at, "journal_kind"), "直接放在卡片里的切换不该算靠右"


@pytest.mark.parametrize("page, job, stop_key", [
    ("任务控制台", "market_scan", "stop_market_scan"),
    ("信号", "market_scan", "bar_stop_market_scan"),
    ("回测报告", "backtest", "bar_stop_backtest"),
    ("市场概览", "market_breadth", "home_breadth_stop"),
])
def test_the_stop_button_sits_right_of_the_progress_wherever_a_job_runs(tmp_path, page, job, stop_key):
    _fake_run(tmp_path, job, "running", log="login success!\n")
    at = _page(tmp_path, page)
    assert not at.exception, at.exception
    assert stop_key in action_button_keys(at), action_button_keys(at)
    assert sits_on_the_right(at, stop_key), f"{page} 页的「停止」不在右边"
    stop = at.button(stop_key)
    assert stop.label == "停止" and stop.proto.icon == ":material/stop:"
    guide = app_module("guide")
    assert stop.proto.help == guide.stop_help(job) and guide.CONSOLE_BACKGROUND_NOTE in stop.proto.help


def _layout_left_column_right_aligned():
    import streamlit as st
    left, right = st.columns([1, 3])
    with left.container(horizontal=True, horizontal_alignment="right"):
        st.button("x", key="k")
    right.write("右边还有四分之三")


def _layout_two_right_aligned_columns():
    import streamlit as st
    a, b = st.columns([1, 1])
    with a.container(horizontal=True, horizontal_alignment="right"):
        st.button("mid", key="mid")
    with b.container(horizontal=True, horizontal_alignment="right"):
        st.button("end", key="end")


def _layout_narrow_column_in_the_left_half():
    import streamlit as st
    left, right = st.columns([1, 1])
    _bar, stop = left.columns([5, 1])
    stop.button("stop", key="stop")
    right.write("右半边")


def _layout_the_shapes_the_panel_uses():
    import streamlit as st
    with st.container(horizontal=True, horizontal_alignment="right"):
        st.button("plain", key="plain")
    with st.container(horizontal=True, horizontal_alignment="right"):
        with st.container(horizontal=True, width="content"):
            st.button("grouped", key="grouped")
    _bar, stop = st.columns([5, 1])
    stop.button("narrow", key="narrow")
    _a, b = st.columns(2)
    _c, d = b.columns(2)
    with d.container(horizontal=True, horizontal_alignment="right"):
        st.button("nested", key="nested")
    with st.container(border=True):
        st.button("bare", key="bare")
    with st.container(horizontal=True):
        st.button("leftrow", key="leftrow")
    _wide, also = st.columns([1, 1])
    also.button("widecol", key="widecol")


@pytest.mark.parametrize("layout, key, expected", [
    (_layout_left_column_right_aligned, "k", False),
    (_layout_two_right_aligned_columns, "mid", False),
    (_layout_two_right_aligned_columns, "end", True),
    (_layout_narrow_column_in_the_left_half, "stop", False),
    (_layout_the_shapes_the_panel_uses, "plain", True),
    (_layout_the_shapes_the_panel_uses, "grouped", True),
    (_layout_the_shapes_the_panel_uses, "narrow", True),
    (_layout_the_shapes_the_panel_uses, "nested", True),
    (_layout_the_shapes_the_panel_uses, "bare", False),
    (_layout_the_shapes_the_panel_uses, "leftrow", False),
    (_layout_the_shapes_the_panel_uses, "widecol", False),
])
def test_sits_on_the_right_tells_right_from_not_right(layout, key, expected):
    at = AppTest.from_function(layout).run()
    assert not at.exception, at.exception
    assert sits_on_the_right(at, key) is expected
