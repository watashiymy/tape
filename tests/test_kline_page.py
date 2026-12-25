import json
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant.config import Costs, StampTaxRule, load_settings
from quant.data.cache import BarCache
from quant.data.symbols import save_symbols
from quant.journal import schema, store
from quant.report import palette
from tests.conftest import (app_module, click_row_button, copy_app, element_path, goto_page,
                            make_bars, sits_on_the_right)

ROOT = Path(__file__).resolve().parent.parent
PAGE = "个股K线"
DAYS = pd.bdate_range("2026-01-05", periods=90)
LAST = DAYS[-1]
COSTS = Costs(commission_rate=0.00025, commission_min=5.0, slippage=0.001,
              stamp_tax=(StampTaxRule(rate=0.0005),))
SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
SIGNAL_HEADER = "date,symbol,strategy,action,close\n"


def _config(root: Path, universe=("600519",), text=None) -> None:
    from quant.config_edit import replace_universe_block
    path = root / "config" / "settings.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    real = (ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    path.write_text(replace_universe_block(real, universe) if text is None else text,
                    encoding="utf-8")


def _bars(root: Path, *symbols: str) -> None:
    cache = root / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    df = make_bars([{"date": d, "open": 10.0, "high": 11.0, "low": 9.5, "close": 10 + i * 0.01,
                     "volume": 1_000_000, "amount": 1e7} for i, d in enumerate(DAYS)])
    for s in symbols:
        df.to_parquet(cache / f"{s}.parquet")


def _scan(root: Path, rows: str, day=LAST) -> None:
    path = root / "output" / "scan" / f"{day:%Y-%m-%d}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SCAN_HEADER + rows, encoding="utf-8")


def _signals(root: Path, rows: str, day=LAST) -> None:
    path = root / "output" / "signals" / f"{day:%Y-%m-%d}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SIGNAL_HEADER + rows, encoding="utf-8")


def _run(root: Path, name: str, symbol: str) -> None:
    run = root / "output" / name
    run.mkdir(parents=True)
    (run / "metrics.json").write_text('{"n_trades": 1}', encoding="utf-8")
    (run / "config_snapshot.json").write_text(json.dumps({"universe": [symbol]}), encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "trades.csv").write_text(
        "symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n"
        f"{symbol},buy,{DAYS[60]:%Y-%m-%d},10.0,100,5.0,0.0,,\n", encoding="utf-8")


def _open(root: Path, page: str = PAGE, **params) -> AppTest:
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    for k, v in params.items():
        at.query_params[k] = v
    at = goto_page(at, page)
    assert not at.exception, at.exception
    return at


def _picked(at: AppTest):
    return at.selectbox(key="kline_symbol").value


def _spec(at: AppTest) -> dict:
    charts = [e for e in at.get("component_instance")
              if e.proto.component_name.endswith(".tape_kline")]
    assert len(charts) == 1, "页面上没有 K 线图"
    return json.loads(charts[0].proto.json_args)["spec"]


def _traces(at: AppTest) -> list[dict]:
    return _spec(at)["data"]


def _record(root: Path, symbol: str, kind: str, day: int, shares: float, price: float, **over) -> None:
    row = dict(date=DAYS[day].date(), symbol=symbol, kind=kind, shares=shares, price=price,
               fee=0.0, tax=0.0, source="discretionary") | over
    store.append_trade(schema.apply_defaults(row, costs=COSTS), root / store.TRADES_PATH)


def _facts(at: AppTest) -> list[str]:
    return [b for e in at.get("html") if (b := e.proto.body).startswith('<div class="qd-facts')]


def _warnings(at: AppTest) -> str:
    return "\n".join(w.value for w in at.warning)


