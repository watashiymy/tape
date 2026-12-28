import importlib.util
import io
import math
from pathlib import Path

import pandas as pd
import pytest

from quant.report import fmt, palette
from quant.report.metrics import ROUND_TRIP_COLUMNS
from quant.strategy import pipeline

ROOT = Path(__file__).resolve().parent.parent

_SPEC = importlib.util.spec_from_file_location(
    "run_market_scan", ROOT / "scripts" / "run_market_scan.py")
run_market_scan = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(run_market_scan)


def _col_format(col) -> str | None:
    return col["type_config"].get("format")


def _col_type(col) -> str:
    return col["type_config"]["type"]


def test_fmt_amount_groups_thousands():
    assert fmt.fmt_amount(290000000) == "290,000,000"
    assert fmt.fmt_amount(1234.0) == "1,234"


def test_fmt_amount_zero_and_negative():
    assert fmt.fmt_amount(0) == "0"
    assert fmt.fmt_amount(-12345.6) == "-12,346"


def test_fmt_amount_missing_values_show_dash():
    assert fmt.fmt_amount(None) == fmt.MISSING
    assert fmt.fmt_amount(float("nan")) == fmt.MISSING
    assert fmt.fmt_amount(float("inf")) == fmt.MISSING
    assert fmt.fmt_amount("暂无") == fmt.MISSING


def test_fmt_amount_huge_value_stays_readable():
    assert fmt.fmt_amount(1e15) == "1,000,000,000,000,000"


def test_fmt_amount_decimals_opt_in():
    assert fmt.fmt_amount(1234.5678, decimals=2) == "1,234.57"


def test_fmt_pct_takes_ratio_and_signs_it():
    assert fmt.fmt_pct(4.016) == "+401.60%"
    assert fmt.fmt_pct(1.161) == "+116.10%"
    assert fmt.fmt_pct(0.489) == "+48.90%"


def test_fmt_pct_negative_keeps_minus():
    assert fmt.fmt_pct(-0.3512) == "-35.12%"


def test_fmt_pct_zero_has_no_plus_sign():
    assert fmt.fmt_pct(0.0) == "0.00%"


def test_fmt_pct_tiny_negative_never_renders_minus_zero():
    assert fmt.fmt_pct(-1e-9) == "0.00%"
    assert fmt.fmt_pct(1e-9) == "0.00%"


def test_fmt_pct_missing_values_show_dash():
    assert fmt.fmt_pct(None) == fmt.MISSING
    assert fmt.fmt_pct(float("nan")) == fmt.MISSING
    assert fmt.fmt_pct(float("inf")) == fmt.MISSING


def test_fmt_pct_huge_value_groups_thousands():
    assert fmt.fmt_pct(120.0) == "+12,000.00%"


def test_fmt_pct_percent_points_are_not_ratios():
    # 扫描结果的 pct_chg 已经是百分点，不能交给 fmt_pct：-5.09 会显示成 -509%。
    assert fmt.fmt_pct(-5.09) == "-509.00%"


def test_direction_colors_are_forwarded_from_the_shared_palette():
    # 用 is 不用 ==：另抄一份同样的字面量，== 也会通过。
    assert fmt.UP is palette.UP
    assert fmt.DOWN is palette.DOWN
    assert fmt.NEUTRAL is palette.NEUTRAL


def test_direction_color_follows_a_share_convention():
    assert fmt.UP == "#DB4D4D"
    assert fmt.DOWN == "#3E9E7A"
    assert fmt.direction_color(0.12) == fmt.UP
    assert fmt.direction_color(-0.12) == fmt.DOWN


def test_direction_color_zero_is_neutral():
    assert fmt.direction_color(0) == fmt.NEUTRAL
    assert fmt.direction_color(0.0) == fmt.NEUTRAL


def test_direction_color_missing_is_neutral():
    assert fmt.direction_color(None) == fmt.NEUTRAL
    assert fmt.direction_color(float("nan")) == fmt.NEUTRAL
    assert fmt.direction_color("涨") == fmt.NEUTRAL


def test_direction_color_of_drawdown_is_green():
    assert fmt.direction_color(-0.3512) == fmt.DOWN


