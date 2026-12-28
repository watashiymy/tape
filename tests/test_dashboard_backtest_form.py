import json
import shutil
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant.data.symbols import save_symbols
from quant.report import fmt
from quant.runner import jobs, process
from tests.conftest import copy_app, goto_page, sits_on_the_right

ROOT = Path(__file__).resolve().parent.parent
HEAD = [sys.executable, "-u", jobs.JOBS["backtest"].script]


@pytest.fixture
def started(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(process, "start", lambda name, argv, runs_dir: calls.append(argv))
    return calls


def _open(root: Path) -> AppTest:
    (root / "config").mkdir(exist_ok=True)
    shutil.copy(ROOT / "config" / "settings.yaml", root / "config")
    (root / "config" / "universe.local.yaml").write_text(
        'universe: ["000333", "600036"]\n', encoding="utf-8")
    at = goto_page(AppTest.from_file(str(copy_app(root)), default_timeout=30).run(), "回测报告")
    assert not at.exception, at.exception
    return at


def _start(at: AppTest) -> AppTest:
    at.button("bt_form_start").click().run()
    assert not at.exception, at.exception
    return at


def _run_dir(root: Path, name: str, *, universe=(), metrics=None, **snapshot) -> None:
    run = root / "output" / name
    run.mkdir(parents=True)
    (run / "metrics.json").write_text(json.dumps(metrics or {"total_return": 0.1, "n_trades": 1}), encoding="utf-8")
    (run / "report.html").write_text("<html></html>", encoding="utf-8")
    (run / "trades.csv").write_text(
        "symbol,action,date,price,shares,commission,stamp,pnl,holding_days\n"
        "000333,buy,2016-04-05,10.0,100,5.0,0.0,,\n", encoding="utf-8")
    if universe:
        (run / "config_snapshot.json").write_text(
            json.dumps({"universe": list(universe), **snapshot}), encoding="utf-8")


def _blob(at: AppTest) -> str:
    return "\n".join(b for e in at.get("html") if not (b := e.proto.body).lstrip().startswith("<style>"))


def test_untouched_form_runs_the_current_config(tmp_path, started):
    at = _open(tmp_path)
    assert at.number_input("bt_form_ma_cross_fast").value == 20
    assert at.number_input("bt_form_atr_k").value == 3.0
    _start(at)
    assert started == [[*HEAD, "--strategy", "ma_cross"]]


def test_changes_go_into_the_command_and_not_into_the_config(tmp_path, started):
    at = _open(tmp_path)
    before = (tmp_path / "config" / "settings.yaml").read_bytes()
    at.selectbox("bt_form_strategy").set_value("donchian").run()
    at.number_input("bt_form_donchian_amount_ratio").set_value(1.5 + 0.1 * 3).run()
    at.toggle("bt_form_trend_on").set_value(False).run()
    at.number_input("bt_form_atr_k").set_value(2.5).run()
    at.radio("bt_form_pool").set_value("default").run()
    _start(at)
    assert started == [[*HEAD, "--strategy", "donchian",
                        "--params", "entry_n=20,exit_n=10,amount_n=20,amount_ratio=1.8",
                        "--trend-filter", "off", "--atr-stop", "20,2.5", "--default-pool"]]
    assert (tmp_path / "config" / "settings.yaml").read_bytes() == before


def test_all_strategies_hides_the_parameters(tmp_path, started):
    at = _open(tmp_path)
    at.selectbox("bt_form_strategy").set_value("all").run()
    keys = [n.key for n in at.number_input]
    assert not [k for k in keys if "ma_cross" in k], keys
    _start(at)
    assert started == [HEAD]


def test_typed_codes_are_checked_and_echoed(tmp_path, started):
    at = _open(tmp_path)
    at.radio("bt_form_pool").set_value("custom").run()
    assert "还没有填股票代码" in at.warning[0].value
    at.text_area("bt_form_symbols").set_value("600519，000333\n600519").run()
    assert not at.warning
    assert any(c.value.startswith("2 只：600519、000333") for c in at.caption), [c.value for c in at.caption]
    _start(at)
    assert started == [[*HEAD, "--strategy", "ma_cross", "--symbols", "600519,000333"]]


@pytest.mark.parametrize("change, said", [
    (lambda at: at.number_input("bt_form_ma_cross_fast").set_value(80), "“短均线”必须小于 长均线"),
    (lambda at: at.number_input("bt_form_ma_cross_slow").set_value(0), "“长均线”必须是不小于 1 的整数"),
    (lambda at: at.number_input("bt_form_trend_n").set_value(0), "“趋势过滤的均线天数”必须是"),
    (lambda at: at.number_input("bt_form_atr_k").set_value(-1.0), "“ATR 止损的倍数”必须是大于 0 的数"),
])
def test_illegal_values_are_named_in_plain_words_and_never_start(tmp_path, started, change, said):
    at = _open(tmp_path)
    change(at).run()
    assert said in at.warning[0].value, at.warning[0].value
    for key in ("fast", "slow", "atr_stop", "trend_filter", "--"):
        assert key not in at.warning[0].value, at.warning[0].value
    _start(at)
    assert started == [] and said in at.error[0].value


@pytest.mark.parametrize("text, said", [("60051", "60051 不是 6 位代码"), ("300750", "300750 不是沪深主板"),
                                        (" ".join(f"600{i:03d}" for i in range(51)), "填了 51 只，最多 50 只")])
def test_bad_codes_are_named(tmp_path, started, text, said):
    at = _open(tmp_path)
    at.radio("bt_form_pool").set_value("custom").run()
    at.text_area("bt_form_symbols").set_value(text).run()
    assert said in at.warning[0].value
    _start(at)
    assert started == []


def test_a_code_outside_the_listing_is_refused(tmp_path, started):
    from datetime import date

    import pandas as pd

    from quant.data.symbols import save_symbols

    save_symbols(pd.DataFrame({"symbol": ["600519"], "name": ["贵州茅台"]}), date(2026, 12, 1),
                 tmp_path / "data" / "symbols.parquet")
    at = _open(tmp_path)
    at.radio("bt_form_pool").set_value("custom").run()
    at.text_area("bt_form_symbols").set_value("600519 000333 000300").run()
    assert "000300 不在可选的范围里" in at.warning[0].value and "000333" not in at.warning[0].value


def test_reset_writes_the_config_values_back(tmp_path, started):
    at = _open(tmp_path)
    at.number_input("bt_form_ma_cross_fast").set_value(33).run()
    at.toggle("bt_form_atr_on").set_value(False).run()
    at.button("bt_form_reset").click().run()
    assert at.number_input("bt_form_ma_cross_fast").value == 20
    assert at.toggle("bt_form_atr_on").value is True


def test_a_date_range_goes_into_the_command_and_reset_clears_it(tmp_path, started):
    at = _open(tmp_path)
    assert [at.date_input(f"bt_form_{side}").value for side in ("from", "to")] == [None, None]
    at.date_input("bt_form_from").set_value(date(2020, 1, 1)).run()
    at.date_input("bt_form_to").set_value(date(2022, 12, 31)).run()
    assert not at.warning
    _start(at)
    assert started == [[*HEAD, "--strategy", "ma_cross", "--start", "2020-01-01", "--end", "2022-12-31"]]
    at.button("bt_form_reset").click().run()
    assert [at.date_input(f"bt_form_{side}").value for side in ("from", "to")] == [None, None]


def test_the_dates_are_still_there_after_a_look_at_another_page(tmp_path):
    at = _open(tmp_path)
    at.date_input("bt_form_from").set_value(date(2020, 1, 1)).run()
    at.date_input("bt_form_to").set_value(date(2022, 12, 31)).run()
    at = goto_page(goto_page(at, "信号池"), "回测报告")
    assert [at.date_input(f"bt_form_{side}").value for side in ("from", "to")] == [date(2020, 1, 1), date(2022, 12, 31)]


def test_a_reversed_range_is_named_and_never_starts(tmp_path, started):
    at = _open(tmp_path)
    at.date_input("bt_form_from").set_value(date(2022, 1, 1)).run()
    at.date_input("bt_form_to").set_value(date(2021, 6, 1)).run()
    assert "起始日 2022-01-01 要早于截止日 2021-06-01" in at.warning[0].value
    _start(at)
    assert started == [] and "要早于截止日" in at.error[0].value


def test_the_dates_can_go_back_to_when_the_index_begins_but_not_into_the_future(tmp_path):
    at = _open(tmp_path)
    for side in ("from", "to"):
        box = at.date_input(f"bt_form_{side}")
        assert (box.min, box.max) == (date(2005, 1, 1), date.today())
    assert "不选就从 2016-01-01 开始" in at.date_input("bt_form_from").proto.help


def test_start_sits_on_the_right_and_an_unreadable_config_does_not_break_the_page(tmp_path):
    assert sits_on_the_right(_open(tmp_path), "bt_form_start")
    (tmp_path / "config" / "settings.yaml").write_text("universe: [", encoding="utf-8")
    at = goto_page(AppTest.from_file(str(tmp_path / "app" / "dashboard.py"), default_timeout=30).run(), "回测报告")
    assert not at.exception, at.exception
    assert "读不出来" in at.warning[0].value


def test_different_stocks_are_visibly_different_runs(tmp_path):
    base = {"strategies": {"ma_cross": {"fast": 20, "slow": 60}}, "overlays": {}}
    _run_dir(tmp_path, "ma_cross_20260901_100000", universe=("600519", "000333"), **base)
    _run_dir(tmp_path, "ma_cross_20260902_100000", universe=("600519", "600036"), pool_source="custom", **base)
    _run_dir(tmp_path, "ma_cross_20260903_100000", universe=("000333", "600519"), pool_source="pool", **base)
    overview = _open(tmp_path).get("dataframe")[0].value
    assert overview["股票"].tolist() == ["A 组 · 信号池 2 只", "B 组 · 指定的 2 只", "A 组 · 2 只"]
    assert set(overview["参数"]) == {"短均线 20、长均线 60"}


def test_new_runs_show_benchmarks_and_old_ones_say_they_have_none(tmp_path):
    four = {"cagr": 0.02, "max_drawdown": -0.4, "sharpe": 0.5}
    _run_dir(tmp_path, "tsmom_20260901_100000")
    at = _open(tmp_path)
    assert any("没有存下同期基准" in c.value for c in at.caption)
    assert "qd-metric-sub" not in _blob(at)
    _run_dir(tmp_path, "tsmom_20260902_100000", metrics={
        "total_return": 0.1, "period": ["2016-01-04", "2026-08-31"],
        "benchmarks": {"hold": {"total_return": 0.5, **four}, "index": {"total_return": 0.05, **four}}})
    at = _open(tmp_path)
    blob = _blob(at)
    assert "跑输等权买入持有 40.0 个百分点，跑赢沪深300 5.0 个百分点" in blob
    assert 'class="qd-notice qd-notice-plain"' in blob, "这是结论，不是提醒，圆点不用警告色"
    assert blob.count('class="qd-metric-sub"') == 8 and "价格指数，不含分红" in blob
    assert not any("没有存下同期基准" in c.value for c in at.caption)


def test_empty_cells_in_tables_use_our_dash(tmp_path):
    _run_dir(tmp_path, "tsmom_20260901_100000")
    at = _open(tmp_path)
    tables = [t for t in at.get("dataframe") if "pnl" in t.value.columns]
    assert [t.proto.placeholder for t in tables] == [fmt.MISSING]


def test_trades_and_skipped_orders_name_the_stock(tmp_path):
    _run_dir(tmp_path, "tsmom_20260901_100000")
    (tmp_path / "output" / "tsmom_20260901_100000" / "skipped.csv").write_text(
        "date,symbol,reason\n2016-04-05,600036,涨停无法买入\n", encoding="utf-8")
    (tmp_path / "data").mkdir()
    save_symbols(pd.DataFrame({"symbol": ["000333", "600036"], "name": ["美的集团", "招商银行"]}),
                 date(2026, 9, 1), tmp_path / "data" / "symbols.parquet")
    names = [list(t.value["name"]) for t in _open(tmp_path).get("dataframe") if "name" in t.value.columns]
    assert names == [["美的集团"], ["招商银行"]]


def test_the_overfitting_warning_lives_in_the_help_dot(tmp_path):
    at = _open(tmp_path)
    assert "结果会偏好" in _blob(at)
    assert not any("结果会偏好" in c.value for c in at.caption)


SAVED = {"strategies": {"ma_cross": {"fast": 10, "slow": 30}, "tsmom": {"lookback": 250}},
         "overlays": {"trend_filter": {"enabled": False, "n": 200}, "atr_stop": {"enabled": True, "n": 14, "k": 2.5}}}
AGAIN = [*HEAD, "--strategy", "ma_cross", "--params", "fast=10,slow=30", "--trend-filter", "off", "--atr-stop", "14,2.5"]


def _default_pool() -> tuple[str, ...]:
    from quant.config import load_default_universe
    return load_default_universe(ROOT / "config" / "settings.yaml")


@pytest.mark.parametrize("stocks, extra", [
    (lambda: ("600036", "000333"), []),
    (lambda: ("600519", "000333"), ["--symbols", "600519,000333"]),
    (lambda: tuple(reversed(_default_pool())), ["--default-pool"]),
], ids=["就是现在的信号池", "池子已经换过", "默认池子"])
def test_an_old_run_can_be_repeated_with_its_own_settings(tmp_path, started, stocks, extra):
    _run_dir(tmp_path, "ma_cross_20260901_100000", universe=stocks(), **SAVED)
    at = _open(tmp_path)
    assert sits_on_the_right(at, "bt_form_again")
    assert any("重跑这次" in c.value for c in at.caption), "没有基准的旧回测要说清怎么补上"
    at.button("bt_form_again").click().run()
    assert not at.exception and started == [[*AGAIN, *extra]]


@pytest.mark.parametrize("picked, extra", [
    ({"start": "2020-01-01", "end": "2022-12-31"}, ["--start", "2020-01-01", "--end", "2022-12-31"]),
    ({"start": None, "end": "2022-12-31"}, ["--end", "2022-12-31"]),
    ({"start": None, "end": None}, []), (None, []),
], ids=["两个都选了", "只选了截止日", "都没选", "较早的回测没有这一项"])
def test_a_run_is_repeated_over_the_dates_it_was_given(tmp_path, started, picked, extra):
    _run_dir(tmp_path, "ma_cross_20260901_100000", universe=("600036", "000333"), range=picked, **SAVED)
    _open(tmp_path).button("bt_form_again").click().run()
    assert started == [[*AGAIN, *extra]]


def test_a_run_older_than_the_overlays_is_repeated_with_them_off(tmp_path, started):
    _run_dir(tmp_path, "tsmom_20260901_100000", universe=("600036", "000333"),
             strategies={"tsmom": {"lookback": 120}})
    _open(tmp_path).button("bt_form_again").click().run()
    assert started == [[*HEAD, "--strategy", "tsmom", "--params", "lookback=120",
                        "--trend-filter", "off", "--atr-stop", "off"]]


@pytest.mark.parametrize("name, snapshot", [
    ("ma_cross_20260901_100000", {}),
    ("gone_20260901_100000", {"universe": ("600519",), **SAVED}),
    ("ma_cross_20260901_100000", {"universe": ("300750",), **SAVED}),
    ("ma_cross_20260901_100000", {"universe": ("600519",), "overlays": {"trend_filter": {"days": 5}}}),
], ids=["没存设置", "策略已经没有了", "有不支持的股票", "读不懂的设置"])
def test_a_run_that_cannot_be_repeated_says_why_and_never_starts(tmp_path, started, name, snapshot):
    _run_dir(tmp_path, name, **snapshot)
    button = _open(tmp_path).button("bt_form_again")
    assert button.disabled and "没法照样重跑" in button.proto.help
    assert started == []


def test_a_run_cannot_be_repeated_while_something_is_running(tmp_path, started, monkeypatch):
    _run_dir(tmp_path, "ma_cross_20260901_100000", universe=("600036", "000333"), **SAVED)
    monkeypatch.setattr(process, "any_running", lambda runs_dir: "market_scan")
    assert _open(tmp_path).button("bt_form_again").disabled