def test_any_cached_stock_can_be_opened_without_a_backtest(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    at = _open(tmp_path)
    assert _picked(at) == "600519", "默认先看信号池里的票"
    at = at.selectbox(key="kline_symbol").set_value("000333").run()
    assert not at.exception, at.exception
    assert at.query_params["symbol"] in ("000333", ["000333"]), "选了别的票，网址要跟着变"
    names = [t["name"] for t in _traces(at)]
    assert {"20 日均线", "60 日均线", "进场通道（20 日）", "离场通道（10 日）", "成交量"} <= set(names)
    assert at.selectbox(key="kline_run").disabled


def test_line_periods_follow_the_config(tmp_path):
    real = (ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    text = real.replace("{fast: 20, slow: 60}", "{fast: 7, slow: 30}")
    assert text != real
    _config(tmp_path, text=text)
    _bars(tmp_path, "600519")
    names = [t["name"] for t in _traces(_open(tmp_path))]
    assert "7 日均线" in names and "30 日均线" in names, names


def test_a_broken_config_costs_the_lines_not_the_page(tmp_path):
    _config(tmp_path, text="universe: [\n")
    _bars(tmp_path, "600519")
    at = _open(tmp_path)
    assert "均线和通道暂时不画" in _warnings(at)
    assert _traces(at)[0]["type"] == "candlestick"


def test_the_url_picks_the_stock_and_a_later_choice_wins_over_it(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036")
    at = _open(tmp_path, symbol="000333")
    assert _picked(at) == "000333"
    at = at.selectbox(key="kline_symbol").set_value("600036").run()
    assert _picked(at) == "600036"
    at = at.button_group(key="kline_freq").set_value("W").run()
    assert _picked(at) == "600036", "刚选的票被旧网址盖回去了"
    at.query_params["symbol"] = "000333"
    assert _picked(at.run()) == "000333", "网址换了票，页面没跟着换"


@pytest.mark.parametrize("code, says", [("300750", "本地还没有 300750 的行情"),
                                        ("abc", "「abc」不是股票代码")])
def test_a_code_that_cannot_be_shown_says_why(tmp_path, code, says):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    at = _open(tmp_path, symbol=code)
    assert says in _warnings(at), _warnings(at)
    assert _picked(at) is None, "不能悄悄换成另一只票"
    at = at.selectbox(key="kline_symbol").set_value("600519").run()
    assert not at.warning and _traces(at)


def test_days_reported_by_either_task_are_marked(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    d1, d2 = f"{DAYS[70]:%Y-%m-%d}", f"{DAYS[80]:%Y-%m-%d}"
    _scan(tmp_path, f"{d1},000333,美的集团,donchian,10,1,1e8,2\n"
                    f"{d1},000333,美的集团,ma_cross,10,1,1e8,2\n", DAYS[70])
    _signals(tmp_path, f"{d2},000333,ma_cross,SELL,10\n{d2},600519,ma_cross,BUY,10\n", DAYS[80])
    at = _open(tmp_path, symbol="000333")
    marks = {t["name"]: t for t in _traces(at) if t["name"].endswith("信号")}
    assert marks["买入信号"]["x"] == [d1]
    assert marks["卖出信号"]["x"] == [d2]
    note = marks["买入信号"]["customdata"][0][0]
    assert "双均线交叉、唐奇安通道突破（全市场扫描）" in note, note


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


def test_backtest_marks_are_optional_and_only_offered_for_stocks_it_used(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    _run(tmp_path, "ma_cross_20260817_121152", "600519")
    at = _open(tmp_path, symbol="600519")
    box = at.selectbox(key="kline_run")
    assert box.value is None and box.options == ["双均线交叉 2026-08-17 12:11　A 组 · 1 只"]
    before = [t["name"] for t in _traces(at)]
    at = box.select_index(0).run()
    assert not at.exception, at.exception
    extra = [t["name"] for t in _traces(at) if t["name"] not in before]
    assert len(extra) == 1 and "买" in extra[0], extra
    at = at.selectbox(key="kline_symbol").set_value("000333").run()
    assert at.selectbox(key="kline_run").disabled
    assert not [t for t in _traces(at) if t["name"] in extra]


def test_the_run_picker_uses_the_same_titles_as_the_backtest_page(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333")
    _run(tmp_path, "ma_cross_20260817_121152", "000333")
    _run(tmp_path, "ma_cross_20260818_121152", "600519")
    at = _open(tmp_path, symbol="600519")
    [title] = at.selectbox(key="kline_run").options
    assert title.startswith("双均线交叉 2026-08-18 12:11") and "B 组" in title, title
    [box] = [b for b in goto_page(at, "回测报告").selectbox if b.label == "选择回测"]
    assert title in box.options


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
    marks = {t["name"]: t["x"] for t in _traces(at) if t["name"].startswith("你的") and t["mode"] == "markers"}
    assert marks == {"你的买入": [f"{DAYS[60]:%Y-%m-%d}"], "你的卖出": [f"{DAYS[80]:%Y-%m-%d}"]}
    assert {(s["name"], s["y0"]) for s in _spec(at)["layout"]["shapes"]} == {("成本", 10.5), ("止损", 10.2)}
    [facts] = _facts(at)
    for text in ("200 股", "10.50", "10.20", "78.00（+3.71%）", palette.UP):
        assert text in facts, facts


def test_a_stock_you_sold_out_keeps_the_marks_but_not_the_levels(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    _record(tmp_path, "600519", "buy", 60, 100, 10.5, stop_plan=10.2)
    _record(tmp_path, "600519", "sell", 80, 100, 10.7)
    at = _open(tmp_path)
    assert {"你的买入", "你的卖出"} <= {t["name"] for t in _traces(at)}
    assert not _facts(at) and not _spec(at)["layout"].get("shapes")


def test_a_holding_without_a_planned_stop_says_so(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    _record(tmp_path, "600519", "buy", 60, 100, 10.5)
    at = _open(tmp_path)
    [facts] = _facts(at)
    assert "没填" in facts, facts
    assert [s["name"] for s in _spec(at)["layout"]["shapes"]] == ["成本"]


@pytest.mark.parametrize("row, marked", [
    (("sell", 100, 10.7), {"你的卖出"}), (("buy", None, 10.5), set()), (("buy", 100, None), set()),
], ids=["没有买入的卖出", "股数空着", "成交价空着"])
def test_a_record_that_needs_fixing_does_not_break_the_chart(tmp_path, row, marked):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    kind, shares, price = row
    _record(tmp_path, "600519", kind, 60, shares, price, fee=None)
    at = _open(tmp_path)
    assert {t["name"] for t in _traces(at) if t["name"].startswith("你的")} == marked
    assert not _facts(at) and not _spec(at)["layout"].get("shapes"), "手上没有这只，不该写成本"


def test_an_unreadable_ledger_costs_the_marks_not_the_chart(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519")
    path = tmp_path / store.TRADES_PATH
    path.parent.mkdir(parents=True)
    path.write_text("不是账本\n", encoding="utf-8")
    at = _open(tmp_path)
    assert _traces(at)[0]["type"] == "candlestick"
    assert not [t for t in _traces(at) if t["name"].startswith("你的")]


def _listing(root: Path, *symbols: str) -> None:
    (root / "data").mkdir(exist_ok=True)
    save_symbols(pd.DataFrame({"symbol": symbols, "name": ["某股"] * len(symbols)}), LAST.date(),
                 root / "data" / "symbols.parquet")


def _pager(at: AppTest) -> str:
    [text] = [e.proto.body for e in at.get("html") if "qd-pager" in e.proto.body[:30]] or [""]
    return text.removeprefix('<div class="qd-pager">').removesuffix("</div>")


def _from_scan(root: Path, row: int = 0) -> AppTest:
    day = f"{LAST:%Y-%m-%d}"
    _scan(root, "".join(f"{day},{s},某股{s[-1]},{k},10,1,1.2e9,2\n" for s, k in (
        ("000333", "donchian"), ("300001", "ma_cross"), ("600036", "ma_cross"), ("000651", "ma_cross"))))
    at = click_row_button(_open(root, "信号"), "K线", row, "看图")
    assert not at.exception, at.exception
    return goto_page(at, PAGE)


def _press(at: AppTest, key: str) -> AppTest:
    at = at.button(key=key).click().run()
    assert not at.exception, at.exception
    return at


def test_the_buttons_flip_through_the_table_you_came_from(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036", "000651")
    at = _from_scan(tmp_path)
    assert _picked(at) == "000333" and _pager(at) == "1 / 3", "没有行情的那只不算在内"
    assert at.button(key="kline_prev").disabled
    assert at.button(key="kline_next").proto.help == "「全市场扫描」里的 600036 某股6"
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
    assert at.button(key="kline_next").proto.help == "「信号池」里的 600036"
    at = at.selectbox(key="kline_symbol").set_value("000651").run()
    assert not _pager(at) and "kline_next" not in {b.key for b in at.button}, "不在任何一张表里就没得翻"


def test_the_flip_buttons_stay_put_when_a_backtested_stock_comes_up(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    _bars(tmp_path, "600519", "000333")
    _run(tmp_path, "ma_cross_20260817_121152", "000333")
    at = _open(tmp_path, symbol="000333")
    at = at.selectbox(key="kline_run").select_index(0).run()
    order = [e.proto.body for e in at.main.get("html")]
    pager = next(i for i, b in enumerate(order) if "qd-pager" in b[:30])
    cards = next(i for i, b in enumerate(order) if "成交笔数" in b)
    assert pager < cards, "四张小卡片排在翻页按钮上面，翻到没回测过的票时按钮会挪位置"


def _long_bars(root: Path, *symbols: str) -> pd.DatetimeIndex:
    days = pd.bdate_range("2023-01-02", periods=600)
    df = make_bars([{"date": d, "open": 10.0, "high": 20.0, "low": 9.5, "close": 10 + i * 0.01,
                     "volume": 1_000_000, "amount": 1e7} for i, d in enumerate(days)])
    cache = root / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    for s in symbols:
        df.to_parquet(cache / f"{s}.parquet")
    return days


def _stopped(at: AppTest) -> str:
    return "".join(b for e in at.main.get("html") if "图停在" in (b := e.proto.body) and "qd-notice" in b)


def test_a_backtest_trade_opens_the_chart_around_that_day_with_that_run(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    days = _long_bars(tmp_path, "600519", "000333")
    old, recent = f"{days[100]:%Y-%m-%d}", f"{days[-5]:%Y-%m-%d}"
    for name in ("ma_cross_20260817_121152", "ma_cross_20260818_121152"):
        _run(tmp_path, name, "600519")
    path = tmp_path / "output" / "ma_cross_20260818_121152"
    (path / "config_snapshot.json").write_text(json.dumps({"universe": ["600519", "000333"]}), encoding="utf-8")
    (path / "trades.csv").write_text(
        "symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n"
        f"600519,buy,{old},10.0,100,5.0,0.0,,\n000333,buy,{recent},10.0,100,5.0,0.0,,\n", encoding="utf-8")

    at = goto_page(click_row_button(_open(tmp_path, "回测报告"), "K线", 0, "看图", dataframe=1), PAGE)
    assert not at.exception, at.exception
    assert _picked(at) == "600519" and at.query_params["day"] in (old, [old])
    assert at.selectbox(key="kline_run").value == "ma_cross_20260818_121152", "叠的要是那一次回测"
    assert f"停在 {old} 前后" in _stopped(at) and _spec(at)["data"][0]["x"][60] == old
    assert _pager(at) == "1 / 2"

    assert sits_on_the_right(at, "kline_latest")
    at = _press(at, "kline_latest")
    assert not _stopped(at) and "day" not in at.query_params and _picked(at) == "600519"
    assert _spec(at)["data"][0]["x"][-1] == f"{days[-1]:%Y-%m-%d}"


def test_the_flip_buttons_do_not_move_when_the_chart_stops_at_an_old_day(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    days = _long_bars(tmp_path, "600519", "000333")
    at = _open(tmp_path, symbol="600519", day=f"{days[100]:%Y-%m-%d}")
    order = [e.proto.body for e in at.main.get("html")]
    assert next(i for i, b in enumerate(order) if "qd-pager" in b[:30]) < next(
        i for i, b in enumerate(order) if "qd-notice" in b[:30])


def test_moving_on_to_another_stock_leaves_the_old_day_behind(tmp_path):
    _config(tmp_path, universe=("600519", "000333"))
    days = _long_bars(tmp_path, "600519", "000333")
    at = _open(tmp_path, symbol="600519", day=f"{days[100]:%Y-%m-%d}")
    assert _stopped(at)
    at = _press(at, "kline_next")
    assert _picked(at) == "000333" and not _stopped(at) and "day" not in at.query_params


@pytest.mark.parametrize("day", ["", "昨天", "2099-01-01", "recent"])
def test_a_day_that_needs_no_stop_shows_the_latest_bars(tmp_path, day):
    _config(tmp_path)
    days = _long_bars(tmp_path, "600519")
    at = _open(tmp_path, symbol="600519", day=f"{days[-5]:%Y-%m-%d}" if day == "recent" else day)
    assert not _stopped(at) and _spec(at)["data"][0]["x"][-1] == f"{days[-1]:%Y-%m-%d}"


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
    at = goto_page(click_row_button(_open(tmp_path, "信号"), "K线", 1, "看图"), PAGE)
    assert not at.exception, at.exception
    entry = _entry(at)
    assert (entry["symbol"], entry["source"]) == ("000333", "donchian"), "点的是第二行"
    at = goto_page(click_row_button(_open(tmp_path, "信号"), "K线", 1, "看图"), PAGE)
    entry = _entry(_press(at, "kline_next"))
    assert (entry["symbol"], entry["source"]) == ("600519", "ma_cross"), "没点过的票按它的第一行填"


def test_recording_a_scanned_stock_from_its_chart_keeps_the_strategy_that_reported_it(tmp_path):
    _config(tmp_path)
    _bars(tmp_path, "600519", "000333", "600036", "000651")
    entry = _entry(_press(_from_scan(tmp_path), "kline_next"))
    assert (entry["symbol"], entry["source"]) == ("600036", "ma_cross"), entry
    assert f"{LAST:%Y-%m-%d}" in entry["note"], "没说是按哪条信号填的"