def test_direction_color_extreme_values():
    assert fmt.direction_color(1e15) == fmt.UP
    assert fmt.direction_color(-1e15) == fmt.DOWN


def test_scan_column_config_covers_scan_csv_columns():
    cfg = fmt.scan_column_config()
    assert set(cfg) <= set(run_market_scan.CSV_COLUMNS), \
        f"配置了不存在的列: {set(cfg) - set(run_market_scan.CSV_COLUMNS)}"
    for col in ("amount", "pct_chg", "amount_ratio_20d", "symbol"):
        assert col in cfg, f"扫描表的关键列 {col} 应有列配置"


def test_scan_column_config_amount_is_in_yi_and_right_aligned():
    amount = fmt.scan_column_config()["amount"]
    assert amount["alignment"] == "right"
    assert _col_format(amount) == "%.2f 亿"


def test_scan_column_config_pct_chg_is_signed():
    assert _col_format(fmt.scan_column_config()["pct_chg"]) == "%+.2f%%"


def test_scan_column_config_ratio_is_progress_column():
    ratio = fmt.scan_column_config()["amount_ratio_20d"]
    assert _col_type(ratio) == "progress"
    assert ratio["type_config"]["min_value"] == 0
    assert ratio["type_config"]["max_value"] == fmt.RATIO_BAR_MAX


def test_scan_column_config_ratio_bar_max_covers_real_data():
    assert fmt.RATIO_BAR_MAX >= 4.22


def test_trades_column_config_labels_every_column():
    assert set(fmt.trades_column_config()) == {*ROUND_TRIP_COLUMNS, "name"}


def test_trades_money_goes_to_the_cent_and_shares_are_whole():
    cfg = fmt.trades_column_config()
    for col in ("buy_price", "sell_price", "pnl"):
        assert _col_format(cfg[col]) == "%,.2f" and cfg[col]["alignment"] == "right", col
    assert _col_format(cfg["shares"]) == "%,d" and cfg["shares"]["alignment"] == "right"


def test_column_configs_are_plain_dicts_with_labels():
    for cfg in (fmt.scan_column_config(), fmt.trades_column_config()):
        for name, col in cfg.items():
            assert isinstance(col, dict), f"{name} 不是 dict，无法断言"
            assert col["label"], f"{name} 缺中文标签"


@pytest.mark.parametrize("builder", ["scan_column_config", "trades_column_config"])
def test_column_configs_are_fresh_objects(builder):
    build = getattr(fmt, builder)
    assert build() is not build()


_SIG_SPEC = importlib.util.spec_from_file_location(
    "run_daily_signal", ROOT / "scripts" / "run_daily_signal.py")
run_daily_signal = importlib.util.module_from_spec(_SIG_SPEC)
_SIG_SPEC.loader.exec_module(run_daily_signal)


def test_metric_labels_cover_exactly_the_metrics_json_keys():
    from quant.report.metrics import compute_metrics

    equity = pd.Series([1.0, 1.1], index=pd.to_datetime(["2016-01-04", "2026-08-26"]))
    assert set(fmt.METRIC_LABELS) == set(compute_metrics(equity, []))


def test_metric_labels_are_chinese_and_ordered_return_first():
    assert list(fmt.METRIC_LABELS)[0] == "total_return"
    assert fmt.METRIC_LABELS["total_return"] == "总收益率"


@pytest.mark.parametrize("key, value, text", [
    ("n_trades", 243, "243"),
    ("n_trades", 1243, "1,243"),
    ("total_return", 1.1642, "116.42%"),
    ("total_return", 12.5, "1,250.00%"),
    ("profit_factor", 1234.5, "1,234.50"),
    ("win_rate", 0.41975, "41.98%"),
    ("max_drawdown", -0.3512, "-35.12%"),
    ("sharpe", 0.9621, "0.96"),
    ("profit_factor", None, fmt.MISSING),
    ("avg_holding_days", None, fmt.MISSING),
    ("sharpe", float("nan"), fmt.MISSING),
    ("total_return", float("inf"), fmt.MISSING),
])
def test_fmt_metric(key, value, text):
    assert fmt.fmt_metric(key, value) == text


