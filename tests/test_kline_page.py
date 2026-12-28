import json
import re
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant.config import Costs, StampTaxRule, load_settings
from quant.data.cache import BarCache
from quant.data.symbols import save_symbols
from quant.journal import schema, store
from quant.report import fmt, palette
from tests.conftest import (app_module, click_row_button, copy_app, element_path, element_slot,
                            goto_page, make_bars, select_in_table, sits_on_the_right)

ROOT = Path(__file__).resolve().parent.parent
PAGE = "个股K线"
DAYS = pd.bdate_range("2026-01-05", periods=90)
LAST = DAYS[-1]
COSTS = Costs(commission_rate=0.00025, commission_min=5.0, slippage=0.001,
              stamp_tax=(StampTaxRule(rate=0.0005),))
SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
SIGNAL_HEADER = "date,symbol,strategy,action,close\n"
TRADES_HEADER = "symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n"
CROSS_LINES = ["20 日均线", "60 日均线", "200 日均线", "ATR 止损"]
CHANNEL_LINES = ["进场通道（20 日）", "离场通道（10 日）", "200 日均线", "ATR 止损"]


def _config(root: Path, universe=("600519",), text=None) -> None:
    from quant.config_edit import replace_universe_block
    path = root / "config" / "settings.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    real = (ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    path.write_text(replace_universe_block(real, universe) if text is None else text,
                    encoding="utf-8")


def _save_bars(root: Path, df: pd.DataFrame, *symbols: str) -> None:
    cache = root / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    for s in symbols:
        df.to_parquet(cache / f"{s}.parquet")


def _bars(root: Path, *symbols: str) -> None:
    _save_bars(root, make_bars([{"date": d, "open": 10.0, "high": 11.0, "low": 9.5, "close": 10 + i * 0.01,
                                 "volume": 1_000_000, "amount": 1e7} for i, d in enumerate(DAYS)]), *symbols)


def _scan(root: Path, rows: str, day=LAST) -> None:
    path = root / "output" / "scan" / f"{day:%Y-%m-%d}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SCAN_HEADER + rows, encoding="utf-8")


def _signals(root: Path, rows: str, day=LAST) -> None:
    path = root / "output" / "signals" / f"{day:%Y-%m-%d}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SIGNAL_HEADER + rows, encoding="utf-8")