def test_fmt_metric_of_unknown_key_does_not_crash():
    assert fmt.fmt_metric("brand_new_metric", 1.5) == "1.50"


def test_metric_color_reds_the_gain_and_greens_the_drawdown():
    assert fmt.metric_color("total_return", 1.161) == fmt.UP
    assert fmt.metric_color("cagr", 0.0789) == fmt.UP
    assert fmt.metric_color("max_drawdown", -0.3512) == fmt.DOWN
    assert fmt.metric_color("total_return", -0.2) == fmt.DOWN


@pytest.mark.parametrize("key, value", [
    ("sharpe", -1.5),
    ("win_rate", 0.4198),
    ("profit_factor", 0.8),
    ("n_trades", 243),
    ("avg_holding_days", 12.5),
])
def test_metric_color_is_none_for_non_directional_metrics(key, value):
    assert fmt.metric_color(key, value) is None


@pytest.mark.parametrize("value", [0, 0.0, None, float("nan"), float("inf"), "涨"])
def test_metric_color_is_none_when_flat_or_missing(value):
    assert fmt.metric_color("total_return", value) is None


def test_signal_column_config_covers_signal_csv_columns():
    cfg = fmt.signal_column_config()
    known = {*run_daily_signal.CSV_COLUMNS, "name"}
    assert set(cfg) <= known, f"配置了不存在的列: {set(cfg) - known}"
    for col in ("symbol", "action", "close", "date", "strategy"):
        assert col in cfg, f"信号表的 {col} 列应有列配置"


def test_signal_column_config_close_is_right_aligned_number():
    close = fmt.signal_column_config()["close"]
    assert close["alignment"] == "right"
    assert _col_format(close) == "%.2f"


def test_signal_column_config_has_chinese_labels():
    for name, col in fmt.signal_column_config().items():
        assert col["label"], f"{name} 缺中文标签"


def test_signal_column_config_is_a_fresh_object():
    assert fmt.signal_column_config() is not fmt.signal_column_config()


def _css_of(styler) -> dict:
    # Styler 不调 _compute() 就不求值，ctx 一直是空的，断言全部通过却什么都没测。
    styler._compute()
    return {k: dict(v) for k, v in styler.ctx.items() if v}


def test_direction_styler_colors_up_red_and_down_green():
    df = pd.DataFrame({"symbol": ["000020", "600519"], "pct_chg": [-5.09, 3.2]})
    css = _css_of(fmt.direction_styler(df, ["pct_chg"]))
    assert css == {(0, 1): {"color": fmt.DOWN}, (1, 1): {"color": fmt.UP}}


def test_direction_styler_leaves_flat_and_missing_cells_uncolored():
    df = pd.DataFrame({"pct_chg": [0.0, float("nan"), float("inf")]})
    assert _css_of(fmt.direction_styler(df, ["pct_chg"])) == {}


def test_direction_styler_colors_by_the_same_rule_as_the_metric_cards():
    df = pd.DataFrame({"pct_chg": [-1e-9]})
    assert _css_of(fmt.direction_styler(df, ["pct_chg"])) == {(0, 0): {"color": fmt.DOWN}}


def test_direction_styler_ignores_columns_the_csv_does_not_have():
    df = pd.DataFrame({"symbol": ["000020"], "close": [11.74]})
    assert _css_of(fmt.direction_styler(df, ["pct_chg", "amount_ratio_20d"])) == {}


def test_direction_styler_survives_an_empty_frame():
    df = pd.DataFrame({"symbol": [], "pct_chg": []})
    assert _css_of(fmt.direction_styler(df, ["pct_chg"])) == {}


def test_direction_styler_does_not_touch_other_columns():
    df = pd.DataFrame({"close": [11.74], "pct_chg": [-5.09]})
    css = _css_of(fmt.direction_styler(df, ["pct_chg"]))
    assert list(css) == [(0, 1)], css


def test_direction_styler_keeps_the_underlying_frame_intact():
    df = pd.DataFrame({"symbol": ["000020"], "pct_chg": [-5.09]})
    styler = fmt.direction_styler(df, ["pct_chg"])
    assert styler.data is df
    assert df["symbol"].tolist() == ["000020"]


def _trades_df(rows: list[dict], columns: list[str] | None = None) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=columns or ["symbol", "action", "pnl"])


def test_symbol_trade_summary_counts_and_sums():
    df = _trades_df([
        {"symbol": "600519", "action": "buy", "pnl": None},
        {"symbol": "600519", "action": "sell", "pnl": 12345.6},
        {"symbol": "600519", "action": "buy", "pnl": None},
        {"symbol": "600519", "action": "sell", "pnl": -2345.6},
    ])
    assert fmt.symbol_trade_summary(df) == {
        "n_trades": 4, "n_buy": 2, "n_sell": 2, "pnl": pytest.approx(10000.0)}


def test_symbol_trade_summary_of_open_position_has_no_pnl():
    df = _trades_df([{"symbol": "600519", "action": "buy", "pnl": None}])
    out = fmt.symbol_trade_summary(df)
    assert out["n_trades"] == 1 and out["n_buy"] == 1 and out["n_sell"] == 0
    assert out["pnl"] is None


def test_symbol_trade_summary_of_empty_frame():
    assert fmt.symbol_trade_summary(_trades_df([])) == {
        "n_trades": 0, "n_buy": 0, "n_sell": 0, "pnl": None}


def test_symbol_trade_summary_without_pnl_column():
    df = _trades_df([{"symbol": "600519", "action": "buy"}],
                    columns=["symbol", "action"])
    assert fmt.symbol_trade_summary(df)["pnl"] is None


def test_symbol_trade_summary_ignores_inf_pnl():
    df = _trades_df([{"symbol": "600519", "action": "sell", "pnl": float("inf")},
                     {"symbol": "600519", "action": "sell", "pnl": 100.0}])
    assert fmt.symbol_trade_summary(df)["pnl"] == pytest.approx(100.0)


@pytest.mark.parametrize("name, label", [
    ("贵州茅台", "600519 贵州茅台"),
    (None, "600519"),
    ("", "600519"),
    (float("nan"), "600519"),
    ("   ", "600519"),
])
def test_symbol_label(name, label):
    assert fmt.symbol_label("600519", name) == label


def test_signed_color_is_the_shared_red_green_gate():
    assert fmt.signed_color(195.0) == fmt.UP
    assert fmt.signed_color(-195.0) == fmt.DOWN
    assert fmt.signed_color(0) is None
    assert fmt.signed_color(None) is None
    assert fmt.signed_color(float("nan")) is None
    assert fmt.signed_color("盈") is None


def test_metric_color_reuses_signed_color():
    assert fmt.metric_color("total_return", 1.161) == fmt.signed_color(1.161)


def test_scan_column_config_labels_every_column():
    assert set(fmt.scan_column_config()) == set(run_market_scan.CSV_COLUMNS)


def test_signal_column_config_labels_every_column():
    assert set(fmt.signal_column_config()) == {*run_daily_signal.CSV_COLUMNS, "name"}


@pytest.mark.parametrize("config, column, text", [
    (fmt.trades_column_config, "pnl", "-1,234,567.89"), (fmt.trades_column_config, "return", "+123.45%"),
    (fmt.trades_column_config, "buy_date", "2026-12-24"), (fmt.trades_column_config, "buy_price", "1,234.56"),
    (fmt.trades_column_config, "exit_reason", max(fmt.EXIT_LABELS.values(), key=len)),
    (fmt.trades_column_config, "shares", "130,000"), (fmt.trades_column_config, "holding_days", "1,234"),
    (fmt.runs_column_config, "股票", "W 组 · 默认池子 10 只"), (fmt.runs_column_config, "跑的时间", "2026-12-24 18:00"),
    (fmt.runs_column_config, "区间", "2016-01 ~ 2026-12"), (fmt.runs_column_config, "策略", "唐奇安通道突破"),
    (fmt.yearly_column_config, "year", "2026（到 12 月 24 日）"),
])
def test_the_longest_text_fits_its_column(config, column, text):
    # 表格的字是 14 像素：汉字 14，数字和数里的标点是等宽体 8.4，其余按在浏览器里量到的上限；左边留白 8。
    others = {" ": 4.7, "·": 7, "~": 9}
    need = 8 + sum(8.4 if c.isdigit() or c in "%+,-./:" else others.get(c, 14) for c in text)
    assert config()[column]["width"] >= need, need