def _run(root: Path, name: str, *symbols: str, rows: str | None = None, **snapshot) -> None:
    run = root / "output" / name
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"n_trades": 1}', encoding="utf-8")
    (run / "config_snapshot.json").write_text(json.dumps({"universe": list(symbols), **snapshot}), encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    if rows is None:
        rows = f"{symbols[0]},buy,{DAYS[60]:%Y-%m-%d},10.0,100,5.0,0.0,,\n"
    (run / "trades.csv").write_text(TRADES_HEADER + rows, encoding="utf-8")


def _open(root: Path, page: str = PAGE, **params) -> AppTest:
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    for k, v in params.items():
        at.query_params[k] = v
    at = goto_page(at, page)
    assert not at.exception, at.exception
    return at


def _html(at: AppTest, start: str) -> str:
    return "".join(b for e in at.main.get("html") if (b := e.proto.body).startswith(f'<div class="{start}'))


def _picked(at: AppTest) -> str | None:
    found = re.search(r'qd-quote-code">([^<]*)<', _html(at, "qd-quote"))
    return found and found.group(1)


def _spec(at: AppTest) -> dict:
    charts = [e for e in at.get("component_instance")
              if e.proto.component_name.endswith(".tape_kline")]
    assert len(charts) == 1, "页面上没有 K 线图"
    return json.loads(charts[0].proto.json_args)["spec"]


def _lines(at: AppTest) -> list[str]:
    return [line["name"] for line in _spec(at)["lines"]]


def _marks(at: AppTest, kind: str) -> dict:
    spec = _spec(at)
    return {(spec["t"][m["i"]], m["side"]): m["text"] for m in spec["marks"] if m["kind"] == kind}


def _record(root: Path, symbol: str, kind: str, day: int, shares: float, price: float, **over) -> None:
    row = dict(date=DAYS[day].date(), symbol=symbol, kind=kind, shares=shares, price=price,
               fee=0.0, tax=0.0, source="discretionary") | over
    store.append_trade(schema.apply_defaults(row, costs=COSTS), root / store.TRADES_PATH)


def _facts(at: AppTest) -> str:
    return _html(at, "qd-facts")


def _warnings(at: AppTest) -> str:
    return "\n".join(w.value for w in at.warning)


def _switch(at: AppTest, key: str, value: str) -> AppTest:
    at = at.button_group(key=f"kline_{key}").set_value(value).run()
    assert not at.exception, at.exception
    return at


def _strategy(at: AppTest) -> str:
    return at.button_group(key="kline_strategy").value


def _overlay(at: AppTest, run: str) -> AppTest:
    at = at.radio(key="kline_run").set_value(run).run()
    assert not at.exception, at.exception
    return at


def _run_box(at: AppTest):
    return next(b.proto.popover for b in reversed(element_path(at, "kline_run"))
                if getattr(b, "type", "") == "popover")


def test_any_cached_stock_can_be_opened_without_a_backtest(tmp_path):
    _config(tmp_path, universe=("000001", "600519"))
    _bars(tmp_path, "600519", "000333")
    at = _open(tmp_path)
    assert _picked(at) == "600519", "默认看信号池里第一只有行情的票"
    assert at.query_params["symbol"] in ("600519", ["600519"]), "网址要写明现在看的是哪只"
    at = _open(tmp_path, symbol="000333")
    assert _picked(at) == "000333" and len(_spec(at)["t"]) == 90
    assert _run_box(at).disabled


def test_the_stock_name_price_and_date_are_at_the_top(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    _scan(tmp_path, f"{LAST:%Y-%m-%d},600519,某某股份,ma_cross,10,1,1e8,2\n")
    quote = _html(_open(tmp_path), "qd-quote")
    for text in ("某某股份", "600519", ">10.89<", "+0.09%", palette.UP, f"行情到 {LAST:%Y-%m-%d}"):
        assert text in quote, quote


def test_a_suspended_stock_says_so(tmp_path):
    _config(tmp_path)
    rows = [{"date": d, "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.5, "volume": 1e6, "amount": 1e7,
             "trade_status": 1} for d in DAYS]
    rows[-1] |= {"volume": 0, "amount": 0, "trade_status": 0}
    _save_bars(tmp_path, make_bars(rows), "600519")
    assert f"停牌中 · 行情到 {LAST:%Y-%m-%d}" in _html(_open(tmp_path), "qd-quote")


def test_one_strategy_is_shown_at_a_time(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    at = _open(tmp_path)
    assert (_strategy(at), _lines(at)) == ("ma_cross", CROSS_LINES)
    assert _spec(at)["state"].startswith("双均线交叉")
    at = _switch(at, "strategy", "donchian")
    assert _lines(at) == CHANNEL_LINES and _spec(at)["state"].startswith("唐奇安通道突破")


def test_line_periods_follow_the_config(tmp_path):
    real = (ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    text = real.replace("{fast: 20, slow: 60}", "{fast: 7, slow: 30}")
    assert text != real
    _config(tmp_path, text=text)
    _bars(tmp_path, "600519")
    assert _lines(_open(tmp_path))[:2] == ["7 日均线", "30 日均线"]


def test_a_broken_config_costs_the_lines_not_the_page(tmp_path):
    _config(tmp_path, text="universe: [\n")
    _bars(tmp_path, "600519")
    at = _open(tmp_path)
    assert "均线、通道和止损线暂时不画" in _warnings(at)
    assert _lines(at) == [] and len(_spec(at)["t"]) == 90


def test_the_url_decides_which_stock_is_shown(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036")
    at = _open(tmp_path, symbol="000333")
    assert _picked(at) == "000333"
    assert _picked(_switch(at, "freq", "W")) == "000333", "换个周期，票不能跟着变"
    at.query_params["symbol"] = "600036"
    at = at.run()
    assert _picked(at) == "600036"
    del at.query_params["symbol"]
    at = goto_page(goto_page(at, "信号"), PAGE)
    assert _picked(at) == "600036", "从侧边栏回来，接着看上一次那只"


@pytest.mark.parametrize("code, says", [("300750", "本地还没有 300750 的行情"),
                                        ("abc", "“abc”不是股票代码")])
def test_a_code_that_cannot_be_shown_says_why(tmp_path, code, says):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    at = _open(tmp_path, symbol="000333")
    at.query_params["symbol"] = code
    at = at.run()
    assert says in _warnings(at), _warnings(at)
    assert _picked(at) is None and not at.get("component_instance"), "不能悄悄换成另一只票"
    del at.query_params["symbol"]
    assert _picked(at.run()) == "000333", "接着看打错之前的那只"


def test_periods_and_price_adjustment_can_be_switched(tmp_path):
    _config(tmp_path)
    _save_bars(tmp_path, make_bars([{"date": d, "open": 10.0 / f, "high": 11.0 / f, "low": 9.5 / f, "close": 10.0 / f,
                                     "volume": 1e6, "amount": 1e7, "adj_factor": f}
                                    for i, d in enumerate(DAYS) for f in [1.0 if i < 40 else 2.0]]), "600519")
    at = _open(tmp_path)
    assert at.button_group(key="kline_freq").options == ["日K", "周K", "月K", "年K"]
    assert (_spec(at)["c"][0], _spec(at)["c"][-1]) == (5.0, 5.0), "默认前复权，除权那天不该跳下来"
    at = _switch(at, "adjust", "raw")
    assert (_spec(at)["c"][0], _spec(at)["c"][-1]) == (10.0, 5.0)
    at = _switch(at, "freq", "W")
    assert len(_spec(at)["t"]) == 18 and _spec(at)["c"][0] == 10.0, "换周期时，不复权还在"


def test_days_the_strategy_was_reported_are_marked(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    d1, d2 = f"{DAYS[70]:%Y-%m-%d}", f"{DAYS[80]:%Y-%m-%d}"
    _scan(tmp_path, f"{d1},000333,某某股份,donchian,10,1,1e8,2\n"
                    f"{d1},000333,某某股份,ma_cross,10,1,1e8,2\n", DAYS[70])
    _signals(tmp_path, f"{d1},000333,ma_cross,BUY,10\n", DAYS[70])
    _signals(tmp_path, f"{d2},000333,ma_cross,SELL,10\n{d2},600519,ma_cross,BUY,10\n", DAYS[80])
    at = _open(tmp_path, symbol="000333")
    assert _marks(at, "signal") == {
        (d1, "buy"): [f"{d1}　双均线交叉（全市场扫描）", f"{d1}　双均线交叉（信号跟踪）"],
        (d2, "sell"): [f"{d2}　双均线交叉（信号跟踪）"]}
    at = _switch(at, "strategy", "donchian")
    assert _marks(at, "signal") == {(d1, "buy"): [f"{d1}　唐奇安通道突破（全市场扫描）"]}


def test_opening_the_page_reads_only_the_chosen_stock(tmp_path, monkeypatch):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036", "000651")
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    loaded = []
    real = BarCache.load
    monkeypatch.setattr(BarCache, "load",
                        lambda self, s, *a, **k: loaded.append(s) or real(self, s, *a, **k))
    at.query_params["symbol"] = "600036"
    goto_page(at, PAGE)
    assert set(loaded) == {"600036"}, loaded


def test_a_backtest_is_only_offered_for_its_own_stocks_and_strategy(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    run = "ma_cross_20260817_121152"
    _run(tmp_path, run, "600519")
    at = _open(tmp_path, symbol="600519")
    assert at.radio(key="kline_run").options == ["不叠加", "2026-08-17 12:11　A 组 · 1 只"]
    assert _run_box(at).label == "叠加回测" and not _marks(at, "run") and not _facts(at)
    at = _overlay(at, run)
    assert _marks(at, "run") == {(f"{DAYS[60]:%Y-%m-%d}", "buy"): [f"{DAYS[60]:%Y-%m-%d}　100 股 @ 10.00"]}
    assert _run_box(at).label == "回测 2026-08-17 12:11", "收起来之后也要看得出叠的是哪一次"
    assert _run_box(_switch(at, "strategy", "donchian")).disabled, "双均线的买卖点叠到唐奇安的线上没有意义"
    at = _switch(at, "strategy", "ma_cross")
    at.query_params["symbol"] = "000333"
    at = at.run()
    assert _run_box(at).disabled and not _marks(at, "run")


def test_the_run_list_uses_the_same_titles_as_the_backtest_page(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    _run(tmp_path, "ma_cross_20260817_121152", "000333")
    _run(tmp_path, "ma_cross_20260818_121152", "600519")
    at = _open(tmp_path, symbol="600519")
    [_, title] = at.radio(key="kline_run").options
    assert title.startswith("2026-08-18 12:11") and "B 组" in title, title
    overview = goto_page(at, "回测报告").get("dataframe")[0].value
    assert overview["股票"].tolist() == ["B 组 · 1 只", "A 组 · 1 只"]


def test_an_overlaid_backtest_brings_the_parameters_it_ran_with(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    ran = {"strategies": {"ma_cross": {"fast": 5, "slow": 15}}}
    _run(tmp_path, "ma_cross_20260817_121152", "600519", **ran,
         overlays={"trend_filter": {"enabled": True, "n": 30}, "atr_stop": {"enabled": False, "n": 20, "k": 3.0}})
    _run(tmp_path, "ma_cross_20260816_121152", "600519", **ran)
    _run(tmp_path, "ma_cross_20260815_121152", "600519")
    at = _open(tmp_path)
    assert _lines(_overlay(at, "ma_cross_20260817_121152")) == ["5 日均线", "15 日均线", "30 日均线"]
    assert _lines(_overlay(at, "ma_cross_20260816_121152")) == ["5 日均线", "15 日均线"], "那时还没有叠加层"
    assert _lines(_overlay(at, "ma_cross_20260815_121152")) == CROSS_LINES, "没记参数的，按现在的设置画"


def test_the_result_of_the_overlaid_backtest_on_this_stock_is_written_out(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    buy, sell = (f"{DAYS[k]:%Y-%m-%d}" for k in (60, 70))
    _run(tmp_path, "ma_cross_20260817_121152", "600519", rows=(
        f"600519,buy,{buy},10.0,100,5.0,0.0,,\n600519,sell,{sell},12.0,100,5.0,1.2,188.8,14\n"
        f"000333,buy,{buy},10.0,100,5.0,0.0,,\n"))
    _run(tmp_path, "ma_cross_20260816_121152", "600519")
    at = _overlay(_open(tmp_path), "ma_cross_20260817_121152")
    facts = _facts(at)
    for text in ("买 1 笔，卖 1 笔", "已平仓盈亏", "188.80", palette.UP):
        assert text in facts, facts
    facts = _facts(_overlay(at, "ma_cross_20260816_121152"))
    assert "买 1 笔，卖 0 笔" in facts and f">{fmt.MISSING}<" in facts, "还没卖过，盈亏不能写成 0"


def test_an_unreadable_backtest_costs_its_marks_not_the_chart(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    _run(tmp_path, "ma_cross_20260817_121152", "600519")
    (tmp_path / "output" / "ma_cross_20260817_121152" / "trades.csv").write_text("", encoding="utf-8")
    at = _overlay(_open(tmp_path), "ma_cross_20260817_121152")
    assert "成交记录读不出来" in at.error[0].value
    assert len(_spec(at)["t"]) == 90 and not _marks(at, "run") and not _facts(at)


def test_only_how_to_read_the_chart_is_behind_the_question_mark(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    at = _open(tmp_path)
    [head] = [b for e in at.get("html") if 'class="qd-head"' in (b := e.proto.body)]
    assert "qd-help-dot" not in head, "怎么缩放、怎么翻页，图和按钮自己看得出来，页名后面不挂“？”"
    tips = _html(at, "qd-quote")
    page = " ".join([*(c.value for c in at.main.caption), *(m.value for m in at.main.markdown)])
    for word in ("底色", "◆", "前复权"):
        assert word in tips and word not in page, word
    for taught in ("双击复位", "← →", "滚轮"):
        assert taught not in tips and taught not in page, taught
    assert "qd-help-end" not in _html(at, "qd-quote"), "表头在页面左边，提示框从它的左边往右展开"


def test_other_pages_can_link_here(tmp_path):
    _config(tmp_path)
    _open(tmp_path, "信号")
    assert app_module("ui").page_ref("kline").url_path == "kline"


def test_your_trades_cost_and_planned_stop_are_on_the_chart_while_you_hold(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    _record(tmp_path, "600519", "buy", 60, 300, 10.5, stop_plan=10.2)
    _record(tmp_path, "600519", "sell", 80, 100, 10.7)
    _record(tmp_path, "000333", "buy", 70, 500, 10.0)
    at = _open(tmp_path, symbol="600519")
    bought, sold = f"{DAYS[60]:%Y-%m-%d}", f"{DAYS[80]:%Y-%m-%d}"
    assert _marks(at, "own") == {(bought, "buy"): [f"{bought}　300 股 @ 10.50"],
                                 (sold, "sell"): [f"{sold}　100 股 @ 10.70"]}
    assert [(x["name"], x["price"], x["from"]) for x in _spec(at)["levels"]] == [("成本", 10.5, 60), ("止损", 10.2, 60)]
    for text in ("200 股", "10.50", "10.20", "78.00（+3.71%）", palette.UP):
        assert text in _facts(at), _facts(at)


def test_a_stock_you_sold_out_keeps_the_marks_but_not_the_levels(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    _record(tmp_path, "600519", "buy", 60, 100, 10.5, stop_plan=10.2)
    _record(tmp_path, "600519", "sell", 80, 100, 10.7)
    at = _open(tmp_path)
    assert {side for _, side in _marks(at, "own")} == {"buy", "sell"}
    assert not _facts(at) and _spec(at)["levels"] == []


def test_a_holding_without_a_planned_stop_says_so(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    _record(tmp_path, "600519", "buy", 60, 100, 10.5)
    at = _open(tmp_path)
    assert "没填" in _facts(at), _facts(at)
    assert [x["name"] for x in _spec(at)["levels"]] == ["成本"]


@pytest.mark.parametrize("row, marked", [
    (("sell", 100, 10.7), {"sell"}), (("buy", None, 10.5), set()), (("buy", 100, None), set()),
], ids=["没有买入的卖出", "股数空着", "成交价空着"])
def test_a_record_that_needs_fixing_does_not_break_the_chart(tmp_path, row, marked):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    kind, shares, price = row
    _record(tmp_path, "600519", kind, 60, shares, price, fee=None)
    at = _open(tmp_path)
    assert {side for _, side in _marks(at, "own")} == marked
    assert not _facts(at) and _spec(at)["levels"] == [], "手上没有这只，不该写成本"


def test_an_unreadable_ledger_costs_the_marks_not_the_chart(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    path = tmp_path / store.TRADES_PATH
    path.parent.mkdir(parents=True)
    path.write_text("不是账本\n", encoding="utf-8")
    at = _open(tmp_path)
    assert len(_spec(at)["t"]) == 90 and not _marks(at, "own")


def _listing(root: Path, *symbols: str) -> None:
    (root / "data").mkdir(exist_ok=True)
    save_symbols(pd.DataFrame({"symbol": symbols, "name": ["某股"] * len(symbols)}), LAST.date(),
                 root / "data" / "symbols.parquet")


def _pager(at: AppTest) -> str:
    return _html(at, "qd-pager").removeprefix('<div class="qd-pager">').removesuffix("</div>")


def _press(at: AppTest, key: str) -> AppTest:
    at = at.button(key=key).click().run()
    assert not at.exception, at.exception
    return at


def _open_the_big_chart(at: AppTest, row: int = 0) -> AppTest:
    """在“信号”页选中一行，再点“看大图”。"""
    at = goto_page(_press(select_in_table(at, rows=[0], cells=[(row, "name")]), "signals_open"), PAGE)
    assert not at.exception, at.exception
    return at


def _from_scan(root: Path, row: int = 0) -> AppTest:
    day = f"{LAST:%Y-%m-%d}"
    _scan(root, "".join(f"{day},{s},某股{s[-1]},{k},10,1,1.2e9,2\n" for s, k in (
        ("000333", "donchian"), ("300001", "ma_cross"), ("600036", "ma_cross"), ("000651", "ma_cross"))))
    return _open_the_big_chart(_open(root, "信号"), row)


def test_the_buttons_flip_through_the_table_you_came_from(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036", "000651")
    at = _from_scan(tmp_path)
    assert _picked(at) == "000333" and _pager(at) == "1 / 3", "没有行情的那只不算在内"
    assert at.button(key="kline_prev").disabled
    assert at.button(key="kline_next").proto.help == "“全市场扫描”里的 600036 某股6"
    at = _press(at, "kline_next")
    assert _picked(at) == "600036" and at.query_params["symbol"] in ("600036", ["600036"])
    at = _press(at, "kline_next")
    assert _pager(at) == "3 / 3" and at.button(key="kline_next").disabled
    assert _picked(_press(at, "kline_prev")) == "600036"


def test_opened_directly_the_buttons_flip_through_the_pool(tmp_path):
    _config(tmp_path, universe=("600519", "000333", "600036"))
    _bars(tmp_path, "600519", "000333", "600036", "000651")
    at = _open(tmp_path, symbol="000333")
    assert _pager(at) == "2 / 3"
    assert at.button(key="kline_next").proto.help == "“信号池”里的 600036"
    at.query_params["symbol"] = "000651"
    at = at.run()
    assert not _pager(at) and "kline_next" not in {b.key for b in at.button}, "不在任何一张表里就没得翻"


def test_the_arrow_keys_flip_too(tmp_path):
    _config(tmp_path, universe=("600519", "000333", "600036"))
    _bars(tmp_path, "600519", "000333", "600036")
    at = _open(tmp_path, symbol="000333")
    assert [at.button(key=k).proto.shortcut for k in ("kline_prev", "kline_next")] == ["left", "right"]


def test_the_flip_buttons_stay_put_whatever_the_next_stock_has(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    _bars(tmp_path, "600519", "000333")
    _run(tmp_path, "ma_cross_20260817_121152", "000333")
    _record(tmp_path, "000333", "buy", 60, 100, 10.5)
    at = _overlay(_open(tmp_path, symbol="000333"), "ma_cross_20260817_121152")
    assert _facts(at).count("qd-facts-body") == 2, "持仓一行、回测一行"
    before = element_slot(at, "kline_prev")
    at = _press(at, "kline_prev")
    assert not _facts(at) and element_slot(at, "kline_prev") == before


def _click_a_backtest_trade(root: Path, row: int = 0) -> AppTest:
    at = goto_page(click_row_button(_open(root, "回测报告"), "K线", row, "看图", dataframe=1), PAGE)
    assert not at.exception, at.exception
    return at


def test_a_backtest_trade_opens_the_chart_around_that_day_with_that_run(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    _bars(tmp_path, "600519", "000333")
    old, recent = f"{DAYS[20]:%Y-%m-%d}", f"{DAYS[85]:%Y-%m-%d}"
    _run(tmp_path, "donchian_20260817_121152", "600519")
    _run(tmp_path, "donchian_20260818_121152", "600519", "000333", rows=(
        f"600519,buy,{old},10.0,100,5.0,0.0,,\n000333,buy,{recent},10.0,100,5.0,0.0,,\n"))
    at = _click_a_backtest_trade(tmp_path, row=1)
    assert _picked(at) == "600519" and at.query_params["day"] in (old, [old])
    assert _spec(at)["around"] == 20 and _pager(at) == "2 / 2", "成交明细里新买的排在前面"
    assert at.radio(key="kline_run").value == "donchian_20260818_121152", "叠的要是那一次回测"
    assert _strategy(at) == "donchian", "策略要跟着那次回测走，不然它的买卖点叠不上来"
    assert set(_marks(at, "run")) == {(old, "buy")}

    at = _press(at, "kline_prev")
    assert _picked(at) == "000333" and "day" not in at.query_params and _spec(at)["around"] is None
    assert set(_marks(at, "run")) == {(recent, "buy")}, "翻到另一只，叠的还是那次回测"


@pytest.mark.parametrize("day", ["", "昨天", "2099-01-01"])
def test_a_day_that_cannot_be_shown_opens_at_the_latest_bars(tmp_path, day):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    assert _spec(_open(tmp_path, symbol="600519", day=day))["around"] is None


def test_the_strategy_follows_where_you_came_from(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    _bars(tmp_path, "600519", "000333", "600036", "000651")
    _record(tmp_path, "600036", "buy", 60, 100, 10.5, source="ma_cross")
    _record(tmp_path, "600036", "buy", 70, 100, 10.5, source="tsmom")
    _record(tmp_path, "600036", "sell", 75, 50, 10.5)
    _record(tmp_path, "000651", "buy", 60, 100, 10.5)
    at = _from_scan(tmp_path)
    assert (_picked(at), _strategy(at)) == ("000333", "donchian"), "扫描表里报出它的是唐奇安"
    at = _switch(at, "strategy", "tsmom")
    assert _strategy(_switch(at, "freq", "W")) == "tsmom", "自己切的策略，不该又被换回去"
    at = _press(at, "kline_next")
    assert (_picked(at), _strategy(at)) == ("600036", "ma_cross"), "表里写的策略排在账本前面"

    for symbol, want in (("600036", "tsmom"), ("000651", "ma_cross"), ("600519", "ma_cross")):
        assert _strategy(_open(tmp_path, symbol=symbol)) == want, f"{symbol}：按最近一笔买入的来源，没有就不换"


def test_opening_the_same_stock_again_brings_its_strategy_back(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036", "000651")
    at = _switch(_from_scan(tmp_path), "strategy", "tsmom")
    at = _open_the_big_chart(goto_page(at, "信号"))
    assert (_picked(at), _strategy(at)) == ("000333", "donchian")


def test_the_buttons_on_this_page_sit_on_the_right(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    _bars(tmp_path, "600519", "000333")
    at = _open(tmp_path)
    for key in ("kline_add", "kline_record", "kline_prev", "kline_next"):
        assert sits_on_the_right(at, key), key


def test_a_stock_can_be_added_to_the_pool_from_its_chart(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    _listing(tmp_path, "600519", "000333")
    at = _open(tmp_path, symbol="000333")
    add = at.button(key="kline_add")
    assert add.label == "加入信号池" and not add.disabled
    at = _press(at, "kline_add")
    assert load_settings(tmp_path / "config" / "settings.yaml").universe == ("600519", "000333")
    assert "已加入 000333" in at.toast[0].value
    assert at.button(key="kline_add").label == "已在信号池" and at.button(key="kline_add").disabled


@pytest.mark.parametrize("listed, says", [(("600519",), "不在扫描池内"), ((), "没有可选标的的清单")])
def test_a_stock_that_cannot_be_checked_is_not_added(tmp_path, listed, says):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    if listed:
        _listing(tmp_path, *listed)
    at = _press(_open(tmp_path, symbol="000333"), "kline_add")
    assert says in at.error[0].value, at.error[0].value
    assert load_settings(tmp_path / "config" / "settings.yaml").universe == ("600519",)


def _entry(at: AppTest) -> dict:
    at = goto_page(_press(at, "kline_record"), "记账")
    assert not at.exception, at.exception
    jui = app_module("journal_ui")
    return {"symbol": at.text_input(key=jui.SYMBOL_KEY).value,
            "kind": at.button_group(key=jui.KIND_KEY).value,
            "source": at.selectbox(key=jui.SOURCE_KEY).value,
            "note": "".join(c.value for c in at.main.caption if "预填" in c.value)}


def test_recording_from_the_chart_fills_in_the_code(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    assert _entry(_open(tmp_path, symbol="000333")) == {
        "symbol": "000333", "kind": "buy", "source": "discretionary", "note": ""}


def test_the_row_you_came_from_decides_which_strategy_is_filled_in(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    _bars(tmp_path, "600519", "000333")
    day = f"{LAST:%Y-%m-%d}"
    _signals(tmp_path, "".join(f"{day},{s},{k},BUY,10\n" for s in ("000333", "600519")
                               for k in ("ma_cross", "donchian", "tsmom")))
    entry = _entry(_open_the_big_chart(_open(tmp_path, "信号"), 1))
    assert (entry["symbol"], entry["source"]) == ("000333", "donchian"), "点的是第二行"
    entry = _entry(_press(_open_the_big_chart(_open(tmp_path, "信号"), 1), "kline_next"))
    assert (entry["symbol"], entry["source"]) == ("600519", "ma_cross"), "没点过的票按它的第一行填"


def test_recording_a_scanned_stock_from_its_chart_keeps_the_strategy_that_reported_it(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036", "000651")
    entry = _entry(_press(_from_scan(tmp_path), "kline_next"))
    assert (entry["symbol"], entry["source"]) == ("600036", "ma_cross"), entry
    assert f"{LAST:%Y-%m-%d}" in entry["note"], "没说是按哪条信号填的"