def test_a_date_column_leaves_the_same_room_on_both_sides():
    assert fmt.DATE_WIDTH >= 8 + 8.4 * len("2026-12-24") + 8
    dates = [fmt.scan_column_config()["date"], fmt.signal_column_config()["date"], fmt.skipped_column_config()["date"],
             fmt.trades_column_config()["buy_date"], fmt.trades_column_config()["sell_date"]]
    assert {column["width"] for column in dates} == {fmt.DATE_WIDTH}


def _trips(*rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=list(ROUND_TRIP_COLUMNS))


def test_trades_show_the_name_and_put_the_profit_before_prices_and_shares():
    trips = _trips(("600519", "2026-01-05", 1400.0, 100, "2026-02-05", 1540.0, 13_800.0, 0.0985, 31, "signal"))
    shown = fmt.trades_display(trips, {"600519": "贵州茅台"})
    assert list(shown.columns) == ["symbol", "name", "buy_date", "sell_date", "pnl", "return", "holding_days",
                                   "exit_reason", "buy_price", "sell_price", "shares"]
    assert shown.loc[0, "name"] == "贵州茅台"
    assert fmt.trades_display(trips, {}).loc[0, "name"] == fmt.MISSING
    # “看图”那一列另算 66：1024 宽时表格只有 563 像素，盈亏要整列看得见
    config = fmt.trades_column_config()
    assert 66 + sum(config[c]["width"] for c in shown.columns[:5]) <= 563
    # 1440 宽时是 978 像素，所有的列都要看得见，不用横着滚。
    assert 66 + sum(config[c]["width"] for c in shown.columns) <= 978


def test_trades_put_the_newest_buy_first_and_spell_out_the_sell_side():
    trips = _trips(
        ("600519", "2026-01-05", 1400.0, 100, "2026-02-05", 1540.0, 13_800.0, 0.0985, 31, "atr_stop"),
        ("600519", "2026-03-02", 1500.0, 100, None, None, 2_000.0, 0.0133, 10, None),
        ("000333", "2026-01-05", 60.0, 500, "2026-01-20", 58.0, -1_100.0, -0.0367, 15, None))
    shown = fmt.trades_display(trips, {})
    assert shown["buy_date"].tolist() == ["2026-03-02", "2026-01-05", "2026-01-05"]
    assert shown["symbol"].tolist() == ["600519", "600519", "000333"], "同一天买的保持原来的次序"
    assert shown["sell_date"].tolist() == ["还没卖", "2026-02-05", "2026-01-20"]
    assert shown["exit_reason"].tolist() == [fmt.MISSING, "ATR 止损", fmt.MISSING]
    assert shown["return"].tolist() == pytest.approx([1.33, 9.85, -3.67])


def test_every_exit_reason_the_engine_can_write_has_a_label():
    assert fmt.EXIT_LABELS == {"signal": "策略转空仓", "atr_stop": "ATR 止损", "trend_filter": "跌破趋势线"}
    assert set(fmt.EXIT_LABELS) == {pipeline.EXIT_SIGNAL, pipeline.EXIT_ATR, pipeline.EXIT_TREND}


@pytest.mark.parametrize("period, years", [
    (("2024-01-02", "2025-12-31"), ["2024", "2025"]),
    (("2024-04-10", "2025-09-04"), ["2024（4 月 10 日起）", "2025（到 9 月 4 日）"]),
    (("2024-01-05", "2025-12-28"), ["2024", "2025"]),
    (("2024-01-08", "2025-12-26"), ["2024（1 月 8 日起）", "2025（到 12 月 26 日）"]),
])
def test_only_the_first_and_last_year_can_be_partial(period, years):
    table = pd.DataFrame({"year": [2024, 2025], "strategy": [0.1, -0.2], "benchmark": [0.05, 0.1],
                          "max_drawdown": [-0.03, -0.25]})
    assert fmt.yearly_display(table, period)["year"].tolist() == years


def test_a_run_inside_one_year_is_marked_as_less_than_a_year():
    table = pd.DataFrame({"year": [2024], "strategy": [0.1], "benchmark": [None], "max_drawdown": [0.0]})
    shown = fmt.yearly_display(table.astype({"benchmark": float}), ("2024-03-04", "2024-08-30"))
    assert shown["year"].tolist() == ["2024（不满一年）"]
    assert shown["excess"].isna().all(), "没有基准就没有超额"


def test_the_shown_gap_is_the_difference_of_the_shown_numbers():
    table = pd.DataFrame({"year": [2024], "strategy": [0.12344], "benchmark": [0.10006], "max_drawdown": [-0.1]})
    row = fmt.yearly_display(table, ("2024-01-02", "2024-12-31")).iloc[0]
    assert list(row.index) == ["year", "strategy", "benchmark", "excess", "max_drawdown"]
    # 0.12344 − 0.10006 = 2.338 个百分点，四舍五入是 2.34；表上写着 12.34 和 10.01，差是 2.33
    assert [f"{row[c]:.2f}" for c in ("strategy", "benchmark", "excess")] == ["12.34", "10.01", "2.33"]
    assert fmt.metric_gap("total_return", 0.10006, 0.12344)[0] == "+2.33 个百分点"


@pytest.mark.parametrize("key, a, b, text, color", [
    ("total_return", 0.10, 0.25, "+15.00 个百分点", fmt.UP),
    ("total_return", 0.25, 0.10, "-15.00 个百分点", fmt.DOWN),
    ("max_drawdown", -0.30, -0.10, "+20.00 个百分点", fmt.UP),
    ("sharpe", 0.5, 0.25, "-0.25", fmt.DOWN),
    ("n_trades", 40, 65, "+25", None),
    ("avg_holding_days", 30.0, 12.5, "-17.50", None),
    ("win_rate", 0.4, 0.4, "一样", None),
    ("win_rate", None, 0.4, fmt.MISSING, None),
    ("profit_factor", 1.5, float("inf"), fmt.MISSING, None),
])
def test_metric_gap_colors_better_red_and_worse_green(key, a, b, text, color):
    assert fmt.metric_gap(key, a, b) == (text, color)


_BT_SPEC = importlib.util.spec_from_file_location(
    "run_backtest", ROOT / "scripts" / "run_backtest.py")
run_backtest = importlib.util.module_from_spec(_BT_SPEC)
_BT_SPEC.loader.exec_module(run_backtest)


def test_skipped_column_config_matches_the_skipped_csv():
    cfg = fmt.skipped_column_config()
    assert set(cfg) == {*run_backtest.SKIPPED_COLUMNS, "name"}
    for name, col in cfg.items():
        assert col["label"], f"{name} 缺中文标签"


def test_skipped_reason_column_is_wide_enough_to_read():
    assert fmt.skipped_column_config()["reason"]["width"] == "medium"


def test_run_label_replaces_the_strategy_key_with_its_label():
    assert fmt.run_label("ma_cross_20260817_121152") == "双均线交叉 2026-08-17 12:11"
    assert fmt.run_label("donchian_20260824_151600") == "唐奇安通道突破 2026-08-24 15:16"


def test_run_stamp_label_leaves_shapes_it_does_not_recognise_alone():
    assert fmt.run_stamp_label("20260817_121152") == "2026-08-17 12:11"
    for odd in ("20260817", "2026-08-17", "abcdefgh_ijklmn", "", "20260817_12115"):
        assert fmt.run_stamp_label(odd) == odd, odd


def test_run_label_keeps_unknown_names_readable_and_never_raises():
    assert fmt.run_label("turtle_20260817_121152") == "turtle 2026-08-17 12:11"
    assert fmt.run_label("我改过名的目录") == "我改过名的目录"


@pytest.mark.parametrize("picked, text", [
    ({"start": "2022-01-01", "end": None}, "2022-01-01 起"), ({"start": None, "end": "2021-12-31"}, "到 2021-12-31"),
    ({"start": "2020-01-01", "end": "2021-12-31"}, "2020-01-01 ~ 2021-12-31"),
    ({"start": None, "end": None}, ""), (None, ""),
])
def test_a_title_carries_only_the_dates_somebody_picked(picked, text):
    snap = {"universe": ["600519"], "range": picked}
    parts = fmt.run_title("ma_cross_20261224_180000", snap, fmt.pool_groups([snap])).split("　")
    assert parts == ["双均线交叉 2026-12-24 18:00", "A 组 · 1 只", *([text] if text else [])]


def test_map_strategy_labels_touches_only_the_strategy_column():
    df = pd.DataFrame({"symbol": ["000333", "000020"],
                       "strategy": ["ma_cross", "donchian"],
                       "close": [71.5, 11.74]})
    out = fmt.map_strategy_labels(df)
    assert out["strategy"].tolist() == ["双均线交叉", "唐奇安通道突破"]
    assert out["symbol"].tolist() == ["000333", "000020"], "别的列一个字不许动"
    assert out["close"].tolist() == [71.5, 11.74]
    assert df["strategy"].tolist() == ["ma_cross", "donchian"], \
        "不许改原 df：预填（prefills）读的还是键"


def test_map_strategy_labels_passes_unknown_keys_and_absent_column_through():
    assert (fmt.map_strategy_labels(pd.DataFrame({"strategy": ["turtle"]}))
            ["strategy"].tolist() == ["turtle"])
    df = pd.DataFrame({"symbol": ["000333"]})
    assert fmt.map_strategy_labels(df).equals(df)


def test_map_strategy_labels_keeps_a_missing_strategy_cell_missing():
    df = pd.read_csv(io.StringIO("symbol,strategy\n000333,ma_cross\n600519,\n"),
                     dtype={"symbol": str})
    got = fmt.map_strategy_labels(df)["strategy"].tolist()
    assert got[0] == "双均线交叉"
    assert isinstance(got[1], float) and math.isnan(got[1]), \
        f"缺值被改成了 {got[1]!r}"


def test_map_action_labels_turns_both_casings_into_chinese_and_keeps_the_file_untouched():
    df = pd.DataFrame({"action": ["BUY", "SELL", "buy", "sell"], "close": [1.0, 2.0, 3.0, 4.0]})
    out = fmt.map_action_labels(df)
    assert out["action"].tolist() == ["买入", "卖出", "买入", "卖出"]
    assert df["action"].tolist() == ["BUY", "SELL", "buy", "sell"], "只在显示层换，原表不动"
    assert out["close"].tolist() == [1.0, 2.0, 3.0, 4.0]


def test_map_action_labels_passes_unknown_values_missing_cells_and_absent_column_through():
    df = pd.DataFrame({"action": ["HOLD", None], "x": [1, 2]})
    got = fmt.map_action_labels(df)["action"].tolist()
    assert got[0] == "HOLD" and pd.isna(got[1])
    plain = pd.DataFrame({"symbol": ["600519"]})
    assert fmt.map_action_labels(plain) is plain


def test_for_display_maps_strategy_keys_and_actions_together():
    df = pd.DataFrame({"strategy": ["ma_cross"], "action": ["BUY"]})
    out = fmt.for_display(df)
    assert out["strategy"].tolist() == ["双均线交叉"] and out["action"].tolist() == ["买入"]


def test_sharpe_label_and_action_help_speak_chinese():
    assert fmt.METRIC_LABELS["sharpe"] == "夏普比率"
    cfg = fmt.signal_column_config()["action"]
    help_text = cfg["help"] if isinstance(cfg, dict) else cfg.help
    assert "买入" in help_text and "卖出" in help_text
    assert "buy" not in help_text and "sell" not in help_text



def test_cn_month_day_has_no_zero_padding_and_accepts_datetimes():
    from datetime import date, datetime
    assert fmt.cn_month_day(date(2026, 9, 24)) == "9 月 24 日"
    assert fmt.cn_month_day(date(2026, 10, 1)) == "10 月 1 日"
    assert fmt.cn_month_day(datetime(2026, 1, 5, 16, 14)) == "1 月 5 日"
