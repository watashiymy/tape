import base64
import errno
import importlib.util
import json
import re
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qsl

import pandas as pd
import pytest
import streamlit as st
from streamlit.proto.WidgetStates_pb2 import WidgetState
from streamlit.testing.v1 import AppTest

from quant.backtest.costs import commission, stamp_tax
from quant.config import load_settings
from quant.journal import export, schema, store
from quant.market import store as market_store
from tests.conftest import (action_button_keys, app_module, click_row_button, copy_app,
                            edit_table, element_path, element_slot, goto_page, make_bars,
                            path_to_element, sits_on_the_right)

ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG = ROOT / "config" / "settings.yaml"
PAGE = "记账"
REPORT_PAGE = "持仓与盈亏"
SIGNALS_PAGE = "信号"
COSTS = load_settings(REAL_CONFIG).costs

SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
SIGNAL_HEADER = "date,symbol,strategy,action,close\n"

TODAY = date.today()
D_BUY = date(2026, 8, 3)
D_SELL = date(2026, 8, 24)


def _load_journal_ui():
    spec = importlib.util.spec_from_file_location("qd_journal_ui_probe",
                                                  ROOT / "app" / "journal_ui.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qd_journal_ui_probe"] = mod
    spec.loader.exec_module(mod)
    return mod


jui = _load_journal_ui()


def _root(tmp_path: Path) -> Path:
    config = tmp_path / "config" / "settings.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REAL_CONFIG, config)
    return tmp_path


def _trades_path(tmp_path: Path) -> Path:
    return tmp_path / "journal" / "trades.csv"


def _journal(tmp_path: Path, *rows) -> Path:
    records = []
    for i, row in enumerate(rows, 1):
        record = schema.apply_defaults(row, costs=COSTS)
        record["trade_id"] = f"T{i}"
        records.append(record)
    path = _trades_path(tmp_path)
    store.save_trades(pd.DataFrame(records, columns=list(schema.COLUMNS)), path)
    return path


def _buy(**over) -> dict:
    row = dict(date=D_BUY, symbol="000333", name="美的集团", kind="buy",
               shares=1000.0, price=71.5, source="ma_cross", reason="20日线金叉")
    row.update(over)
    return row


def _sell(**over) -> dict:
    row = dict(date=D_SELL, symbol="000333", kind="sell", shares=1000.0, price=75.0,
               source="ma_cross", reason="跌破20日线")
    row.update(over)
    return row


def _cache(tmp_path: Path, symbol: str = "000333", *, low=70.0, high=73.0,
           close=72.0, day: date = D_BUY) -> None:
    cache = tmp_path / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    make_bars([
        {"date": str(day - timedelta(days=1)), "open": low, "high": high, "low": low,
         "close": low, "volume": 1000, "amount": 1e7},
        {"date": str(day), "open": low, "high": high, "low": low, "close": close,
         "volume": 1000, "amount": 1e7},
    ]).to_parquet(cache / f"{symbol}.parquet")


def _page(tmp_path: Path, page: str = PAGE) -> AppTest:
    return goto_page(
        AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), page)


def _texts(at: AppTest) -> str:
    parts = [e.proto.body for e in at.get("html")]
    for kind in ("markdown", "caption", "warning", "error", "info", "success", "text"):
        parts += [getattr(e, "value", "") or "" for e in at.get(kind)]
    return "\n".join(str(p) for p in parts)


def _frames(at: AppTest) -> list[pd.DataFrame]:
    return [e.value for e in at.get("dataframe")]


_STATES = {
    "空日志": lambda root: None,
    "有数据": lambda root: _journal(root, _buy(), _sell()),
    "有一致性告警": lambda root: _journal(root, _buy(shares=100.0),
                                    _sell(shares=500.0)),
}


@pytest.mark.parametrize("state", list(_STATES))
@pytest.mark.parametrize("page", [PAGE, REPORT_PAGE])
def test_each_subpage_renders_every_journal_state(tmp_path, page, state):
    root = _root(tmp_path)
    _STATES[state](root)
    at = _page(root, page)
    assert not at.exception, f"{page} × {state} 抛异常: {at.exception}"


@pytest.mark.parametrize("page", [PAGE, REPORT_PAGE])
def test_an_empty_journal_says_so_in_words(tmp_path, page):
    at = _page(_root(tmp_path), page)
    assert not at.exception, at.exception
    assert "还没有" in _texts(at) or "还没记过" in _texts(at), _texts(at)


@pytest.mark.parametrize("page", [PAGE, REPORT_PAGE])
def test_empty_journal_shows_no_fabricated_zero_pnl(tmp_path, page):
    at = _page(_root(tmp_path), page)
    assert not at.exception, at.exception
    text = _texts(at)
    assert "0.00" not in text, f"空日志页面上出现了编出来的 0：{text}"


def test_journal_with_data_renders_positions_and_pnl(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    _cache(root, close=76.0, day=D_SELL)
    at = _page(root, REPORT_PAGE)

    assert not at.exception, at.exception
    text = _texts(at)
    assert "美的集团" in text or any("000333" in str(f.values) for f in _frames(at))


def test_realized_pnl_matches_the_hand_computed_number(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root, REPORT_PAGE)

    assert not at.exception, at.exception
    # 成本 71,500 + 佣金 17.88；净得 75,000 − 佣金 18.75 − 印花税 37.50；相减得 3,425.87
    assert "3,425.87" in _texts(at), _texts(at)


def _notices(at: AppTest) -> list:
    return [e for e in at.get("html") if 'class="qd-notice"' in e.proto.body
            and not e.proto.body.lstrip().startswith("<style>")]


def _notice_texts(at: AppTest) -> str:
    return "\n".join(e.proto.body for e in _notices(at))


def _links(at: AppTest) -> dict[str, str]:
    return {el.proto.label: el.proto.page for el in at.main.get("page_link")
            if "帮助中心" not in el.proto.label}


def test_oversell_warning_is_visible_and_does_not_break_the_page(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(shares=100.0), _sell(shares=500.0))
    at = _page(root, REPORT_PAGE)

    assert not at.exception, at.exception
    text = _notice_texts(at)
    assert "美的集团（000333）" in text and str(D_SELL) in text, text
    assert "卖出 500 股" in text and "那时手里只有 100 股" in text, text


def test_a_row_the_engine_cannot_read_is_reported_not_swallowed(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    text = path.read_text(encoding="utf-8-sig").replace(",1000.0,71.5,", ",,,", 1)
    path.write_text("﻿" + text, encoding="utf-8")
    at = _page(root, REPORT_PAGE)

    assert not at.exception, at.exception
    assert "跳过" in _texts(at), _texts(at)


def test_the_report_page_tucks_the_two_closed_trade_tables_into_tabs(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root, REPORT_PAGE)

    assert not at.exception, at.exception
    labels = [t.label for t in at.get("tab")]
    assert labels == ["平仓明细", "来源对比"], labels


def _half_closed(root: Path) -> None:
    _journal(root, _buy(), _sell(shares=500.0))
    _cache(root, close=76.0, day=D_SELL)


def test_dashboard_shows_the_six_hand_computed_metrics(tmp_path):
    root = _root(tmp_path)
    _half_closed(root)
    at = _page(root, REPORT_PAGE)

    assert not at.exception, at.exception
    blob = "".join(e.proto.body for e in at.get("html"))
    # 卖 500 股：净得 37,500 − 9.38 − 18.75 = 37,471.87，减一半成本 35,758.94，已实现 1,712.93
    # 剩 500 股：市值 76 × 500 = 38,000，减成本 35,758.94，浮动 2,241.06；两项相加 3,953.99
    for label, value in [("已实现总收益（含分红）", "1,712.93"),
                         ("当前持仓市值", "38,000.00"),
                         ("浮动盈亏", "2,241.06"),
                         ("总盈亏（已实现+浮动）", "3,953.99")]:
        assert f">{label}</div>" in blob, f"缺指标卡 {label}"
        assert value in blob, f"{label} 的值不对（该是 {value}）：{blob}"
    assert ">胜率</div>" in blob and ">盈亏比</div>" in blob


def test_dashboard_renders_everything_when_there_is_data(tmp_path):
    root = _root(tmp_path)
    _half_closed(root)
    at = _page(root, REPORT_PAGE)

    assert not at.exception, at.exception
    assert len(at.get("plotly_chart")) == 2, "该有曲线与来源对比两张 plotly 图"
    assert len(_weights_html(at)) == 1, "该有一块持仓占比"


def test_unpriced_positions_show_dash_and_an_honest_note(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root, REPORT_PAGE)

    assert not at.exception, at.exception
    blob = "".join(e.proto.body for e in at.get("html"))
    for label in ("当前持仓市值", "浮动盈亏", "总盈亏（已实现+浮动）"):
        assert f'>{label}</div><div class="qd-metric-value">—<' in blob, \
            f"{label} 缺市价时该显示 —：{blob}"
    text = _texts(at)
    assert "1 只" in text and "无市价" in text, text


def test_empty_journal_dashboard_offers_guidance_not_an_empty_chart(tmp_path):
    at = _page(_root(tmp_path), REPORT_PAGE)
    assert not at.exception, at.exception
    assert len(at.get("plotly_chart")) == 0, "空日志不该画任何图"
    assert [c.value for c in at.main.caption] == [_guide().JOURNAL_NO_CURVE], \
        [c.value for c in at.main.caption]


def test_the_page_admits_why_it_is_yuan_not_percent(tmp_path):
    root = _root(tmp_path)
    _half_closed(root)
    at = _page(root, REPORT_PAGE)
    assert "本金" in _texts(at), _texts(at)


def test_dashboard_metrics_hand_computed_with_a_price_gap():
    from quant.journal.pnl import Position

    summary = {"total_realized": 1712.93, "realized_pnl": 1712.93, "dividends": 0.0,
               "n_trades": 1, "win_rate": 1.0, "profit_factor": None,
               "avg_holding_days": 21.0}
    positions = (Position("000333", "美的集团", 500.0, 35758.94, 71.5179),
                 Position("600519", "贵州茅台", 100.0, 160000.0, 1600.0))
    metrics, unpriced = jui.dashboard_metrics(
        summary, positions, {"000333": 76.0, "600519": float("nan")})

    assert unpriced == 1
    by_label = {label: (text, color) for label, text, color in metrics}
    # 市值 500 × 76 = 38,000；浮动 38,000 − 35,758.94 = 2,241.06；总盈亏 1,712.93 + 2,241.06 = 3,953.99
    assert by_label["已实现总收益（含分红）"] == ("1,712.93", jui.fmt.UP)
    assert by_label["当前持仓市值"][0] == "38,000.00"
    assert by_label["浮动盈亏"] == ("2,241.06", jui.fmt.UP)
    assert by_label["总盈亏（已实现+浮动）"] == ("3,953.99", jui.fmt.UP)
    assert by_label["胜率"][0] == "1 胜 0 负"
    assert by_label["盈亏比"][0] == jui.FEW_CLOSED


def test_dashboard_metrics_all_dashes_when_nothing_is_known():
    from quant.journal.pnl import compute_pnl

    report = compute_pnl(store.empty_trades())
    metrics, unpriced = jui.dashboard_metrics(report.summary, report.positions, {})
    assert unpriced == 0
    assert [text for _l, text, _c in metrics] == ["—"] * 6
    assert all(color is None for _l, _t, color in metrics)


def test_dashboard_metrics_hide_the_total_when_floating_is_unknowable():
    from quant.journal.pnl import Position

    summary = {"total_realized": 1712.93, "realized_pnl": 1712.93, "dividends": 0.0,
               "n_trades": 1, "win_rate": 1.0, "profit_factor": None,
               "avg_holding_days": 21.0}
    positions = (Position("000333", "美的集团", 500.0, 35758.94, 71.5179),)
    metrics, unpriced = jui.dashboard_metrics(summary, positions, {})

    assert unpriced == 1
    by_label = {label: text for label, text, _c in metrics}
    assert by_label["已实现总收益（含分红）"] == "1,712.93"
    assert by_label["当前持仓市值"] == "—"
    assert by_label["浮动盈亏"] == "—"
    assert by_label["总盈亏（已实现+浮动）"] == "—"


def _walk(node):
    for child in getattr(node, "children", {}).values():
        yield child
        yield from _walk(child)


def test_the_entry_page_keeps_the_form_in_a_card(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root)
    assert not at.exception, at.exception
    cards = [n for n in _walk(at._tree)
             if getattr(n, "type", "") == "flex_container"
             and n.proto.flex_container.border]
    assert len(cards) == 1, f"录入表单应恰好一个卡片容器，实际 {len(cards)} 个"
    inside = list(_walk(cards[0]))
    assert any(getattr(e, "key", None) == jui.SUBMIT_KEY for e in inside), \
        "「记这一笔」不在卡片里"
    assert not any(getattr(e, "key", None) == jui.OTHER_SUBMIT_KEY for e in inside), \
        "「其他记录」不该再挤在录入卡片里"
    assert at.button(key=jui.OTHER_SUBMIT_KEY), "「其他记录」的入口不能丢"
    submit = at.button(key=jui.SUBMIT_KEY)
    assert (submit.label, submit.proto.icon) == ("记这一笔", ":material/add:"), \
        "按钮的图标走 icon=，不拼在文字前面（2026-11-16）"
    editors = [e for e in _walk(at._tree)
               if getattr(e, "type", "") == "dataframe" and e.proto.id]
    assert editors, "找不到日志编辑表"
    assert not any(e is i for e in editors for i in inside), "历史表不该被收进卡片"


def _fill_entry(at: AppTest, *, symbol="000333", shares=1000.0, price=71.5,
                day: date = D_BUY, kind="buy", reason="20日线金叉") -> AppTest:
    at.button_group(key=jui.KIND_KEY).set_value(kind)
    at.date_input(key=jui.DATE_KEY).set_value(day)
    at.text_input(key=jui.SYMBOL_KEY).set_value(symbol)
    at = at.run()
    at.number_input(key=jui.SHARES_KEY).set_value(shares)
    at.number_input(key=jui.PRICE_KEY).set_value(price)
    at.text_input(key=jui.REASON_KEY).set_value(reason)
    return at.run()


def test_recording_a_trade_writes_one_row_with_computed_costs(tmp_path):
    root = _root(tmp_path)
    _cache(root)
    at = _fill_entry(_page(root))
    at = at.button(key=jui.SUBMIT_KEY).click().run()

    assert not at.exception, at.exception
    saved = store.load_trades(_trades_path(root))
    assert len(saved) == 1, saved
    row = saved.iloc[0]
    assert row["symbol"] == "000333"
    assert row["kind"] == "buy"
    assert row["amount"] == 71500.0
    assert row["fee"] == round(commission(71500.0, COSTS), 2) == 17.88
    assert row["tax"] == 0.0
    assert row["trade_id"], "落盘的行必须带 store 发的主键"


def test_a_first_trade_before_any_scan_is_not_called_unlisted(tmp_path):
    root = _root(tmp_path)
    _cache(root)
    at = _fill_entry(_page(root))
    at = at.button(key=jui.SUBMIT_KEY).click().run()
    assert not at.exception, at.exception
    assert len(store.load_trades(_trades_path(root))) == 1
    assert "清单" not in _texts(at) and "请复核" not in _texts(at), _texts(at)


def test_a_recorded_sell_gets_the_stamp_tax_of_its_trade_date(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _fill_entry(_page(root), kind="sell", shares=1000.0, price=75.0, day=D_SELL,
                     reason="跌破20日线")
    at = at.button(key=jui.SUBMIT_KEY).click().run()

    assert not at.exception, at.exception
    saved = store.load_trades(_trades_path(root))
    sell = saved[saved["kind"] == "sell"].iloc[0]
    assert sell["tax"] == round(stamp_tax(75000.0, D_SELL, COSTS), 2) == 37.5


def test_the_name_and_the_price_range_are_filled_in_from_local_data(tmp_path):
    root = _root(tmp_path)
    _cache(root, low=70.0, high=73.0)
    (root / "output" / "scan").mkdir(parents=True, exist_ok=True)
    (root / "output" / "scan" / "2026-08-03.csv").write_text(
        SCAN_HEADER + "2026-08-03,000333,美的集团,ma_cross,71.5,1.2,3e8,1.8\n",
        encoding="utf-8")
    at = _fill_entry(_page(root))

    text = _texts(at)
    assert "美的集团" in text, text
    assert "70.00" in text and "73.00" in text, f"没带出当日价格区间：{text}"


def test_the_fee_input_is_prefilled_by_the_cost_model(tmp_path):
    at = _fill_entry(_page(_root(tmp_path)))
    # 佣金 1000 × 71.50 × 0.00025 = 17.875
    assert at.number_input(key=jui.FEE_KEY).value == 17.88
    assert at.number_input(key=jui.TAX_KEY).value == 0.0


def test_changing_the_price_recomputes_the_prefilled_fee(tmp_path):
    at = _fill_entry(_page(_root(tmp_path)))
    at.number_input(key=jui.PRICE_KEY).set_value(100.0)
    at = at.run()
    # 佣金 1000 × 100.00 × 0.00025 = 25.00
    assert at.number_input(key=jui.FEE_KEY).value == 25.0


def test_the_date_picker_cannot_even_reach_the_future(tmp_path):
    root = _root(tmp_path)
    at = _fill_entry(_page(root))
    assert at.date_input(key=jui.DATE_KEY).proto.max == TODAY.isoformat()

    at.date_input(key=jui.DATE_KEY).set_value(TODAY + timedelta(days=1))
    at = at.run()
    assert not at.exception, at.exception
    assert at.date_input(key=jui.DATE_KEY).value == TODAY, "居然选出了明天"


def test_old_trades_can_still_be_recorded(tmp_path):
    at = _fill_entry(_page(_root(tmp_path)))
    assert at.date_input(key=jui.DATE_KEY).proto.min == jui.EARLIEST_DAY.isoformat()


def test_editing_a_date_into_the_future_is_refused(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _page(root)
    # 改格子和点保存必须在同一次注入里：AppTest 不会把 st.data_editor 的改动带到下一次 run，
    # 分开做的话改动会丢，而「文件没变」的断言照样通过。
    at = edit_table(at, {0: {"date": str(TODAY + timedelta(days=1))}},
                    dataframe=_log_table_index(at), click=jui.SAVE_KEY)

    assert not at.exception, at.exception
    assert path.read_bytes() == before, "未来日期竟然落盘了"
    assert "晚于今天" in "".join(str(e.value) for e in at.error), \
        [str(e.value) for e in at.error]


def test_a_price_outside_the_day_range_is_recorded_with_a_warning(tmp_path):
    root = _root(tmp_path)
    _cache(root, low=70.0, high=73.0)
    at = _fill_entry(_page(root), price=715.0)
    at = at.button(key=jui.SUBMIT_KEY).click().run()

    assert not at.exception, at.exception
    assert len(store.load_trades(_trades_path(root))) == 1, "警告不该阻断落盘"
    warnings = "\n".join(str(w.value) for w in at.warning)
    assert "区间" in warnings and "715" in warnings, warnings


def test_recording_without_shares_is_refused(tmp_path):
    root = _root(tmp_path)
    at = _page(root)
    at.date_input(key=jui.DATE_KEY).set_value(D_BUY)
    at.text_input(key=jui.SYMBOL_KEY).set_value("000333")
    at = at.run()
    at.number_input(key=jui.PRICE_KEY).set_value(71.5)
    at = at.run()
    at = at.button(key=jui.SUBMIT_KEY).click().run()

    assert not at.exception, at.exception
    assert "".join(str(e.value) for e in at.error)
    assert not _trades_path(root).exists()


def test_other_records_can_be_entered_too(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root)
    at.button_group(key=jui.OTHER_KIND_KEY).set_value("dividend")
    at.date_input(key=jui.OTHER_DATE_KEY).set_value(D_SELL)
    at.text_input(key=jui.OTHER_SYMBOL_KEY).set_value("000333")
    at = at.run()
    at.number_input(key=jui.OTHER_AMOUNT_KEY).set_value(320.0)
    at = at.run()
    at = at.button(key=jui.OTHER_SUBMIT_KEY).click().run()

    assert not at.exception, at.exception
    saved = store.load_trades(_trades_path(root))
    assert list(saved["kind"]) == ["buy", "dividend"], saved
    assert saved.iloc[1]["amount"] == 320.0


def test_an_unreadable_config_disables_only_the_entry_form(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    (root / "config" / "settings.yaml").write_text("universe: [", encoding="utf-8")
    at = _page(root)

    assert not at.exception, at.exception
    assert not [b for b in at.button if b.key == jui.SUBMIT_KEY], "配置坏了还能录入"
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])]
    assert shown, "配置坏了不该连日志表一起藏起来"

    at = goto_page(at, REPORT_PAGE)
    assert not at.exception, at.exception
    assert "3,425.87" in _texts(at), "配置坏了不该连盈亏一起藏起来"


def test_the_entry_page_offers_restore_instead_of_naming_the_backup_file(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    store.save_trades(store.load_trades(path), path)
    at = _page(root)

    assert not at.exception, at.exception
    text = _texts(at)
    assert "trades.csv.bak" not in text, f"记账页还在要求使用者认识备份文件：{text}"
    button = at.button(key=jui.RESTORE_KEY)
    assert (button.label, button.proto.icon) == ("恢复上一版", ":material/undo:")
    assert button.proto.help == _guide().JOURNAL_RESTORE_HELP and "只留一版" in button.proto.help
    assert ".bak" not in button.proto.help
    assert not button.disabled and not at.get("checkbox"), "点了先问一句，不用先勾"


def test_the_restore_button_is_disabled_and_explained_before_the_first_save(tmp_path):
    root = _root(tmp_path)
    at = _page(root)

    assert not at.exception, at.exception
    button = at.button(key=jui.RESTORE_KEY)
    assert button.label == "恢复上一版" and button.disabled
    assert "第一次保存" in button.proto.help, button.proto.help


def test_restoring_swaps_the_journal_with_its_backup_end_to_end(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    two_rows = path.read_bytes()
    at = _page(root)
    at = _delete(at, 1)
    assert len(store.load_trades(path)) == 1
    one_row = path.read_bytes()

    at = _ask_restore(at)
    assert not at.exception, at.exception
    assert path.read_bytes() == one_row, "还没确认，文件一个字节都不许动"
    at = _answer(at, keys=RESTORE_ANSWERS)

    assert not at.exception, at.exception
    assert path.read_bytes() == two_rows, "没换回上一版"
    assert store.backup_path(path).read_bytes() == one_row, "刚才那版该成为新的备份"
    assert any("已恢复上一版" in t.value for t in at.toast), [t.value for t in at.toast]
    assert _dialog(at) is None, "换完了，确认框还开着"

    at = _restore(at)
    assert path.read_bytes() == one_row, "再点一次应该换回来"
    assert store.backup_path(path).read_bytes() == two_rows


def test_deleting_really_leaves_a_backup_behind(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _page(root)

    at = _delete(at, 1)

    assert not at.exception, at.exception
    assert len(store.load_trades(path)) == 1, "删除没生效，这条测的就不是备份了"
    assert store.backup_path(path).read_bytes() == before
    assert len(store.load_trades(store.backup_path(path))) == 2


def _spy_downloads(monkeypatch) -> list[dict]:
    """AppTest 里的下载按钮只带一个媒体 URL，拿不到字节，所以截下传给 st.download_button 的 data。"""
    captured: list[dict] = []

    def _download_button(label, data, file_name=None, mime=None, **kwargs):
        captured.append({"label": label, "data": data, "file_name": file_name,
                         "mime": mime, "key": kwargs.get("key")})
        return False

    monkeypatch.setattr(st, "download_button", _download_button)
    return captured


def test_both_export_buttons_are_offered(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)

    keys = {e.proto.id.split("-")[-1] for e in at.get("download_button")}
    assert {jui.CSV_KEY, jui.XLSX_KEY} <= keys, keys


def test_the_exported_csv_carries_the_bom(tmp_path, monkeypatch):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    captured = _spy_downloads(monkeypatch)
    at = _page(root)

    assert not at.exception, at.exception
    csv = [c for c in captured if c["key"] == jui.CSV_KEY]
    assert len(csv) == 1, captured
    assert csv[0]["data"][:3] == b"\xef\xbb\xbf", csv[0]["data"][:8]
    assert csv[0]["file_name"].endswith(".csv")
    assert csv[0]["mime"] == export.CSV_MIME


def test_the_export_contains_exactly_the_filtered_rows(tmp_path, monkeypatch):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell(), _buy(symbol="600519", name="贵州茅台",
                                        shares=100.0, price=1600.0,
                                        source="discretionary", reason="跌到心理价位"))
    captured = _spy_downloads(monkeypatch)
    at = _page(root)
    at.multiselect(key=jui.FILTER_SYMBOL_KEY).set_value(["600519"])
    at = at.run()

    assert not at.exception, at.exception
    csv = [c for c in captured if c["key"] == jui.CSV_KEY][-1]
    text = csv["data"].decode("utf-8-sig")
    assert "600519" in text and "000333" not in text, text
    xlsx = [c for c in captured if c["key"] == jui.XLSX_KEY][-1]
    assert xlsx["data"][:2] == b"PK", "xlsx 不是一个 zip 容器"
    assert xlsx["mime"] == export.EXCEL_MIME


def test_filtering_narrows_the_log_table(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = at.run()

    assert not at.exception, at.exception
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])]
    assert shown, "找不到日志表"
    assert list(shown[0]["trade_id"]) == ["T2"], shown[0]


def test_filtering_does_not_change_positions_or_pnl(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["buy"])
    at = at.run()
    assert not at.exception, at.exception

    at = goto_page(at, REPORT_PAGE)
    assert not at.exception, at.exception
    assert "3,425.87" in _texts(at), "只筛出买入之后，已实现盈亏被算成了别的数"


def test_reason_keyword_filter_is_wired_up(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    at.text_input(key=jui.FILTER_REASON_KEY).set_value("跌破")
    at = at.run()

    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])]
    assert list(shown[0]["trade_id"]) == ["T2"], shown[0]


def _log_table_index(at: AppTest) -> int:
    # AppTest 里 st.data_editor 也是 dataframe 元素，靠 proto.id 不为空认出来
    editable = [i for i, e in enumerate(at.get("dataframe")) if e.proto.id]
    assert editable, "日志表不是 st.data_editor（没有可编辑的表）"
    return editable[0]


def test_editing_a_cell_and_saving_rewrites_that_row_only(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    at = edit_table(at, {0: {"reason": "改成别的理由"}},
                    dataframe=_log_table_index(at), click=jui.SAVE_KEY)

    assert not at.exception, at.exception
    saved = store.load_trades(_trades_path(root))
    assert list(saved["reason"]) == ["改成别的理由", "跌破20日线"], saved


def _resend_edits(at: AppTest, states, edits: dict[int, dict] | None) -> None:
    """浏览器每一轮都会把表里没保存的改动原样送回来，AppTest 不会，要自己带上。"""
    if not edits:
        return
    table: WidgetState = states.widgets.add()
    table.id = at.get("dataframe")[_log_table_index(at)].proto.id
    table.string_value = json.dumps({
        "edited_rows": {str(r): cells for r, cells in edits.items()},
        "added_rows": [], "deleted_rows": []})


def _delete_states(at: AppTest, row: int, edits: dict[int, dict] | None = None):
    editor = at.get("dataframe")[_log_table_index(at)]
    assert jui.DELETE_COLUMN in editor.proto.button_click_widgets, \
        f"历史表没有删除按钮那一列: {dict(editor.proto.button_click_widgets)}"
    states = at._tree.get_widget_states()
    _resend_edits(at, states, edits)
    click: WidgetState = states.widgets.add()
    click.id = editor.proto.button_click_widgets[jui.DELETE_COLUMN]
    click.string_trigger_value.data = json.dumps({"row": row, "label": jui.DELETE_LABEL})
    return states


def _click_delete(at: AppTest, row: int, *, edits: dict[int, dict] | None = None) -> AppTest:
    return at._run(widget_state=_delete_states(at, row, edits))


DELETE_ANSWERS = (jui.DELETE_OK_KEY, jui.DELETE_CANCEL_KEY)
RESTORE_ANSWERS = (jui.RESTORE_OK_KEY, jui.RESTORE_CANCEL_KEY)


def _answer(at: AppTest, confirm: bool = True, *, edits: dict[int, dict] | None = None,
            keys: tuple[str, str] = DELETE_ANSWERS) -> AppTest:
    """浏览器里点这一下只重跑确认框那一块，AppTest 只会整页重跑。
    确认框每一轮都在页尾重开，所以框里的按钮照样接得到，走的是同一段代码。
    """
    assert _dialog(at) is not None, "确认框没开，没有按钮可点"
    states = at._tree.get_widget_states()
    _resend_edits(at, states, edits)
    return at._run(widget_state=_press(at, states, keys[0] if confirm else keys[1]))


def _press(at: AppTest, states, key: str):
    pressed: WidgetState = states.widgets.add()
    pressed.id = at.button(key=key).id
    pressed.trigger_value = True
    return states


def _ask_restore(at: AppTest, *, edits: dict[int, dict] | None = None) -> AppTest:
    states = at._tree.get_widget_states()
    _resend_edits(at, states, edits)
    return at._run(widget_state=_press(at, states, jui.RESTORE_KEY))


def _restore(at: AppTest, confirm: bool = True) -> AppTest:
    return _answer(_ask_restore(at), confirm, keys=RESTORE_ANSWERS)


def _delete(at: AppTest, row: int, *, edits: dict[int, dict] | None = None,
            confirm: bool = True) -> AppTest:
    at = _click_delete(at, row, edits=edits)
    assert not at.exception, at.exception
    return _answer(at, confirm, edits=edits)


def _dismiss(at: AppTest) -> AppTest:
    """点 ×、按 Esc、点框外，前端都当成对 dialog.id 的一次点击送回后台。"""
    box = _dialog(at)
    assert box is not None and box.proto.dialog.id, "确认框没开，或者关掉它不会通知后台"
    states = at._tree.get_widget_states()
    closed: WidgetState = states.widgets.add()
    closed.id = box.proto.dialog.id
    closed.trigger_value = True
    return at._run(widget_state=states)


def _dialog(at: AppTest):
    # 弹框不在 at.main 里，streamlit 把它挂在另一棵树上
    found = [n for n in _walk(at._tree) if getattr(n, "type", "") == "dialog"]
    assert len(found) <= 1, f"同时开着 {len(found)} 个确认框"
    return found[0] if found else None


def _dialog_text(at: AppTest) -> str:
    box = _dialog(at)
    assert box is not None, "确认框没开"
    parts = []
    for e in _walk(box):
        parts.append(getattr(getattr(e, "proto", None), "body", "") or "")
        if getattr(e, "type", "") in ("markdown", "caption"):
            parts.append(str(e.value))
    return "\n".join(parts).replace(NBSP, " ")


def test_deleting_a_row_asks_first_and_removes_it_on_confirm(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _page(root)

    at = _click_delete(at, 1)
    assert not at.exception, at.exception
    assert _dialog(at) is not None, "点了删除按钮，确认框没出来"
    assert path.read_bytes() == before, "还没确认，文件一个字节都不许动"

    at = _delete(at, 1)
    assert not at.exception, at.exception
    saved = store.load_trades(path)
    assert list(saved["trade_id"]) == ["T1"], saved
    assert _dialog(at) is None, "删完了确认框还开着"
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])][0]
    assert list(shown["trade_id"]) == ["T1"], "表里还摆着删掉的那一条"


def test_cancelling_the_confirmation_changes_nothing(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _delete(_page(root), 1, confirm=False)

    assert not at.exception, at.exception
    assert path.read_bytes() == before
    assert not store.backup_path(path).exists(), "没删成，却写了一份备份"
    assert _dialog(at) is None, "取消之后确认框还开着"


def test_saving_an_edit_that_breaks_a_row_is_refused(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _page(root)
    at = edit_table(at, {0: {"shares": None}}, dataframe=_log_table_index(at),
                    click=jui.SAVE_KEY)

    assert not at.exception, at.exception
    assert path.read_bytes() == before, "坏行竟然落盘了"
    assert "".join(str(e.value) for e in at.error), "拒写了却没说为什么"


def test_the_editor_keeps_the_trade_id_visible_but_not_editable(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root)
    editor = at.get("dataframe")[_log_table_index(at)]
    assert "trade_id" in list(editor.value.columns)
    assert json.loads(editor.proto.columns)["trade_id"]["disabled"] is True, \
        editor.proto.columns


def _signals(root: Path, rows: str) -> None:
    out = root / "output" / "signals"
    out.mkdir(parents=True, exist_ok=True)
    (out / "2026-08-24.csv").write_text(SIGNAL_HEADER + rows, encoding="utf-8")


def _scan(root: Path, rows: str) -> None:
    out = root / "output" / "scan"
    out.mkdir(parents=True, exist_ok=True)
    (out / "2026-08-24.csv").write_text(SCAN_HEADER + rows, encoding="utf-8")


def test_the_signal_table_offers_a_record_button(tmp_path):
    root = _root(tmp_path)
    _signals(root, "2026-08-24,000333,ma_cross,buy,71.5\n")
    at = _page(root, SIGNALS_PAGE)

    assert not at.exception, at.exception
    proto = at.get("dataframe")[0].proto
    assert jui.RECORD_COLUMN in dict(proto.button_click_widgets), \
        dict(proto.button_click_widgets)


def test_the_scan_table_keeps_the_pool_button_and_gains_the_record_one(tmp_path):
    root = _root(tmp_path)
    _scan(root, "2026-08-24,000333,美的集团,ma_cross,71.5,1.2,3e8,1.8\n")
    at = _page(root, SIGNALS_PAGE)

    assert not at.exception, at.exception
    columns = dict(at.get("dataframe")[0].proto.button_click_widgets)
    assert jui.RECORD_COLUMN in columns and "信号池" in columns, columns


def test_recording_from_a_signal_jumps_to_the_journal_with_the_form_prefilled(tmp_path):
    root = _root(tmp_path)
    _signals(root, "2026-08-24,000333,ma_cross,buy,71.5\n")
    (root / "output" / "scan").mkdir(parents=True, exist_ok=True)
    (root / "output" / "scan" / "2026-08-24.csv").write_text(
        SCAN_HEADER + "2026-08-24,000333,美的集团,ma_cross,71.5,1.2,3e8,1.8\n",
        encoding="utf-8")
    market_store.MarketStore(root / "data" / "market").save_calendar(
        [date(2026, 8, 24), date(2026, 8, 25)], [date(2026, 8, 24), date(2026, 8, 25)])
    at = _page(root, SIGNALS_PAGE)
    at = click_row_button(at, jui.RECORD_COLUMN, 0, jui.RECORD_LABEL)

    assert not at.exception, at.exception
    heads = [e.proto.body for e in at.get("html") if 'class="qd-head"' in e.proto.body]
    assert any(f'class="qd-title">{PAGE}<' in h for h in heads), \
        f"点了「记一笔」没跳到日志页：{heads}"
    assert at.text_input(key=jui.SYMBOL_KEY).value == "000333"
    assert at.date_input(key=jui.DATE_KEY).value == date(2026, 8, 25), "收盘后才出信号，最早下一个交易日成交"
    assert at.button_group(key=jui.KIND_KEY).value == "buy"
    assert at.selectbox(key=jui.SOURCE_KEY).value == "ma_cross"
    assert "美的集团" in _texts(at)
    assert at.number_input(key=jui.PRICE_KEY).value is None, "价格不该被预填"


def test_recording_a_sell_signal_prefills_the_sell_direction(tmp_path):
    root = _root(tmp_path)
    _signals(root, "2026-08-24,000333,donchian,sell,71.5\n")
    at = _page(root, SIGNALS_PAGE)
    at = click_row_button(at, jui.RECORD_COLUMN, 0, jui.RECORD_LABEL)

    assert not at.exception, at.exception
    assert at.button_group(key=jui.KIND_KEY).value == "sell"
    assert at.selectbox(key=jui.SOURCE_KEY).value == "donchian"


def test_recording_from_the_scan_table_prefills_the_key_not_the_display_name(tmp_path):
    root = _root(tmp_path)
    _scan(root, "2026-08-24,000333,美的集团,ma_cross,71.5,1.2,3e8,1.8\n")
    at = _page(root, SIGNALS_PAGE)
    assert not at.exception, at.exception
    shown = _frames(at)[0]["strategy"].tolist()
    at = click_row_button(at, jui.RECORD_COLUMN, 0, jui.RECORD_LABEL, dataframe=0)

    assert not at.exception, at.exception
    assert shown == ["双均线交叉"], f"扫描表的策略列该显示中文名：{shown}"
    assert at.selectbox(key=jui.SOURCE_KEY).value == "ma_cross", \
        "预填的 source 必须是内部键：显示名不在 schema.SOURCES 里，会被兜底成 other"
    assert at.text_input(key=jui.SYMBOL_KEY).value == "000333"


def test_the_scan_table_still_prefills_the_key_when_the_pool_config_is_broken(tmp_path):
    root = _root(tmp_path)
    (root / "config" / "universe.local.yaml").write_text(
        "universe: 这不是列表\n", encoding="utf-8")
    _scan(root, "2026-08-24,000333,美的集团,ma_cross,71.5,1.2,3e8,1.8\n")
    at = _page(root, SIGNALS_PAGE)

    assert not at.exception, at.exception
    assert "读不到信号池配置" in _texts(at), "这条测的是降级分支，得先确认真走了那一路"
    columns = dict(at.get("dataframe")[0].proto.button_click_widgets)
    assert jui.RECORD_COLUMN in columns and "信号池" not in columns, columns
    assert _frames(at)[0]["strategy"].tolist() == ["双均线交叉"]

    at = click_row_button(at, jui.RECORD_COLUMN, 0, jui.RECORD_LABEL, dataframe=0)
    assert not at.exception, at.exception
    assert at.session_state[jui.SOURCE_KEY] == "ma_cross", \
        (f"预填的 source 必须是内部键，实际 {at.session_state.get(jui.SOURCE_KEY)!r}："
         f"显示名不在 schema.SOURCES 里，会被兜底成 other")
    assert "已按「双均线交叉信号" in _texts(at), _texts(at)[:200]


def test_prefills_map_action_and_strategy_onto_the_journal_fields():
    df = pd.DataFrame({"date": ["2026-08-24", "2026-08-24"],
                       "symbol": ["000333", "600519"],
                       "strategy": ["ma_cross", "donchian"],
                       "action": ["buy", "sell"]})
    got = jui.prefills(df, {"000333": "美的集团"})

    assert got[0] == {"symbol": "000333", "name": "美的集团",
                      "date": date(2026, 8, 24), "kind": "buy", "source": "ma_cross"}
    assert got[1]["kind"] == "sell" and got[1]["source"] == "donchian"
    assert got[1]["name"] == "", "查不到名称就留空，不许编一个"


def test_prefills_do_not_take_an_empty_name_cell_for_a_name():
    df = pd.DataFrame({"date": ["2026-08-24"] * 2, "symbol": ["000333", "600519"],
                       "name": [float("nan"), None], "strategy": ["ma_cross"] * 2})
    assert [p["name"] for p in jui.prefills(df)] == ["", ""]
    assert jui.prefills(df, {"000333": "美的集团"})[0]["name"] == "美的集团"
    assert jui.prefills(df, {"000333": float("nan")})[0]["name"] == ""


def test_prefills_of_an_unknown_strategy_fall_back_to_other():
    df = pd.DataFrame({"date": ["2026-08-24"], "symbol": ["000333"],
                       "strategy": ["turtle"], "action": ["buy"]})
    assert jui.prefills(df)[0]["source"] == "other"


def test_prefills_default_to_buy_when_there_is_no_action_column():
    df = pd.DataFrame({"date": ["2026-08-24"], "symbol": ["000333"],
                       "name": ["美的集团"], "strategy": ["ma_cross"]})
    got = jui.prefills(df)[0]
    assert got["kind"] == "buy" and got["name"] == "美的集团"


NBSP = "\u00a0"


def _record(**over) -> dict:
    return schema.apply_defaults(_buy(**over), costs=COSTS)


def _said(row: dict) -> str:
    return jui.describe_trade(row).replace(NBSP, " ")


def test_a_trade_is_described_in_one_line_a_person_can_check():
    said = _said(_record())
    for part in ("2026-08-03", "买入", "美的集团（000333）", "1,000 股 × 71.50"):
        assert part in said, said
    sold = _said(schema.apply_defaults(_sell(name="美的集团"), costs=COSTS))
    assert "卖出" in sold and "75.00" in sold, sold
    for key in ("buy", "sell", "ma_cross"):
        assert key not in said + sold, f"确认框里冒出了内部键 {key!r}"


def test_a_described_trade_never_breaks_inside_a_number():
    said = jui.describe_trade(_record())
    assert f"1,000{NBSP}股{NBSP}×{NBSP}71.50" in said, repr(said)
    assert " " in said, "段与段之间得留着能折行的普通空格"


def test_adjustments_and_dividends_are_described_by_what_they_carry():
    def said(**row) -> str:
        return _said(schema.apply_defaults(dict(date=D_BUY, symbol="000333", **row), costs=COSTS))

    adjust = said(name="美的集团", kind="adjust", shares=100.0)
    assert "股数调整" in adjust and "+100 股" in adjust and "×" not in adjust, adjust
    assert "-50 股" in said(kind="adjust", shares=-50.0)
    dividend = said(name="美的集团", kind="dividend", amount=320.0)
    assert "现金分红" in dividend and "到账 320.00 元" in dividend and "股" not in dividend, dividend


def test_a_trade_without_a_name_is_described_by_its_code_alone():
    said = _said(_record(name=""))
    assert "000333" in said and "（" not in said, said


def test_the_delete_column_is_a_button_on_every_row():
    shown = _shown(_buy(), _sell())
    assert jui.DELETE_LABEL == ":material/delete:"
    assert list(shown[jui.DELETE_COLUMN]) == [jui.DELETE_LABEL] * 2
    assert set(shown.columns) == {*schema.COLUMNS, jui.DELETE_COLUMN}


def test_a_click_is_turned_into_the_record_id_of_that_row():
    ids = ("T1", "T3", "T4")
    assert jui.clicked_id(ids, {"row": 1, "label": jui.DELETE_LABEL}) == "T3"
    assert jui.clicked_id(ids, {"row": 0}) == "T1" and jui.clicked_id(ids, {"row": 2}) == "T4"
    for click in (None, {}, {"row": 3}, {"row": 7}, {"row": -1}, {"row": None}, {"row": "1"},
                  {"row": True}):
        assert jui.clicked_id(ids, click) is None, f"{click!r} 被认成了某一行"
    assert jui.clicked_id((), {"row": 0}) is None


def test_the_delete_buttons_are_wired_to_the_record_ids_on_screen():
    column = jui.editor_columns(("T1", "T3"))[jui.DELETE_COLUMN]
    assert column.on_click is jui.on_delete_click and column.args == (("T1", "T3"), column.key)
    assert column.key.startswith(jui.DELETE_CLICK_KEY), column.key
    assert column.key == jui.editor_columns(["T1", "T3"])[jui.DELETE_COLUMN].key
    others = [("T1", "T2"), ("T3", "T1"), ("T1",), ("T1", "T3", "T4"), ()]
    assert column.key not in {jui.editor_columns(ids)[jui.DELETE_COLUMN].key for ids in others}
    config = column.config
    assert config["type_config"]["type"] == "button"
    assert config["type_config"]["button_type"] == "tertiary", "一列描了边的按钮太吵"
    assert config["pinned"] is True, "表横着拖去看备注时，删除按钮得跟着留在左边"
    assert config["label"] == "", "表头不写字：垃圾桶自己就说清了"


def test_price_range_comes_from_the_local_cache(tmp_path):
    _cache(tmp_path, low=70.0, high=73.0)
    cache = tmp_path / "data" / "cache"
    assert jui.price_range("000333", D_BUY, cache) == (70.0, 73.0)


def test_price_range_is_none_when_that_day_is_not_cached(tmp_path):
    _cache(tmp_path, day=D_BUY)
    cache = tmp_path / "data" / "cache"
    assert jui.price_range("000333", D_SELL, cache) is None
    assert jui.price_range("600519", D_BUY, cache) is None


def test_price_range_survives_a_corrupt_cache_file(tmp_path):
    cache = tmp_path / "data" / "cache"
    cache.mkdir(parents=True)
    (cache / "000333.parquet").write_bytes(b"not a parquet")
    assert jui.price_range("000333", D_BUY, cache) is None


def test_positions_table_shows_a_dash_instead_of_a_fake_zero_price(tmp_path):
    from quant.journal.pnl import Position

    rows = jui.positions_table(
        (Position(symbol="000333", name="美的集团", shares=1000.0,
                  cost=71517.88, unit_cost=71.5179),), tmp_path / "nowhere")
    assert rows.loc[0, jui.PRICE_COLUMN] == "—"
    assert rows.loc[0, jui.FLOAT_PNL_COLUMN] == "—"


def test_positions_table_computes_the_floating_pnl_from_the_cached_close(tmp_path):
    from quant.journal.pnl import Position

    _cache(tmp_path, close=76.0)
    rows = jui.positions_table(
        (Position(symbol="000333", name="美的集团", shares=1000.0,
                  cost=71517.88, unit_cost=71.5179),), tmp_path / "data" / "cache")
    assert rows.loc[0, jui.PRICE_COLUMN] == "76.00"
    # 1000 × 76.00 − 71,517.88 = 4,482.12
    assert rows.loc[0, jui.FLOAT_PNL_COLUMN] == "4,482.12"


def test_summary_metrics_never_render_none_or_nan():
    from quant.journal.pnl import compute_pnl

    report = compute_pnl(store.empty_trades())
    texts = [text for _label, text, _color in jui.summary_metrics(report.summary)]
    assert all(t and "nan" not in t.lower() and "None" not in t for t in texts), texts
    assert texts.count("—") >= 3, texts


def test_kind_labels_cover_every_record_type():
    assert set(jui.KIND_LABELS) == set(schema.KINDS)
    assert set(jui.SOURCE_LABELS) == set(schema.SOURCES)


def test_source_labels_are_derived_from_the_strategy_labels():
    from quant.strategy import REGISTRY, strategy_label

    for key in REGISTRY:
        assert jui.SOURCE_LABELS[key] == f"{strategy_label(key)}信号", \
            f"{key} 的来源标签没跟上策略显示名"
    assert jui.SOURCE_LABELS["ma_cross"] == "双均线交叉信号"
    assert jui.SOURCE_LABELS["donchian"] == "唐奇安通道突破信号"
    assert jui.SOURCE_LABELS["discretionary"] == "自主决策"
    assert jui.SOURCE_LABELS["other"] == "其他"


def test_source_labels_follow_a_new_strategy_registration():
    from quant.strategy import REGISTRY
    from quant.strategy.base import Strategy

    class Fake(Strategy):
        name = "fake_v99"
        label = "假策略"

        def generate_positions(self, df):
            raise NotImplementedError

    REGISTRY["fake_v99"] = Fake
    try:
        importlib.reload(importlib.import_module("quant.journal.schema"))
        fresh = _load_journal_ui()
        assert fresh.SOURCE_LABELS["fake_v99"] == "假策略信号"
        assert set(fresh.SOURCE_LABELS) == set(fresh.schema.SOURCES), \
            "派生之后两边必须继续同步（选择框只认 SOURCES 里的值）"
    finally:
        del REGISTRY["fake_v99"]
        importlib.reload(importlib.import_module("quant.journal.schema"))
        sys.modules["qd_journal_ui_probe"] = jui


REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")


def test_the_reference_has_a_journal_section():
    assert "交易日志" in REFERENCE


@pytest.mark.parametrize("kind", schema.KINDS)
def test_the_reference_explains_every_record_type(kind):
    assert kind in REFERENCE, f"参考手册没提到记录类型 {kind}"
    assert jui.KIND_LABELS[kind] in REFERENCE, f"参考手册没解释 {kind} 是什么"


@pytest.mark.parametrize("fragment", ["浮动盈亏", "配股", "税务"])
def test_the_reference_states_the_known_limits(fragment):
    section = REFERENCE.split("交易日志", 1)[1]
    assert fragment in section, f"参考手册的交易日志一节没写到局限：{fragment}"


def test_the_page_shows_the_known_limits_too(tmp_path):
    at = _page(_root(tmp_path), REPORT_PAGE)
    text = _texts(at)
    assert "浮动盈亏" in text and "行情" in text, text


def test_the_entry_page_explains_the_record_types_behind_the_question_mark(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    head = next(b for b in _texts(at).splitlines() if 'class="qd-head"' in b)
    tip = head.split('class="qd-help-tip"', 1)[1]
    assert "四种记录" in tip and "不会报错" in tip and "其他记录" in tip, tip
    for name in jui.KIND_LABELS.values():
        assert name in tip, f"页名旁的说明里没提「{name}」: {tip}"
    assert not at.main.markdown, f"页面上又有常驻的解释了: {[m.value for m in at.main.markdown]}"


def _set_pool(tmp_path: Path, symbols: tuple[str, ...]) -> None:
    from quant.config_edit import write_local_universe
    write_local_universe(tmp_path / "config" / "settings.yaml", symbols)


def _section_element(at: AppTest, title: str):
    return next(e for e in at.get("html") if f'class="qd-section">{title}' in e.proto.body)


def test_positions_page_warns_about_holdings_outside_the_pool(tmp_path):
    _root(tmp_path)
    _journal(tmp_path, _buy(symbol="000333"), _buy(symbol="600519", name="贵州茅台"))
    _set_pool(tmp_path, ("600519",))

    at = _page(tmp_path, REPORT_PAGE)

    assert not at.exception, at.exception
    text = _notice_texts(at)
    assert "美的集团（000333）不在信号池里" in text, text
    assert "600519" not in text and "贵州茅台" not in text, "池子里的那只被误报了"


def test_positions_page_stays_quiet_when_everything_is_tracked(tmp_path):
    _root(tmp_path)
    _journal(tmp_path, _buy(symbol="600519", name="贵州茅台"))
    _set_pool(tmp_path, ("600519",))

    at = _page(tmp_path, REPORT_PAGE)

    assert not at.exception, at.exception
    assert not _notices(at), _notice_texts(at)
    assert not _links(at), _links(at)


def test_the_pool_reminder_sits_above_the_positions_table_not_at_the_top(tmp_path):
    _root(tmp_path)
    _journal(tmp_path, _buy(symbol="000333"))
    _set_pool(tmp_path, ("600519",))
    at = _page(tmp_path, REPORT_PAGE)
    assert not at.exception, at.exception
    guide, theme = _guide(), app_module("theme")

    (notice,) = _notices(at)
    assert notice.proto.body == theme.notice(
        guide.JOURNAL_OUTSIDE_POOL.format(names="美的集团（000333）"),
        help=guide.JOURNAL_OUTSIDE_POOL_HELP)
    head = _section_element(at, "当前持仓")
    table = at.get("dataframe")[0]
    order = [e for e in _walk(at.main) if any(e is x for x in (head, notice, table))]
    assert [order.index(x) for x in (head, notice, table)] == [0, 1, 2], "次序该是小标题、提醒、持仓表"
    assert not at.main.warning, [w.value for w in at.main.warning]
    assert _links(at) == {guide.JOURNAL_OUTSIDE_POOL_LINK: "universe"}, _links(at)
    tip = notice.proto.body.split('class="qd-help-tip">', 1)[1]
    assert "只给" in tip and "可以不管" in tip, tip
    shown = notice.proto.body.split('<span class="qd-help-dot', 1)[0]
    assert "可以不管" not in shown and len(shown) < 90, shown


def test_the_pool_reminder_link_is_kept_out_from_under_the_table_toolbar(tmp_path):
    _root(tmp_path)
    _journal(tmp_path, _buy(symbol="000333"))
    _set_pool(tmp_path, ("600519",))
    at = _page(tmp_path, REPORT_PAGE)
    assert not at.exception, at.exception

    table = at.get("dataframe")[0]
    room = _just_above(at, table)
    assert _is_room(room), f"表格正上方应该是一条空当，实际是 {getattr(room, 'type', room)}"
    row = list(_walk(_just_above(at, room)))
    (notice,) = _notices(at)
    assert any(e is notice for e in row), "空当上面紧挨着的应该是那条提醒"
    links = [e.proto.label for e in row if getattr(e, "type", "") == "page_link"]
    assert links == [_guide().JOURNAL_OUTSIDE_POOL_LINK], f"「去信号池」应该还在那一行里: {links}"
    assert [e for e in _walk(at.main) if _is_room(e)] == [room], "整页只垫这一处"


def test_the_positions_table_gets_no_gap_when_there_is_no_reminder(tmp_path):
    _root(tmp_path)
    _journal(tmp_path, _buy(symbol="600519", name="贵州茅台"),
             _sell(symbol="600519", shares=500.0))
    _set_pool(tmp_path, ("600519",))
    at = _page(tmp_path, REPORT_PAGE)
    assert not at.exception, at.exception
    assert not _notices(at), "前提：这一页没有任何提醒"
    tables = list(at.get("dataframe"))
    assert len(tables) == 3, "前提：三张表都画出来了"
    assert [e for e in _walk(at.main) if _is_room(e)] == [], "没有提醒，却垫了空当"
    assert _just_above(at, tables[0]) is _section_element(at, "当前持仓"), "小标题下面紧跟着就该是持仓表"


def test_the_pool_reminder_names_every_stray_holding_once(tmp_path):
    _root(tmp_path)
    _journal(tmp_path, _buy(symbol="000333"), _buy(symbol="600519", name="贵州茅台"),
             _buy(symbol="601318", name=""))
    _set_pool(tmp_path, ("000001",))
    at = _page(tmp_path, REPORT_PAGE)
    assert not at.exception, at.exception
    (notice,) = _notices(at)
    assert "美的集团（000333）、贵州茅台（600519）、601318 不在信号池里" in notice.proto.body, \
        notice.proto.body


def test_a_sold_out_stock_is_not_reported_as_a_stray_holding(tmp_path):
    _root(tmp_path)
    _journal(tmp_path, _buy(symbol="600519", name="贵州茅台"),
             _sell(symbol="600036", name="招商银行"))
    _set_pool(tmp_path, ("600519",))
    at = _page(tmp_path, REPORT_PAGE)
    assert not at.exception, at.exception
    assert "不在信号池" not in _notice_texts(at), _notice_texts(at)
    assert "universe" not in _links(at).values(), _links(at)
    assert "招商银行（600036）" in _notice_texts(at), "前提：那行空壳确实在（页顶说了它的卖出对不上）"


def test_the_pool_reminder_is_skipped_when_the_pool_cannot_be_read(tmp_path):
    _root(tmp_path)
    _journal(tmp_path, _buy(symbol="000333"))
    (tmp_path / "config" / "settings.yaml").write_text("universe: [\n", encoding="utf-8")
    at = _page(tmp_path, REPORT_PAGE)
    assert not at.exception, at.exception
    assert not _notices(at), _notice_texts(at)
    assert not [e for e in _walk(at.main) if _is_room(e)], "没有提醒，却垫了空当"


def _cards(at: AppTest) -> list:
    return [n for n in _walk(at._tree) if getattr(n, "type", "") == "flex_container"
            and n.proto.flex_container.border]


def test_ledger_problems_are_listed_before_every_number(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell(symbol="600036", name="招商银行"))
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception

    order = _page_order(at)
    notice = next(i for i, b in enumerate(order) if 'class="qd-notice"' in b)
    dashboard = next(i for i, b in enumerate(order) if 'class="qd-section">仪表盘' in b)
    first_metric = next(i for i, b in enumerate(order) if 'class="qd-metric"' in b)
    assert notice < dashboard < first_metric, "账上对不上的地方要排在所有数字之前"
    tabs = [e for t in at.get("tab") for e in _walk(t)]
    assert not any(e is n for n in _notices(at) for e in tabs), "不许收进某个标签页里"


def test_ledger_problems_are_a_quiet_card_with_one_link_per_stock(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(shares=100.0), _sell(shares=500.0),
             _sell(symbol="600036", name="招商银行"),
             _buy(symbol="600519", name="贵州茅台", kind="adjust", shares=50.0, price=None))
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    guide = _guide()

    assert not at.main.warning, [w.value for w in at.main.warning]
    (card,) = _cards(at)
    blocks = [b for b in _notices(at) if any(e is b for e in _walk(card))]
    links = [el for el in _walk(card) if getattr(el, "type", "") == "page_link"]
    assert len(blocks) == len(_notices(at)) == len(links) == 3, "那几句话不在带边框的那一块里，或者没有各占一行"
    for block, link, name, symbol in zip(blocks, links, ("美的集团", "招商银行", "贵州茅台"),
                                         ("000333", "600036", "600519")):
        assert block.proto.body.count('class="qd-notice"') == 1 and f"{name}（{symbol}）" in block.proto.body
        assert (link.proto.label, link.proto.page) == (guide.JOURNAL_MISSED_LINK, "journal")
        assert dict(parse_qsl(link.proto.query_string)) == {"why": "missed", "symbol": symbol}
        row = path_to_element(at, link)
        column = next(n for n in reversed(row) if getattr(n, "type", "") == "column")
        columns = list(row[row.index(column) - 1].children.values())
        assert columns[-1] is column and column.weight <= 0.25, [c.weight for c in columns]
        assert any(e is block for e in _walk(columns[0])), "链接和它说的那句话不在同一行"
        assert row[-1].proto.flex_container.justify == row[-1].proto.flex_container.JUSTIFY_END
        assert all("vertical_alignment: CENTER" in str(c.proto) for c in columns), [str(c.proto) for c in columns]
    # 1024 宽时这一栏只有一百来像素，字多了放不下
    for label in (guide.JOURNAL_FIX_LINK, guide.JOURNAL_MISSED_LINK, guide.JOURNAL_LOOK_UP_LINK,
                  guide.JOURNAL_OUTSIDE_POOL_LINK):
        assert len(label) <= 4, label


def test_identical_sentences_are_written_once_with_a_count(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _buy(), _sell())
    text = path.read_text(encoding="utf-8-sig").replace(",1000.0,71.5,", ",,,", 2)
    path.write_text("\ufeff" + text, encoding="utf-8")
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    bad, missed = sorted((n.proto.body for n in _notices(at)), key=lambda b: "没有它的买入" in b)
    assert bad.count('class="qd-notice"') == missed.count('class="qd-notice"') == 1, (bad, missed)
    assert "股数或成交价是空的或者不是正数" in bad and "（这样的记录有 2 笔）" in bad, bad
    assert "没有它的买入" in missed and "这样的记录有" not in missed, "只有一笔的那句后面不许带这半句"
    # 同一只票两种问题各有去处：读不出来的去看那几行，对不上的去补记
    assert {el.proto.label: dict(parse_qsl(el.proto.query_string))["why"]
            for el in at.main.get("page_link") if el.proto.query_string} == {"看记录": "records", "去补记": "missed"}


def test_two_look_alike_sells_do_not_hide_behind_one_line(tmp_path):
    root = _root(tmp_path)
    stray = dict(symbol="600036", name="招商银行", shares=1000.0, price=50.0)
    _journal(root, _sell(**stray), _sell(**stray))
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    (block,) = _notices(at)
    assert block.proto.body.count('class="qd-notice"') == 1
    assert "在这之前没有它的买入记录" in block.proto.body and "（这样的记录有 2 笔）" in block.proto.body

    _journal(root, _buy(date=D_BUY, **stray), _sell(**stray), _sell(**stray))
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    (block,) = _notices(at)
    assert block.proto.body.count('class="qd-notice"') == 1
    assert "已经卖完了" in block.proto.body, block.proto.body
    assert "没有它的买入记录" not in block.proto.body and "这样的记录有" not in block.proto.body


def test_a_clean_ledger_shows_no_card_at_all(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    assert not _cards(at) and not _notices(at) and not _links(at)
    assert not at.main.warning


def test_the_report_page_carries_no_standing_explanation(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    assert not list(at.expander), [e.label for e in at.expander]
    plain = "\n".join([m.value for m in at.main.markdown] + [c.value for c in at.main.caption])
    for gone in ("已知局限", "配股", "税务", "券商数据"):
        assert gone not in plain, f"页面上又常驻着一段说明：{gone}"
    head = next(b for e in at.get("html") if 'class="qd-head"' in (b := e.proto.body))
    tip = head.split('class="qd-help-tip">', 1)[1].split("</span></span>", 1)[0]
    for fragment in ("按你记的账", "不是券商数据", "配股", "税务"):
        assert fragment in tip, f"页名后面的圆点里缺「{fragment}」：{tip}"
    assert "qd-help-wide" in head, "两段话加两条，要用宽档的提示框"


REPORT_JARGON = ("批次", "配对", "配得上", "成本未知", "告警", "卖超")


@pytest.mark.parametrize("state", ["有持仓", "有平仓", "账上对不上"])
def test_nothing_on_the_report_page_speaks_in_the_engines_words(tmp_path, state):
    root = _root(tmp_path)
    rows = {"有持仓": [_buy()], "有平仓": [_buy(), _sell(shares=500.0)],
            "账上对不上": [_buy(shares=100.0), _sell(shares=500.0),
                       _sell(symbol="600036", name="招商银行")]}[state]
    _journal(root, *rows)
    _cache(root)
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    text = "\n".join(e.proto.body for e in at.get("html")
                     if not e.proto.body.lstrip().startswith("<style>"))
    text += "\n".join(c.value for c in at.main.caption) + "\n".join(m.value for m in at.main.markdown)
    for word in REPORT_JARGON:
        assert word not in text, f"页面上还有「{word}」：…{text[max(0, text.index(word) - 40):text.index(word) + 40]}…"
    columns = jui.positions_columns() | jui.matches_columns() | jui.by_source_columns()
    helps = "".join(str(c.get("help") or "") for c in columns.values())
    for word in REPORT_JARGON:
        assert word not in helps, f"列头说明里还有「{word}」"


def _in_a_column(at: AppTest, element) -> bool:
    return any(getattr(n, "type", "") == "column" for n in path_to_element(at, element))


def _dashboard_charts(at: AppTest) -> list:
    tabbed = [e for t in at.get("tab") for e in _walk(t)]
    return [c for c in at.get("plotly_chart") if not any(c is e for e in tabbed)]


def _weights_html(at: AppTest) -> list:
    return [e for e in at.get("html") if not e.proto.body.lstrip().startswith("<style>")
            and ('class="qd-weights"' in e.proto.body or 'class="qd-donut"' in e.proto.body)]


def test_the_weights_take_the_whole_row_until_there_is_a_curve(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    _cache(root)
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    assert not _dashboard_charts(at), "还没有已平仓的交易，不该有曲线"
    (weights,) = _weights_html(at)
    assert not _in_a_column(at, weights), "持仓占比还待在半幅宽的那一栏里，另一半是空的"
    captions = [c.value for c in at.main.caption]
    assert captions == [_guide().JOURNAL_NO_CURVE], captions
    assert not any(_in_a_column(at, c) for c in at.main.caption), "那句话也不许单独占着半栏"
    order = [e for e in _walk(at.main) if e is weights or e is at.main.caption[0]]
    assert order[0] is weights, "那句话在持仓占比的下面"


@pytest.mark.parametrize("name", ["卖出日", "买入日"])
def test_the_dates_in_the_closed_trades_table_are_not_cut_off(name):
    assert jui.matches_columns()[name]["width"] >= 95, "再窄一点，年月日就只剩前半截"


def test_an_unmatched_sell_does_not_count_as_a_closed_trade(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell(symbol="600036", name="招商银行"))
    _cache(root)
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    assert not _dashboard_charts(at)
    note = _guide().JOURNAL_NO_CURVE
    assert note in [c.value for c in at.main.caption]
    assert "已平仓" in note and "卖出" not in note, note


def test_curve_and_weights_each_take_a_whole_row_once_both_exist(tmp_path):
    root = _root(tmp_path)
    _half_closed(root)
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    (curve,) = _dashboard_charts(at)
    (weights,) = _weights_html(at)
    assert not _in_a_column(at, curve) and not _in_a_column(at, weights), "又并排了：1024 宽下条会被挤没"
    assert "累计已实现盈亏" in json.loads(curve.proto.spec)["layout"]["title"]["text"]
    order = [e for e in _walk(at.main) if e is curve or e is weights]
    assert order == [curve, weights], "曲线在上、持仓占比在下"
    assert _guide().JOURNAL_NO_CURVE not in [c.value for c in at.main.caption]


def test_the_curve_takes_the_whole_row_when_everything_is_sold(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    (chart,) = _dashboard_charts(at)
    assert not _in_a_column(at, chart)
    assert "累计已实现盈亏" in json.loads(chart.proto.spec)["layout"]["title"]["text"]
    assert not list(at.main.caption), [c.value for c in at.main.caption]
    assert "当前没有持仓" in _texts(at), "「当前持仓」下面那句还在"
    assert _texts(at).count("没有持仓") == 1, "没有持仓这件事同一屏说了两遍"
    assert not _weights_html(at) and not list(at.radio), "没有持仓：不出一个空的持仓占比"
    assert _guide().JOURNAL_WEIGHTS_TITLE not in _texts(at)


def _holdings(root: Path, *shares: float) -> None:
    names = ["美的集团", "贵州茅台", "招商银行", "平安银行", "万科A", "格力电器", "中国平安", "五粮液", "海康威视"]
    codes = ["000333", "600519", "600036", "000001", "000002", "000651", "601318", "000858", "002415"]
    _journal(root, *[_buy(symbol=c, name=n, shares=float(s), price=10.0)
                     for c, n, s in zip(codes, names, shares)])
    for code in codes[:len(shares)]:
        _cache(root, code, low=9.5, high=10.5, close=10.0)


def _form_radio(at: AppTest):
    return at.radio(key=jui.WEIGHTS_FORM_KEY)


def test_weights_default_to_bars_with_a_toggle_on_the_right_of_the_title(tmp_path):
    root = _root(tmp_path)
    _holdings(root, 600, 300, 100)
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    guide, theme = _guide(), app_module("theme")

    radio = _form_radio(at)
    assert list(radio.options) == ["占比条", "环形图"], "选项显示中文名，第一个是默认"
    assert radio.value == "bars"
    assert radio.label == guide.JOURNAL_WEIGHTS_FORM_LABEL and radio.proto.label_visibility.value != 0, \
        "切换的名字不显示在页面上（读屏软件照样念得到）"
    assert radio.horizontal

    title = next(e for e in at.get("html") if 'class="qd-minihead"' in e.proto.body
                 and not e.proto.body.lstrip().startswith("<style>"))
    assert title.proto.body == theme.subhead(guide.JOURNAL_WEIGHTS_TITLE, help=guide.JOURNAL_WEIGHTS_HELP)
    row = path_to_element(at, title)[-1]
    assert element_path(at, jui.WEIGHTS_FORM_KEY)[-1] is row, "标题与切换要在同一行"
    flex = row.proto.flex_container
    assert flex.direction == flex.HORIZONTAL and flex.justify == flex.JUSTIFY_END, "横着排、靠右"
    order = [e for e in row.children.values()]
    assert order[0] is title and order[-1] is radio, "标题在左，切换在最右"

    (body,) = _weights_html(at)
    assert 'class="qd-weights"' in body.proto.body and 'class="qd-donut"' not in body.proto.body


def test_bars_are_one_row_per_holding_and_as_wide_as_the_share(tmp_path):
    root = _root(tmp_path)
    _holdings(root, 600, 300, 100)
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    body = _weights_html(at)[0].proto.body
    assert re.findall(r'class="qd-weights-name">([^<]*)<', body) == \
        ["000333 美的集团", "600519 贵州茅台", "600036 招商银行"]
    assert re.findall(r'style="width: ([\d.]+)%"', body) == ["60.0", "30.0", "10.0"]
    assert re.findall(r'class="qd-weights-pct">([^<]*)<', body) == ["60.0%", "30.0%", "10.0%"]
    assert re.findall(r'class="qd-weights-value">([^<]*)<', body) == ["6,000 元", "3,000 元", "1,000 元"]
    assert re.findall(r'class="qd-weights-flag">([^<]*)<', body) == ["", "", ""]


def test_switching_to_the_donut_replaces_the_bars(tmp_path):
    root = _root(tmp_path)
    _holdings(root, 600, 300, 100)
    at = _page(root, REPORT_PAGE)
    _form_radio(at).set_value("donut").run()
    assert not at.exception, at.exception
    assert _form_radio(at).value == "donut"
    (body,) = _weights_html(at)
    html = body.proto.body
    assert 'class="qd-donut"' in html and 'class="qd-weights"' not in html
    assert re.findall(r'class="qd-donut-name">([^<]*)<', html) == \
        ["000333 美的集团", "600519 贵州茅台", "600036 招商银行"]
    assert re.findall(r'class="qd-donut-pct">([^<]*)<', html) == ["60.0%", "30.0%", "10.0%"]
    assert re.findall(r'class="qd-donut-value">([^<]*)<', html) == ["6,000 元", "3,000 元", "1,000 元"]
    assert re.findall(r'<span class="(qd-donut-key[^"]*)"></span>', html) == \
        [f"qd-donut-key qd-donut-key-{i}" for i in range(3)], "颜色按大小排：最大的一块用最亮的一档"
    svg = base64.b64decode(re.search(r'src="data:image/svg\+xml;base64,([^"]+)"', html).group(1)).decode()
    ramp = app_module("theme").PRIMARY_RAMP
    assert re.findall(r'stroke="([^"]+)"', svg) == list(ramp[:3])
    _form_radio(at).set_value("bars").run()
    assert 'class="qd-weights"' in _weights_html(at)[0].proto.body


def test_the_donut_folds_everything_past_the_fifth_into_others(tmp_path):
    root = _root(tmp_path)
    _holdings(root, 2800, 1900, 1400, 1100, 900, 800, 600, 500)
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    bars = _weights_html(at)[0].proto.body
    assert len(re.findall(r'class="qd-weights-name">', bars)) == 8, "占比条要把八只都列出来"

    _form_radio(at).set_value("donut").run()
    assert not at.exception, at.exception
    html = _weights_html(at)[0].proto.body
    names = re.findall(r'class="qd-donut-name">([^<]*)<', html)
    assert len(names) == 6 and names[-1] == "其他 3 只", names
    # 后三只 800 + 600 + 500 = 1,900 股，占 10,000 股的 19%
    assert re.findall(r'class="qd-donut-pct">([^<]*)<', html)[-1] == "19.0%"
    assert re.findall(r'class="qd-donut-value">([^<]*)<', html)[-1] == "19,000 元"
    keys = re.findall(r'<span class="(qd-donut-key[^"]*)"></span>', html)
    assert keys[:5] == [f"qd-donut-key qd-donut-key-{i}" for i in range(5)] and keys[5] == "qd-donut-key"
    theme = app_module("theme")
    svg = base64.b64decode(re.search(r'src="data:image/svg\+xml;base64,([^"]+)"', html).group(1)).decode()
    assert re.findall(r'stroke="([^"]+)"', svg) == [*theme.PRIMARY_RAMP, theme.MUTED], "「其他」那一段弧是灰的"


def test_exactly_six_holdings_are_all_drawn_and_the_sixth_is_gray(tmp_path):
    root = _root(tmp_path)
    _holdings(root, 3000, 2000, 1500, 1300, 1200, 1000)
    at = _page(root, REPORT_PAGE)
    _form_radio(at).set_value("donut").run()
    assert not at.exception, at.exception
    html = _weights_html(at)[0].proto.body
    names = re.findall(r'class="qd-donut-name">([^<]*)<', html)
    assert len(names) == 6 and names[-1] == "000651 格力电器" and not any("其他" in n for n in names), names
    assert re.findall(r'<span class="(qd-donut-key[^"]*)"></span>', html)[-1] == "qd-donut-key"


@pytest.mark.parametrize("form", ["bars", "donut"])
def test_a_holding_without_a_price_is_flagged_in_both_forms(tmp_path, form):
    root = _root(tmp_path)
    _journal(root, _buy(symbol="000333", shares=600.0, price=10.0),
             _buy(symbol="600519", name="贵州茅台", shares=400.0, price=10.0))
    _cache(root, "000333", low=9.5, high=10.5, close=10.0)
    at = _page(root, REPORT_PAGE)
    if form == "donut":
        _form_radio(at).set_value("donut").run()
    assert not at.exception, at.exception
    html = _weights_html(at)[0].proto.body
    cls = "qd-weights" if form == "bars" else "qd-donut"
    # 没有行情的按成本：400 × 10 + 最低佣金 5 = 4,005
    assert re.findall(rf'class="{cls}-value">([^<]*)<', html) == ["6,000 元", "4,005 元"]
    assert re.findall(rf'class="{cls}-flag">([^<]*)<', html) == ["", _guide().JOURNAL_WEIGHTS_BY_COST]


def test_the_form_choice_is_kept_for_the_session_not_dropped_on_a_page_switch():
    import ast
    tree = ast.parse((ROOT / "app" / "pages_journal_report.py").read_text(encoding="utf-8"))
    radios = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "radio"]
    assert len(radios) == 1, "这一页只有持仓占比的画法切换这一个单选"
    kwargs = {k.arg: k.value for k in radios[0].keywords}
    assert ast.literal_eval(kwargs["persist_state"]) == "session"
    assert ast.unparse(kwargs["key"]) == "journal_ui.WEIGHTS_FORM_KEY"
    assert ast.literal_eval(kwargs["horizontal"]) is True


def test_color_steps_follow_the_rank_and_leave_two_kinds_of_block_gray():
    own = {"others": 0}
    assert jui.weight_steps([own, own, own], ramp=5) == [0, 1, 2]
    assert jui.weight_steps([own] * 6, ramp=5) == [0, 1, 2, 3, 4, None], "第六只落在色板之外"
    # 页面上「其他」总排在第六、本来就在色板之外，走不到这条判断，只有这里测得到
    assert jui.weight_steps([own, own, {"others": 4}], ramp=5) == [0, 1, None], "「其他」在色板够得着的位置上也是灰"
    assert jui.weight_steps([own] * 5 + [{"others": 3}], ramp=5) == [0, 1, 2, 3, 4, None]
    assert jui.weight_steps([], ramp=5) == []


def test_the_donut_keeps_as_many_holdings_as_the_ramp_has_steps():
    assert jui.WEIGHTS_DONUT_KEEP == len(app_module("theme").PRIMARY_RAMP) == 5


def _summary(**over) -> str:
    args = dict(kind="buy", day=D_BUY, shares=1000.0, price=71.5, fee=17.88, tax=0.0,
                costs=COSTS)
    args.update(over)
    return jui.entry_summary(**args)


def test_entry_summary_spells_out_what_a_buy_will_cost():
    text = _summary()
    assert "买入 1,000 股 × 71.50 = 71,500.00 元" in text, text
    assert "佣金 17.88" in text and "印花税 0.00" in text, text
    assert "共付出 71,517.88 元" in text, text


def test_entry_summary_of_a_sell_is_what_lands_in_the_account():
    text = _summary(kind="sell", day=D_SELL, price=75.0, fee=18.75, tax=37.5)
    assert "卖出 1,000 股 × 75.00 = 75,000.00 元" in text, text
    # 75,000 − 18.75 − 37.50 = 74,943.75
    assert "到手 74,943.75 元" in text and "共付出" not in text, text


def test_entry_summary_uses_the_fee_you_typed_not_the_model():
    text = _summary(fee=5.0)
    assert "佣金 5.00" in text and "共付出 71,505.00 元" in text, text


def test_entry_summary_falls_back_to_the_cost_model_when_the_fee_is_blank():
    text = _summary(fee=None, tax=None)
    assert f"佣金 {commission(71500.0, COSTS):.2f}" in text, text


@pytest.mark.parametrize("shares, price", [(None, 71.5), (1000.0, None), (0.0, 71.5),
                                           (1000.0, 0.0)])
def test_entry_summary_is_empty_until_shares_and_price_are_both_there(shares, price):
    assert _summary(shares=shares, price=price) == ""


def test_entry_summary_keeps_the_third_decimal_of_a_low_priced_share():
    assert "× 3.245 =" in _summary(shares=10000.0, price=3.245, fee=None)
    assert "× 71.50 =" in _summary()


def test_entry_summary_only_speaks_for_buys_and_sells():
    assert _summary(kind="dividend") == ""


def test_entry_summary_never_rounds_what_you_typed(tmp_path):
    odd = _summary(shares=150.5, price=10.0, fee=None)
    assert "买入 150.5 股 × 10.00 = 1,505.00 元" in odd, odd
    fine = _summary(shares=100.0, price=3.2456, fee=None)
    assert "× 3.2456 = 324.56 元" in fine, fine
    assert "买入 1,000 股 × 71.50 =" in _summary()


def test_entry_summary_shows_a_trade_whose_amount_rounds_to_nothing():
    text = _summary(shares=1.0, price=0.001, fee=None)
    assert "= 0.00 元" in text and f"佣金 {commission(0.0, COSTS):.2f}" in text, text


def test_filter_summary_is_empty_when_nothing_is_set():
    blank = {"start": None, "end": None, "symbols": (), "kinds": (), "sources": (),
             "reason": "  "}
    assert jui.filter_summary(blank) == ""
    assert jui.filter_summary({}) == ""


def test_filter_summary_names_every_condition_in_words():
    text = jui.filter_summary({
        "start": date(2026, 8, 1), "end": date(2026, 8, 31), "symbols": ["600519", "000333"],
        "kinds": ["sell"], "sources": ["discretionary", "ma_cross"], "reason": "跌破"})
    assert "2026-08-01 至 2026-08-31" in text, text
    assert "600519、000333" in text, text
    assert "卖出" in text and "sell" not in text, text
    assert "自主决策" in text and "discretionary" not in text and "ma_cross" not in text, text
    assert "「跌破」" in text, text


def test_filter_summary_reads_naturally_with_only_one_end_of_the_date_range():
    assert "2026-08-01 起" in jui.filter_summary({"start": date(2026, 8, 1)})
    assert "截至 2026-08-31" in jui.filter_summary({"end": date(2026, 8, 31)})


def _shown(*rows) -> pd.DataFrame:
    records = []
    for i, row in enumerate(rows, 1):
        record = schema.apply_defaults(row, costs=COSTS)
        record["trade_id"] = f"T{i}"
        records.append(record)
    # 拿空的改动表过一遍 apply_edits，只为把各列归一成日志里的类型
    base = store.apply_edits(pd.DataFrame(records, columns=list(schema.COLUMNS)),
                             pd.DataFrame(columns=["trade_id"]))
    return jui.editor_frame(base)


def test_pending_changes_counts_the_rows_whose_values_differ():
    shown = _shown(_buy(), _sell(), _buy(symbol="600519", shares=100.0, price=1600.0),
                   _sell(symbol="600519", shares=100.0, price=1700.0))
    edited = shown.copy()
    edited.loc[0, "reason"] = "改了"
    edited.loc[3, "price"] = 10.0
    edited.loc[3, "note"] = "同一行改了两格，还是一行"
    assert jui.pending_changes(shown, edited) == 2


def test_pending_changes_is_about_values_not_about_what_was_touched():
    shown = _shown(_buy(), _sell())
    edited = shown.copy()
    edited.loc[0, "reason"] = shown.loc[0, "reason"]
    assert jui.pending_changes(shown, edited) == 0


def test_pending_changes_survives_the_types_an_editor_hands_back():
    shown = _shown(_buy(), _sell())
    edited = shown.astype(object).copy()
    edited.loc[0, "date"] = str(D_BUY)
    edited.loc[0, "shares"] = 1000
    edited.loc[0, "stop_plan"] = None
    edited.loc[1, "note"] = None
    edited.loc[1, "date"] = D_SELL
    assert jui.pending_changes(shown, edited) == 0
    edited.loc[1, "date"] = D_SELL - timedelta(days=1)
    assert jui.pending_changes(shown, edited) == 1


def test_pending_changes_of_an_untouched_editor_is_zero():
    shown = _shown(_buy(), _sell())
    assert jui.pending_changes(shown, shown.copy()) == 0
    assert jui.pending_changes(shown.iloc[0:0], shown.iloc[0:0]) == 0


def test_pending_changes_measures_with_the_same_ruler_as_the_save():
    shown = _shown(_buy(), _sell())
    spaces = shown.copy()
    spaces.loc[0, "note"] = "   "
    assert jui.pending_changes(shown, spaces) == 1
    trailing = shown.copy()
    trailing.loc[0, "reason"] = shown.loc[0, "reason"] + " "
    assert jui.pending_changes(shown, trailing) == 1
    zero = shown.copy()
    zero.loc[0, "stop_plan"] = 0.0
    assert jui.pending_changes(shown, zero) == 1
    blank = shown.astype(object).copy()
    blank.loc[0, "note"] = None
    blank.loc[0, "stop_plan"] = float("nan")
    assert jui.pending_changes(shown, blank) == 0


def test_pending_changes_would_rather_say_nothing_than_guess():
    shown = _shown(_buy(), _sell())
    assert jui.pending_changes(shown, shown.iloc[:1].copy()) == 0
    assert jui.pending_changes(shown.iloc[:1], shown.copy()) == 0
    assert len(jui.changed_rows(shown, shown.iloc[:1].copy())) == 0


def test_changed_rows_are_what_a_save_would_write():
    shown = _shown(_buy(), _sell(), _buy(symbol="600519", shares=100.0, price=1600.0))
    edited = shown.copy()
    edited.loc[1, "note"] = "补一句"
    rows = jui.changed_rows(shown, edited)
    assert list(rows["trade_id"]) == ["T2"] and list(rows["note"]) == ["补一句"]
    assert list(rows.columns) == list(schema.COLUMNS), "删除按钮那一列不许流进日志文件"


def test_changed_rows_can_leave_out_the_ones_being_deleted():
    shown = _shown(_buy(), _sell(), _buy(symbol="600519", shares=100.0, price=1600.0))
    edited = shown.copy()
    edited.loc[0, "note"] = "改了也白改"
    edited.loc[2, "note"] = "这一行要留着"
    assert list(jui.changed_rows(shown, edited, skip=["T1"])["trade_id"]) == ["T3"]
    assert list(jui.changed_rows(shown, edited)["trade_id"]) == ["T1", "T3"]


def test_the_pending_note_counts_rows_and_says_where_to_save():
    assert jui.pending_note(0) == ""
    said = jui.pending_note(2)
    assert "改了 2 行" in said and "还没保存" in said and "「保存修改」" in said, said
    assert "删除" not in said, "删除不再等保存，这句话里不该再提它"


def test_the_editor_leads_with_what_a_person_reads_and_ends_with_the_record_id():
    order = list(jui.EDITOR_ORDER)
    assert order[0] == jui.DELETE_COLUMN and order[-1] == "trade_id", order
    assert order[1:8] == ["date", "symbol", "name", "kind", "shares", "price", "amount"], order
    assert sorted(order) == sorted([*schema.COLUMNS, jui.DELETE_COLUMN]), \
        "列序必须恰好覆盖全部字段：漏一列，那一列就从表里消失且不报错"
    assert set(jui.editor_columns()) == set(order)


@pytest.mark.parametrize("column, labels", [("kind", "KIND_LABELS"),
                                            ("source", "SOURCE_LABELS")])
def test_the_editor_shows_kind_and_source_in_chinese_but_stores_the_keys(column, labels):
    options = jui.editor_columns()[column]["type_config"]["options"]
    wanted = getattr(jui, labels)
    keys = schema.KINDS if column == "kind" else schema.SOURCES
    assert [o["value"] for o in options] == list(keys)
    assert [o["label"] for o in options] == [wanted[k] for k in keys], options


@pytest.mark.parametrize("column", [*schema.NUM_COLUMNS, "name", "symbol", "date"])
def test_no_column_that_can_grow_is_pinned_to_a_fixed_width(column):
    assert jui.editor_columns()[column]["width"] is None, \
        f"{column} 列被钉成了固定宽度: {jui.editor_columns()[column]['width']}"


def test_export_buttons_say_it_in_words_with_an_icon(tmp_path):
    payloads = jui.export_payloads(pd.DataFrame(columns=list(schema.COLUMNS)), TODAY)
    assert [(p["kind"], p["label"]) for p in payloads] == [("csv", "导出 CSV"),
                                                          ("xlsx", "导出 Excel")]
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    buttons = {e.proto.id.split("-")[-1]: e.proto for e in at.get("download_button")}
    for key, label in ((jui.CSV_KEY, "导出 CSV"), (jui.XLSX_KEY, "导出 Excel")):
        proto = buttons[key]
        assert (proto.label, proto.icon) == (label, ":material/download:"), (proto.label, proto.icon)
        assert "筛选" in proto.help, f"{label} 的提示没说导出的是筛选后的行: {proto.help}"
    assert "Excel" in buttons[jui.CSV_KEY].help, "CSV 能用 Excel 直接打开这件事还得说"


def _toasts(at: AppTest) -> list[str]:
    return [t.value for t in at.toast]


def test_saving_with_nothing_changed_leaves_the_file_and_the_backup_alone(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    two_rows = path.read_bytes()
    at = _page(root)
    at = _delete(at, 1)
    one_row = path.read_bytes()
    assert store.backup_path(path).read_bytes() == two_rows, "前提：备份是删之前的那一版"

    at = at.button(key=jui.SAVE_KEY).click().run()

    assert not at.exception, at.exception
    assert path.read_bytes() == one_row
    assert store.backup_path(path).read_bytes() == two_rows, \
        "一次空保存把唯一的备份换成了删错之后的那一版"
    assert any("没有" in t and "改动" in t for t in _toasts(at)), _toasts(at)


def test_the_save_message_counts_the_rows_that_really_changed(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    at = edit_table(at, {0: {"reason": "改成别的理由"}},
                    dataframe=_log_table_index(at), click=jui.SAVE_KEY)

    assert not at.exception, at.exception
    said = " ".join(_toasts(at))
    assert "改了 1 行" in said and "删除" not in said, said


def test_the_delete_message_says_what_happened_and_how_to_undo(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell(), _buy(symbol="600519", name="贵州茅台", shares=100.0,
                                        price=1600.0, source="discretionary"))
    at = _delete(_page(root), 1)

    assert not at.exception, at.exception
    said = " ".join(_toasts(at))
    assert "已删除 1 条" in said and "改" not in said.split("。")[0], said
    assert "恢复上一版" in said, "刚删完是最需要知道'还能换回来'的时刻"


def _guide():
    return app_module("guide")


def _keys_inside(node) -> set:
    return {getattr(e, "key", None) for e in _walk(node)} - {None}


def _expander(at: AppTest, label: str):
    found = [e for e in at.expander if e.label == label]
    assert len(found) == 1, f"应恰好一个「{label}」折叠区: {[e.label for e in at.expander]}"
    return found[0]


def _check_line(at: AppTest) -> str:
    for body in (e.proto.body for e in at.get("html")):
        # theme.inject() 的 <style> 也走 st.html，里面就有这个类名，不滤掉会蒙对
        if "qd-task-status" in body and not body.lstrip().startswith("<style>"):
            return body
    return ""


def test_fees_and_the_two_optional_fields_are_tucked_into_more(tmp_path):
    at = _fill_entry(_page(_root(tmp_path)))
    more = _expander(at, _guide().JOURNAL_MORE)
    assert more.proto.expanded is False, "「更多」默认应该收起"
    tucked = {jui.FEE_KEY, jui.TAX_KEY, jui.TIME_KEY, jui.NOTE_KEY}
    assert _keys_inside(more) == tucked, _keys_inside(more)
    assert at.number_input(key=jui.FEE_KEY).value == 17.88, "收起来不等于不算"


def test_what_will_be_written_is_spelled_out_on_the_card(tmp_path):
    at = _fill_entry(_page(_root(tmp_path)))
    line = _check_line(at)
    assert _guide().JOURNAL_CHECK_KEY in line, line
    assert "买入 1,000 股 × 71.50 = 71,500.00 元" in line, line
    assert "佣金 17.88" in line and "共付出 71,517.88 元" in line, line


def test_the_check_line_stays_silent_until_shares_and_price_are_in(tmp_path):
    at = _page(_root(tmp_path))
    assert _check_line(at) == "", _check_line(at)


def test_a_fee_typed_by_hand_shows_in_the_check_line_and_lands_in_the_file(tmp_path):
    root = _root(tmp_path)
    at = _fill_entry(_page(root))
    at.number_input(key=jui.FEE_KEY).set_value(5.0)
    at = at.run()
    line = _check_line(at)
    assert "佣金 5.00" in line and "共付出 71,505.00 元" in line, line

    at = at.button(key=jui.SUBMIT_KEY).click().run()
    assert not at.exception, at.exception
    assert store.load_trades(_trades_path(root)).iloc[0]["fee"] == 5.0


def test_the_history_filters_wait_in_a_collapsed_expander(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    box = _expander(at, _guide().JOURNAL_FILTER)
    assert box.proto.expanded is False
    assert _keys_inside(box) == {
        jui.FILTER_START_KEY, jui.FILTER_END_KEY, jui.FILTER_SYMBOL_KEY,
        jui.FILTER_KIND_KEY, jui.FILTER_SOURCE_KEY, jui.FILTER_REASON_KEY}, _keys_inside(box)
    assert not any("筛出" in c.value for c in at.main.caption)
    assert not [b for b in at.button if b.key == jui.FILTER_CLEAR_KEY]


def test_an_active_filter_is_spelled_out_above_the_table_and_can_be_cleared(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    # 六个条件全设上，才看得出「清除筛选」漏没漏清哪一个
    at.date_input(key=jui.FILTER_START_KEY).set_value(D_SELL)
    at.date_input(key=jui.FILTER_END_KEY).set_value(D_SELL)
    at.multiselect(key=jui.FILTER_SYMBOL_KEY).set_value(["000333"])
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at.multiselect(key=jui.FILTER_SOURCE_KEY).set_value(["ma_cross"])
    at.text_input(key=jui.FILTER_REASON_KEY).set_value("跌破")
    at = at.run()

    said = [c.value for c in at.main.caption if "筛出" in c.value]
    assert len(said) == 1, [c.value for c in at.main.caption]
    assert "筛出 1 / 2 条" in said[0] and "卖出" in said[0] and "「跌破」" in said[0], said
    assert "导出" not in said[0], said
    exports = at.get("download_button")
    assert len(exports) == 2 and all("筛选" in e.proto.help for e in exports), \
        [e.proto.help for e in exports]
    clear = at.button(key=jui.FILTER_CLEAR_KEY)
    assert (clear.label, clear.proto.type) == (_guide().JOURNAL_FILTER_CLEAR, "tertiary")

    at = clear.click().run()
    assert not at.exception, at.exception
    assert at.date_input(key=jui.FILTER_START_KEY).value is None
    assert at.date_input(key=jui.FILTER_END_KEY).value is None
    for key in (jui.FILTER_SYMBOL_KEY, jui.FILTER_KIND_KEY, jui.FILTER_SOURCE_KEY):
        assert at.multiselect(key=key).value == [], key
    assert not at.text_input(key=jui.FILTER_REASON_KEY).value
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])]
    assert list(shown[0]["trade_id"]) == ["T1", "T2"], shown[0]
    assert not any("筛出" in c.value for c in at.main.caption)


def test_filtering_everything_away_says_so_and_keeps_the_way_out(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    at.text_input(key=jui.FILTER_REASON_KEY).set_value("根本没有这个词")
    at = at.run()
    assert not at.exception, at.exception
    assert _guide().JOURNAL_FILTER_NONE in _texts(at)
    assert at.button(key=jui.FILTER_CLEAR_KEY), "筛没了更需要「清除筛选」"
    assert not [e for e in at.get("dataframe") if e.proto.id], "筛没了就不画一张空的编辑表"
    keys = action_button_keys(at)
    assert jui.SAVE_KEY not in keys, keys
    assert {jui.RESTORE_KEY, jui.CSV_KEY, jui.XLSX_KEY} <= set(keys), keys


def test_an_empty_journal_shows_the_way_in_and_nothing_to_operate_on(tmp_path):
    at = _page(_root(tmp_path))
    assert not at.exception, at.exception
    guide = _guide()
    assert guide.JOURNAL_EMPTY in _texts(at)
    assert guide.JOURNAL_LOG_TITLE.format(n=0) in _texts(at)
    assert not [e for e in at.expander if e.label == guide.JOURNAL_FILTER], "没有记录时不出筛选"
    assert not at.get("download_button"), "没有记录时不出导出"
    assert not any("导出" in c.value for c in at.main.caption), [c.value for c in at.main.caption]
    assert not [e for e in at.get("dataframe") if e.proto.id]
    restore = at.button(key=jui.RESTORE_KEY)
    assert restore.label == "恢复上一版" and restore.disabled
    head = [h for h in _texts(at).splitlines() if 'class="qd-section"' in h and "历史记录" in h]
    assert head and "qd-help-dot" not in head[0], head


def test_unsaved_edits_are_called_out_next_to_the_save_button(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _page(root)
    quiet = at.button(key=jui.SAVE_KEY)
    assert (quiet.label, quiet.proto.icon, quiet.proto.type) == \
        ("保存修改", ":material/save:", "secondary"), "没有改动时它只是一个安静的按钮"
    assert not any("还没保存" in c.value for c in at.main.caption)

    at = edit_table(at, {0: {"reason": "改一下"}}, dataframe=_log_table_index(at))
    assert not at.exception, at.exception
    said = [c.value for c in at.main.caption if "还没保存" in c.value]
    assert len(said) == 1 and "改了 1 行" in said[0] and "删除" not in said[0], \
        [c.value for c in at.main.caption]
    assert at.button(key=jui.SAVE_KEY).proto.type == "primary"
    assert path.read_bytes() == before, "只是提醒，没点保存就不许动文件"


def test_the_history_table_is_reordered_for_reading_but_carries_every_field(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    editor = at.get("dataframe")[_log_table_index(at)]
    assert list(editor.proto.column_order) == list(jui.EDITOR_ORDER), editor.proto.column_order
    assert set(editor.value.columns) == {*schema.COLUMNS, jui.DELETE_COLUMN}
    # editor.value 是喂进去的表；交回来的那张缺不缺列，要保存一轮才知道
    before = store.load_trades(_trades_path(root))
    at = edit_table(at, {0: {"note": "补一句"}}, dataframe=_log_table_index(at),
                    click=jui.SAVE_KEY)
    assert not at.error, [e.value for e in at.error]
    after = store.load_trades(_trades_path(root))
    assert list(after.columns) == list(schema.COLUMNS)
    untouched = [c for c in schema.COLUMNS if c != "note"]
    pd.testing.assert_frame_equal(after[untouched], before[untouched])
    assert list(after["note"]) == ["补一句", ""]


def test_blank_cells_show_a_dash_not_the_word_none(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root)
    editor = at.get("dataframe")[_log_table_index(at)]
    assert editor.proto.placeholder == "—", repr(editor.proto.placeholder)


def test_the_tools_under_the_table_explain_themselves_on_hover(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    store.save_trades(store.load_trades(path), path)
    at = _page(root)
    guide = _guide()
    assert at.button(key=jui.SAVE_KEY).proto.help == guide.JOURNAL_EDIT_HINT
    assert at.button(key=jui.RESTORE_KEY).proto.help == guide.JOURNAL_RESTORE_HELP
    assert {e.proto.help for e in at.get("download_button")} == set(guide.JOURNAL_EXPORT_HELP.values())
    captions = [c.value for c in at.main.caption]
    assert captions == [], f"没有筛选、没有待保存的改动时，这一页不该有任何常驻的小字: {captions}"
    hint = guide.TABLE_HINTS["journal"]
    assert "不会" in hint and "重算" in hint, "改股数或成交价时金额不会跟着变——这一句不能丢"
    head = [h for h in _texts(at).splitlines() if 'class="qd-section"' in h and "历史记录" in h]
    assert len(head) == 1 and "qd-help-tip" in head[0] and "重算" in head[0], head


def test_recording_a_trade_tells_the_browser_to_empty_the_form(tmp_path):
    root = _root(tmp_path)
    at = _fill_entry(_page(root))
    at.number_input(key=jui.STOP_KEY).set_value(68.0)
    at.text_input(key=jui.NOTE_KEY).set_value("备注一句")
    at.text_input(key=jui.TIME_KEY).set_value("14:35")
    at = at.run()
    at = at.button(key=jui.SUBMIT_KEY).click().run()

    assert not at.exception, at.exception
    assert len(store.load_trades(_trades_path(root))) == 1, "前提：这一笔记下了"
    # 浏览器手里还留着上一笔的值：写回空值时 proto.set_value 为真，它才跟着清；
    # 只删 session_state 的键，后台是空的，框里还是旧的。
    for key in (jui.SYMBOL_KEY, jui.REASON_KEY, jui.NOTE_KEY, jui.TIME_KEY):
        box = at.text_input(key=key)
        assert not box.value and box.proto.set_value, f"{key} 没有被明确清空"
    for key in (jui.SHARES_KEY, jui.PRICE_KEY, jui.STOP_KEY):
        box = at.number_input(key=key)
        assert box.value is None and box.proto.set_value, f"{key} 没有被明确清空"
    assert at.number_input(key=jui.FEE_KEY).value == 0.0
    assert _check_line(at) == "", "表单空了，核对那一行也该消失"


def test_the_form_keeps_direction_source_and_date_after_recording(tmp_path):
    root = _root(tmp_path)
    at = _fill_entry(_page(root), kind="sell", day=D_SELL)
    at.selectbox(key=jui.SOURCE_KEY).set_value("ma_cross")
    at = at.run()
    at = at.button(key=jui.SUBMIT_KEY).click().run()

    assert not at.exception, at.exception
    assert at.button_group(key=jui.KIND_KEY).value == "sell"
    assert at.selectbox(key=jui.SOURCE_KEY).value == "ma_cross"
    assert at.date_input(key=jui.DATE_KEY).value == D_SELL


def test_a_refused_trade_leaves_the_form_as_typed(tmp_path):
    root = _root(tmp_path)
    at = _page(root)
    at.text_input(key=jui.SYMBOL_KEY).set_value("000333")
    at.text_input(key=jui.REASON_KEY).set_value("先写了理由")
    at = at.run()
    at.number_input(key=jui.PRICE_KEY).set_value(71.5)
    at = at.run()
    at = at.button(key=jui.SUBMIT_KEY).click().run()

    assert not _trades_path(root).exists()
    assert at.text_input(key=jui.SYMBOL_KEY).value == "000333"
    assert at.text_input(key=jui.REASON_KEY).value == "先写了理由"
    assert at.number_input(key=jui.PRICE_KEY).value == 71.5


def _record_a_dividend(at: AppTest, amount: float = 320.0) -> AppTest:
    at.button_group(key=jui.OTHER_KIND_KEY).set_value("dividend")
    at.date_input(key=jui.OTHER_DATE_KEY).set_value(D_SELL)
    at.text_input(key=jui.OTHER_SYMBOL_KEY).set_value("000333")
    at.text_input(key=jui.OTHER_REASON_KEY).set_value("2025年度分红")
    at = at.run()
    at.number_input(key=jui.OTHER_AMOUNT_KEY).set_value(amount)
    at = at.run()
    return at.button(key=jui.OTHER_SUBMIT_KEY).click().run()


def test_recording_a_dividend_empties_that_form_so_a_second_click_adds_nothing(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _record_a_dividend(_page(root))

    assert not at.exception, at.exception
    assert list(store.load_trades(_trades_path(root))["kind"]) == ["buy", "dividend"]
    amount = at.number_input(key=jui.OTHER_AMOUNT_KEY)
    assert amount.value is None and amount.proto.set_value, "到账金额没有被明确清空"
    for key in (jui.OTHER_SYMBOL_KEY, jui.OTHER_REASON_KEY):
        box = at.text_input(key=key)
        assert not box.value and box.proto.set_value, f"{key} 没有被明确清空"

    at = at.button(key=jui.OTHER_SUBMIT_KEY).click().run()
    assert list(store.load_trades(_trades_path(root))["kind"]) == ["buy", "dividend"], \
        "再点一次不该多出第二笔分红"


def test_recording_a_dividend_does_not_wipe_a_half_typed_trade(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _fill_entry(_page(root), symbol="600519", shares=100.0, price=1500.0)
    at = _record_a_dividend(at)

    assert not at.exception, at.exception
    assert at.text_input(key=jui.SYMBOL_KEY).value == "600519"
    assert at.number_input(key=jui.SHARES_KEY).value == 100.0
    assert at.number_input(key=jui.PRICE_KEY).value == 1500.0


def test_recording_a_share_adjustment_empties_its_share_count_too(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root)
    at.button_group(key=jui.OTHER_KIND_KEY).set_value("adjust")
    at.date_input(key=jui.OTHER_DATE_KEY).set_value(D_SELL)
    at.text_input(key=jui.OTHER_SYMBOL_KEY).set_value("000333")
    at = at.run()
    at.number_input(key=jui.OTHER_SHARES_KEY).set_value(100.0)
    at = at.run()
    at = at.button(key=jui.OTHER_SUBMIT_KEY).click().run()

    assert not at.exception, at.exception
    assert list(store.load_trades(_trades_path(root))["kind"]) == ["buy", "adjust"]
    shares = at.number_input(key=jui.OTHER_SHARES_KEY)
    assert shares.value is None and shares.proto.set_value, "股数变化没有被明确清空"


# AppTest 不会把 st.data_editor 没保存的改动带到下一轮，浏览器会。这个替身照浏览器的规矩，
# 按改动时的控件 id 每轮原样送回去：id 没变就套到新表的同一行上，变了就作废。
class _Browser:
    def __init__(self, at: AppTest):
        self.at = at
        self.editor_id = ""
        self.edits: dict[int, dict] = {}

    def _editor(self):
        found = [e for e in self.at.get("dataframe") if e.proto.id]
        return found[0] if found else None

    def edit(self, edits: dict[int, dict]) -> AppTest:
        self.editor_id = self._editor().proto.id
        self.edits = edits
        return self.rerun()

    def rerun(self, click: str | None = None, delete: int | None = None) -> AppTest:
        states = self.at._tree.get_widget_states()
        if self.edits:
            state: WidgetState = states.widgets.add()
            state.id = self.editor_id
            state.string_value = json.dumps({
                "edited_rows": {str(row): cells for row, cells in self.edits.items()},
                "added_rows": [], "deleted_rows": []})
        if delete is not None:
            row: WidgetState = states.widgets.add()
            row.id = self._editor().proto.button_click_widgets[jui.DELETE_COLUMN]
            row.string_trigger_value.data = json.dumps({"row": delete, "label": jui.DELETE_LABEL})
        if click is not None:
            pressed: WidgetState = states.widgets.add()
            pressed.id = self.at.button(key=click).id
            pressed.trigger_value = True
        self.at = self.at._run(widget_state=states)
        editor = self._editor()
        if editor is None or editor.proto.id != self.editor_id:
            self.edits = {}
        return self.at

    def delete(self, row: int, *, confirm: bool = True) -> AppTest:
        self.rerun(delete=row)
        return self.rerun(click=jui.DELETE_OK_KEY if confirm else jui.DELETE_CANCEL_KEY)


# 买入、卖出各两笔：两批行数不同的话，带 key 的编辑器也会复位，测不出改动跟着行号跑到另一笔上
def _four_trades(root: Path) -> Path:
    return _journal(
        root, _buy(reason="买一"), _sell(reason="卖一"),
        _buy(symbol="600519", name="贵州茅台", shares=100.0, price=1600.0, reason="买二"),
        _sell(symbol="600519", shares=100.0, price=1700.0, reason="卖二"))


def _pending_notes(at: AppTest) -> list[str]:
    return [c.value for c in at.main.caption if "还没保存" in c.value]


def test_the_delete_button_deletes_the_row_on_screen_not_that_row_of_the_file(tmp_path):
    root = _root(tmp_path)
    path = _four_trades(root)
    at = _page(root)
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = at.run()
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])][0]
    assert list(shown["trade_id"]) == ["T2", "T4"], "前提：表里是卖出那两行"

    at = _click_delete(at, 0)
    assert "卖一" not in _dialog_text(at) and "卖出" in _dialog_text(at)
    assert "美的集团" in _dialog_text(at) or "000333" in _dialog_text(at), _dialog_text(at)
    at = _delete(at, 0)
    assert not at.exception, at.exception
    assert list(store.load_trades(path)["trade_id"]) == ["T1", "T3", "T4"], \
        f"点的是屏幕上第一行（T2），删掉的却是别的: {list(store.load_trades(path)['trade_id'])}"


def test_an_unsaved_edit_does_not_ride_the_row_position_onto_another_trade(tmp_path):
    root = _root(tmp_path)
    path = _four_trades(root)
    before = path.read_bytes()
    browser = _Browser(_page(root))
    browser.at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["buy"])
    browser.rerun()
    browser.edit({0: {"note": "只想给 T1 加的备注"}})
    browser.at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = browser.rerun(click=jui.SAVE_KEY)
    assert not at.exception, at.exception
    assert path.read_bytes() == before, list(store.load_trades(path)["note"])


def test_unsaved_edits_stay_put_while_the_same_rows_are_on_screen(tmp_path):
    root = _root(tmp_path)
    path = _four_trades(root)
    browser = _Browser(_page(root))
    browser.edit({0: {"note": "先写着"}})
    browser.at.text_input(key=jui.SYMBOL_KEY).set_value("600519")
    at = browser.rerun()
    assert any("改了 1 行" in note for note in _pending_notes(at)), _pending_notes(at)
    at = browser.rerun(click=jui.SAVE_KEY)
    assert list(store.load_trades(path)["note"]) == ["先写着", "", "", ""]


def test_a_saved_edit_does_not_come_back_as_unsaved(tmp_path):
    root = _root(tmp_path)
    path = _four_trades(root)
    browser = _Browser(_page(root))
    browser.at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["buy"])
    browser.rerun()
    browser.edit({0: {"reason": "改成别的理由"}})
    at = browser.rerun(click=jui.SAVE_KEY)
    assert list(store.load_trades(path)["reason"])[0] == "改成别的理由"
    saved = path.read_bytes()

    browser.at.text_input(key=jui.SYMBOL_KEY).set_value("600519")
    at = browser.rerun()
    assert _pending_notes(at) == [], "明明保存过了"
    assert at.button(key=jui.SAVE_KEY).proto.type == "secondary"
    browser.at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = browser.rerun()
    assert _pending_notes(at) == [], "换了一批记录，保存过的那次改动不该跟过来"
    at = browser.rerun(click=jui.SAVE_KEY)
    assert path.read_bytes() == saved, \
        f"保存过的那次改动又被套到了别的记录上: {list(store.load_trades(path)['reason'])}"


def test_typing_the_old_value_back_is_not_an_unsaved_change(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    browser = _Browser(_page(root))
    at = browser.edit({0: {"reason": "20日线金叉"}})
    assert _pending_notes(at) == [], _pending_notes(at)
    assert at.button(key=jui.SAVE_KEY).proto.type == "secondary"
    at = browser.rerun(click=jui.SAVE_KEY)
    assert path.read_bytes() == before
    assert _pending_notes(at) == []


def test_restoring_the_previous_version_leaves_no_edit_behind(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    browser = _Browser(_page(root))
    browser.edit({0: {"reason": "第一次改"}})
    browser.rerun(click=jui.SAVE_KEY)
    original = store.backup_path(path).read_bytes()
    browser.edit({1: {"note": "还没保存的备注"}})
    at = browser.rerun(click=jui.RESTORE_KEY)
    assert _guide().JOURNAL_RESTORE_LOSES.format(n=1) in _dialog_text(at), \
        f"没说表里那处改动会丢: {_dialog_text(at)}"
    at = browser.rerun(click=jui.RESTORE_OK_KEY)
    assert path.read_bytes() == original, "前提：换回了上一版"
    at = browser.rerun()
    assert _pending_notes(at) == [], "换回上一版之后还挂着换之前的改动"
    at = browser.rerun(click=jui.SAVE_KEY)
    assert path.read_bytes() == original


def test_whitespace_typed_into_a_blank_cell_is_announced_before_it_is_saved(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    browser = _Browser(_page(root))
    at = browser.edit({0: {"note": "   "}})
    assert any("改了 1 行" in note for note in _pending_notes(at)), _pending_notes(at)
    assert at.button(key=jui.SAVE_KEY).proto.type == "primary"
    at = browser.rerun(click=jui.SAVE_KEY)
    assert any("改了 1 行" in t for t in _toasts(at)), _toasts(at)
    assert list(store.load_trades(path)["note"]) == ["   ", ""]


def test_a_blanked_delete_cell_does_not_take_the_table_down(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    browser = _Browser(_page(root))
    at = browser.edit({0: {jui.DELETE_COLUMN: None}})
    assert not at.exception, at.exception
    assert [e for e in at.get("dataframe") if e.proto.id], "表格不见了"
    assert _pending_notes(at) == [], "那一格被清空不是一处改动"
    assert _dialog(at) is None
    at = browser.rerun(click=jui.SAVE_KEY)
    assert not at.exception, at.exception
    assert path.read_bytes() == before


def test_clearing_a_date_and_saving_is_refused_in_words(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    browser = _Browser(_page(root))
    at = browser.edit({0: {"date": None}})
    assert not at.exception, at.exception
    assert any("改了 1 行" in note for note in _pending_notes(at)), "清空日期是一处改动"
    at = browser.rerun(click=jui.SAVE_KEY)
    assert not at.exception, f"清空日期后保存不该崩页: {at.exception}"
    assert path.read_bytes() == before, "缺日期的行竟然落盘了"
    assert "成交日期" in "".join(str(e.value) for e in at.error), [e.value for e in at.error]


def test_a_refused_trade_does_not_cost_the_table_its_unsaved_edits(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    browser = _Browser(_page(root))
    browser.edit({1: {"note": "还没保存的备注"}})
    at = browser.rerun(click=jui.SUBMIT_KEY)
    assert path.read_bytes() == before, "前提：没记下来"
    assert "".join(str(e.value) for e in at.error), "前提：被拒了，有那句为什么"
    assert any("改了 1 行" in note for note in _pending_notes(at)), \
        f"点了一下「记这一笔」，表里没保存的改动就不提了: {_pending_notes(at)}"


def test_recording_does_not_drop_the_history_filter_for_a_round(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    browser = _Browser(_page(root))
    browser.at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    browser.rerun()
    at = browser.rerun(click=jui.SUBMIT_KEY)
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])][0]
    assert list(shown["trade_id"]) == ["T2"], f"筛选条件丢了一轮: {list(shown['trade_id'])}"
    assert at.multiselect(key=jui.FILTER_KIND_KEY).value == ["sell"]


def test_entry_summary_writes_the_price_out_in_full(tmp_path):
    text = _summary(shares=100000.0, price=3.24567, fee=None)
    assert "× 3.24567 = 324,567.00 元" in text, text


def test_kind_labels_come_from_the_schema_names():
    assert jui.KIND_LABELS == dict(schema.KIND_NAMES)


def test_every_expander_on_the_entry_page_has_a_key():
    import ast

    # 不带 key 的折叠区，页面顶上一冒出报错就会整体挪位、自己合上。AppTest 看不到开合，只能在源码里钉住
    tree = ast.parse((ROOT / "app" / "pages_journal_entry.py").read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") == "expander"]
    assert len(calls) == 3, f"这一页应有三个折叠区（更多 / 其他记录 / 筛选），实际 {len(calls)}"
    for call in calls:
        keys = [kw for kw in call.keywords if kw.arg == "key"]
        assert keys, f"L{call.lineno} 的折叠区没有 key"
    assert len({ast.unparse(kw.value) for c in calls for kw in c.keywords if kw.arg == "key"}) == 3, \
        "折叠区的 key 不许重复"


def test_the_first_refusal_a_newcomer_sees_is_in_plain_chinese(tmp_path):
    at = _page(_root(tmp_path))
    at = at.button(key=jui.SUBMIT_KEY).click().run()
    said = "".join(str(e.value) for e in at.error)
    assert "没有" in said and "股数" in said and "成交价" in said, said
    for key in ("buy", "shares", "price"):
        assert key not in said, f"报错里冒出了内部键 {key!r}: {said}"


def _three_trades(root: Path) -> Path:
    return _journal(root, _buy(), _sell(),
                    _buy(symbol="600519", name="贵州茅台", shares=100.0, price=1600.0,
                         source="discretionary", reason="跌到心理价位"))


def test_the_history_table_leads_with_a_delete_button_not_a_tick_box(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    editor = at.get("dataframe")[_log_table_index(at)]
    columns = json.loads(editor.proto.columns)
    kinds = {name: (c.get("type_config") or {}).get("type") for name, c in columns.items()}
    assert kinds[jui.DELETE_COLUMN] == "button", columns[jui.DELETE_COLUMN]
    assert "checkbox" not in kinds.values(), f"表里不该再有勾选框那一列: {kinds}"
    assert list(editor.proto.column_order)[0] == jui.DELETE_COLUMN
    assert list(editor.proto.button_click_widgets) == [jui.DELETE_COLUMN], "按钮列没有接上点击"
    assert list(editor.value[jui.DELETE_COLUMN]) == [jui.DELETE_LABEL] * 2
    assert _dialog(at) is None, "没点删除，确认框不许自己冒出来"


def test_the_confirmation_names_the_record_and_says_how_to_undo(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _click_delete(_page(root), 0)
    assert not at.exception, at.exception
    guide = _guide()
    assert _dialog(at).proto.dialog.title == guide.JOURNAL_DELETE_TITLE
    said = _dialog_text(at)
    assert guide.JOURNAL_DELETE_ASK in said, said
    for part in ("2026-08-03", "买入", "美的集团（000333）", "1,000 股 × 71.50"):
        assert part in said, f"确认框里没写 {part}: {said}"
    assert "2026-08-24" not in said, "没点的那一条不该出现在确认框里"
    assert guide.JOURNAL_DELETE_UNDO in said and "「恢复上一版」" in guide.JOURNAL_DELETE_UNDO
    assert "还没保存" not in said and "换不回来" not in said, f"没有的事不许说: {said}"
    for key in ("buy", "T1", "trade_id", "ma_cross"):
        assert key not in said, f"确认框里冒出了 {key!r}: {said}"


def test_the_confirmation_ends_with_cancel_then_a_primary_delete_on_the_right(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _click_delete(_page(root), 0)
    guide = _guide()
    cancel, confirm = at.button(key=jui.DELETE_CANCEL_KEY), at.button(key=jui.DELETE_OK_KEY)
    assert (cancel.label, cancel.proto.type) == (guide.JOURNAL_DELETE_CANCEL, "secondary")
    assert (confirm.label, confirm.proto.type, confirm.proto.icon) == \
        (guide.JOURNAL_DELETE_OK, "primary", ":material/delete:")
    row = element_path(at, jui.DELETE_OK_KEY)[-1]
    assert row is element_path(at, jui.DELETE_CANCEL_KEY)[-1], "两个按钮应在同一行"
    flex = row.proto.flex_container
    assert flex.direction == flex.Direction.HORIZONTAL and flex.justify == flex.Justify.JUSTIFY_END
    assert [k for e in _walk(row) if (k := getattr(e, "key", None))] == \
        [jui.DELETE_CANCEL_KEY, jui.DELETE_OK_KEY], "主按钮在最右"
    assert any(n is _dialog(at) for n in element_path(at, jui.DELETE_OK_KEY)), "按钮得在确认框里"


def test_the_confirmation_stays_open_through_reruns_it_did_not_ask_for(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _click_delete(_page(root), 1)
    assert "卖出" in _dialog_text(at), "前提：确认框开了，问的是第二条"

    # 弹框一出来就抢走焦点，表单里敲了没回车的内容会在这时提交，引出一次整页重跑
    at.text_input(key=jui.SYMBOL_KEY).set_value("600")
    at = at.run()
    assert not at.exception, at.exception
    assert _dialog(at) is not None, "别处引起的一次整页重跑，把确认框关掉了"
    assert "卖出" in _dialog_text(at) and "2026-08-24" in _dialog_text(at), "框还在，问的却不是那一条了"
    assert path.read_bytes() == before

    at = _answer(at)
    assert list(store.load_trades(path)["trade_id"]) == ["T1"]


def test_the_confirmation_catches_up_with_an_edit_that_lands_a_moment_later(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    late = {0: {"note": "刚改完没回车"}}
    at = _click_delete(_page(root), 2)
    assert "还没保存" not in _dialog_text(at), "前提：改动还没到"

    # 表格里敲了没回车的改动要晚一百多毫秒才送到后台，这时确认框已经开了
    at = edit_table(at, late, dataframe=_log_table_index(at))
    assert not at.exception, at.exception
    assert _guide().JOURNAL_DELETE_ALSO_SAVES.format(n=1) in _dialog_text(at), _dialog_text(at)

    at = _answer(at, edits=late)
    saved = store.load_trades(path)
    assert list(saved["trade_id"]) == ["T1", "T2"] and list(saved["note"]) == ["刚改完没回车", ""]


def test_the_confirmation_stands_when_a_filter_hides_the_record_under_it(tmp_path):
    root = _root(tmp_path)
    path = _four_trades(root)
    at = _click_delete(_page(root), 0)
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = at.run()
    assert not at.exception, at.exception
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])][0]
    assert list(shown["trade_id"]) == ["T2", "T4"], "前提：表里已经没有点的那一条"
    assert _dialog(at) is not None and _toasts(at) == [], f"它还在账上，框却收了: {_toasts(at)}"
    assert "2026-08-03" in _dialog_text(at) and "买入" in _dialog_text(at), _dialog_text(at)

    at = _answer(at)
    assert list(store.load_trades(path)["trade_id"]) == ["T2", "T3", "T4"]


@pytest.mark.parametrize("confirm", [True, False])
def test_an_answered_confirmation_does_not_come_back(tmp_path, confirm):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _delete(_page(root), 1, confirm=confirm)
    assert _dialog(at) is None and jui.DELETE_ASK_KEY not in at.session_state
    at.text_input(key=jui.SYMBOL_KEY).set_value("600519")
    at = at.run()
    assert not at.exception and _dialog(at) is None


def test_closing_the_confirmation_withdraws_the_request(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _dismiss(_click_delete(_page(root), 1))
    assert not at.exception, at.exception
    assert _dialog(at) is None and jui.DELETE_ASK_KEY not in at.session_state
    assert path.read_bytes() == before and not store.backup_path(path).exists()
    at = at.run()
    assert _dialog(at) is None


def test_a_pending_request_is_dropped_when_the_ledger_cannot_be_read(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    good = path.read_bytes()
    at = _click_delete(_page(root), 0)
    assert _dialog(at) is not None, "前提：确认框开了"
    path.write_text("这不是一份交易记录\n", encoding="utf-8")
    at = at.run()
    assert at.error, "前提：这一轮文件读不出来"
    assert _dialog(at) is None and jui.DELETE_ASK_KEY not in at.session_state
    path.write_bytes(good)
    at = at.run()
    assert not at.exception and _dialog(at) is None


def test_leaving_the_page_withdraws_the_request(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _click_delete(_page(root), 0)
    assert _dialog(at) is not None, "前提：确认框开了"
    at = goto_page(at, REPORT_PAGE)
    assert not at.exception, at.exception
    assert _dialog(at) is None and jui.DELETE_ASK_KEY not in at.session_state
    at = goto_page(at, PAGE)
    assert _dialog(at) is None and path.read_bytes() == before


def test_the_confirmation_closes_itself_when_the_record_goes_away_under_it(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    at = _click_delete(_page(root), 1)
    assert _dialog(at) is not None, "前提：确认框开了"
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T2"], path)
    after = path.read_bytes()
    at = at.run()
    assert not at.exception, at.exception
    assert _dialog(at) is None and jui.DELETE_ASK_KEY not in at.session_state
    assert any(_guide().JOURNAL_DELETE_GONE in t for t in _toasts(at)), _toasts(at)
    assert path.read_bytes() == after


def test_a_click_on_a_row_that_is_not_there_is_ignored(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    for row in (2, 7):  # 表里两行，2 是第一个越界的行号
        at = _click_delete(_page(root), row)
        assert not at.exception, f"点第 {row} 行：{at.exception}"
        assert _dialog(at) is None and path.read_bytes() == before
        assert jui.DELETE_ASK_KEY not in at.session_state and _toasts(at) == [], _toasts(at)


def test_the_click_is_resolved_against_the_table_that_was_on_screen(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    at = _page(root)
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T1"], path)
    at = _click_delete(at, 1)
    said = _dialog_text(at)
    assert "卖出" in said and "美的集团" in said and "贵州茅台" not in said, said
    at = _answer(at)
    assert list(store.load_trades(path)["trade_id"]) == ["T3"]


def test_a_click_from_a_table_that_is_no_longer_on_screen_is_dropped(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    at = _page(root)
    stale = _delete_states(at, 0)
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T1"], path)
    before = path.read_bytes()
    at = at.run()
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])][0]
    assert list(shown["trade_id"]) == ["T2", "T3"], "前提：后台已经换了一批行"

    at = at._run(widget_state=stale)
    assert not at.exception, at.exception
    assert _dialog(at) is None, f"旧表上的点击被拿去新表里认了: {_dialog(at) and _dialog_text(at)}"
    assert path.read_bytes() == before


def test_clicking_delete_on_a_record_that_is_already_gone_says_so(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    at = _page(root)
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T2"], path)
    after = path.read_bytes()
    at = _click_delete(at, 1)
    assert not at.exception, at.exception
    assert _dialog(at) is None
    assert any(_guide().JOURNAL_DELETE_GONE in t for t in _toasts(at)), _toasts(at)
    assert path.read_bytes() == after


def test_deleting_leaves_every_other_record_exactly_as_it_was(tmp_path):
    root = _root(tmp_path)
    path = _four_trades(root)
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    at = _delete(_page(root), 1)
    assert not at.exception, at.exception
    assert path.read_text(encoding="utf-8-sig").splitlines() == [l for l in lines if not l.startswith("T2,")]


def test_deleting_with_a_filter_on_keeps_the_filter(tmp_path):
    root = _root(tmp_path)
    path = _four_trades(root)
    browser = _Browser(_page(root))
    browser.at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    browser.rerun()
    at = browser.delete(0)
    assert not at.exception, at.exception
    assert list(store.load_trades(path)["trade_id"]) == ["T1", "T3", "T4"]
    shown = [f for f in _frames(at) if "trade_id" in getattr(f, "columns", [])][0]
    assert list(shown["trade_id"]) == ["T4"], f"筛选条件丢了一轮: {list(shown['trade_id'])}"
    assert at.multiselect(key=jui.FILTER_KIND_KEY).value == ["sell"]
    assert any("筛出 1 / 3 条" in c.value for c in at.main.caption), [c.value for c in at.main.caption]


def test_deleting_with_unsaved_edits_elsewhere_says_so_and_saves_them_too(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    before = path.read_bytes()
    edits = {0: {"note": "补一句备注"}}
    at = _click_delete(_page(root), 2, edits=edits)
    assert _guide().JOURNAL_DELETE_ALSO_SAVES.format(n=1) in _dialog_text(at), _dialog_text(at)
    assert path.read_bytes() == before, "还没确认"

    at = _delete(at, 2, edits=edits)
    assert not at.exception, at.exception
    saved = store.load_trades(path)
    assert list(saved["trade_id"]) == ["T1", "T2"] and list(saved["note"]) == ["补一句备注", ""]
    assert store.backup_path(path).read_bytes() == before, "删除与那处改动应是同一次写入"
    said = " ".join(_toasts(at))
    assert "已删除 1 条" in said and "保存了" in said and "1 行" in said, said


def test_unsaved_edits_on_the_record_being_deleted_are_not_announced(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    edits = {2: {"note": "改了也白改"}}
    at = _click_delete(_page(root), 2, edits=edits)
    assert "还没保存" not in _dialog_text(at), _dialog_text(at)
    at = _delete(at, 2, edits=edits)
    assert list(store.load_trades(path)["note"]) == ["", ""]
    assert "保存了" not in " ".join(_toasts(at)), _toasts(at)


def _dialog_errors(at: AppTest) -> str:
    box = _dialog(at)
    assert box is not None, "确认框没开"
    return "".join(str(e.value) for e in _walk(box) if getattr(e, "type", "") == "error")


def test_a_broken_unsaved_edit_stops_the_delete_and_nothing_is_written(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    before = path.read_bytes()
    at = _delete(_page(root), 2, edits={0: {"shares": None}})
    assert not at.exception, at.exception
    assert path.read_bytes() == before, "坏行竟然落盘了，或者那一条竟然被删了"
    assert not store.backup_path(path).exists()
    said = _dialog_errors(at)
    assert "没有删除" in said and "T1" in said and "股数" in said, said


def test_a_refused_delete_says_why_inside_the_confirmation(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    broken = {0: {"shares": None}}
    at = _delete(_page(root), 2, edits=broken)
    box = _dialog(at)
    assert box is not None, "删不成，确认框却关了"
    assert "没有删除" in _dialog_errors(at)
    assert not [e for e in at.main.error], f"原因该写在确认框里: {[e.value for e in at.main.error]}"
    order = [getattr(e, "key", None) or getattr(e, "type", "") for e in _walk(box)]
    assert order.index("error") < order.index(jui.DELETE_CANCEL_KEY), f"原因要在两个按钮上面: {order}"
    at = _answer(at, confirm=False, edits=broken)
    assert _dialog(at) is None and list(store.load_trades(path)["trade_id"]) == ["T1", "T2", "T3"]


def test_opening_and_cancelling_the_confirmation_keeps_the_unsaved_edits(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    browser = _Browser(_page(root))
    browser.edit({0: {"note": "先写着"}})
    at = browser.delete(1, confirm=False)
    assert not at.exception, at.exception
    assert any("改了 1 行" in note for note in _pending_notes(at)), _pending_notes(at)
    browser.rerun(click=jui.SAVE_KEY)
    saved = store.load_trades(path)
    assert list(saved["trade_id"]) == ["T1", "T2"] and list(saved["note"]) == ["先写着", ""]


def test_the_second_delete_in_a_row_says_the_first_can_no_longer_come_back(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    at = _page(root)
    guide = _guide()
    assert "换不回来" not in _dialog_text(_click_delete(at, 0)), "第一次删：没有哪一条会因此换不回来"

    at = _delete(at, 0)
    assert list(store.load_trades(path)["trade_id"]) == ["T2", "T3"], "前提：T1 删掉了"
    at = _click_delete(at, 1)
    said = _dialog_text(at)
    assert guide.JOURNAL_DELETE_FADING.format(n=1) in said, said
    assert "换不回来" in guide.JOURNAL_DELETE_FADING and "「恢复上一版」" in guide.JOURNAL_DELETE_FADING
    asked, fading = said.index("贵州茅台"), said.index("美的集团")
    assert asked < said.index(guide.JOURNAL_DELETE_FADING.format(n=1)) < fading, \
        f"先说要删哪一条，再说哪一条会跟着换不回来: {said}"
    assert "2026-08-03 买入 美的集团（000333） 1,000 股 × 71.50" in " ".join(said[fading - 20:].split()), \
        f"换不回来的那一条也要写明是哪一条: {said}"


def test_no_warning_when_the_previous_version_holds_nothing_the_ledger_lacks(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    at = _page(root)
    at = edit_table(at, {0: {"note": "补一句"}}, dataframe=_log_table_index(at), click=jui.SAVE_KEY)
    assert store.backup_path(path).exists(), "前提：有上一版了"
    assert "换不回来" not in _dialog_text(_click_delete(at, 1))


def test_records_that_are_merely_filtered_out_are_not_said_to_be_lost(tmp_path):
    root = _root(tmp_path)
    path = _four_trades(root)
    at = _page(root)
    at = edit_table(at, {0: {"note": "补一句"}}, dataframe=_log_table_index(at), click=jui.SAVE_KEY)
    assert len(store.load_trades(store.backup_path(path))) == 4, "前提：上一版里四条都在"
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = at.run()
    at = _click_delete(at, 0)
    assert "换不回来" not in _dialog_text(at), _dialog_text(at)


def test_deleting_the_last_record_leaves_the_empty_state_with_a_way_back(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy())
    one_row = path.read_bytes()
    at = _delete(_page(root), 0)
    assert not at.exception, at.exception
    assert len(store.load_trades(path)) == 0
    assert _guide().JOURNAL_EMPTY in _texts(at)
    assert any("已删除 1 条" in t for t in _toasts(at)), _toasts(at)
    assert not at.button(key=jui.RESTORE_KEY).disabled, "删光之后恢复不了"
    at = _restore(at)
    assert not at.exception, at.exception
    assert path.read_bytes() == one_row


def test_saving_no_longer_deletes_anything(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    at = _page(root)
    at = edit_table(at, {0: {"note": "补一句"}}, dataframe=_log_table_index(at), click=jui.SAVE_KEY)
    assert list(store.load_trades(path)["trade_id"]) == ["T1", "T2"]
    assert all("删除" not in t for t in _toasts(at)), _toasts(at)
    assert "删除" not in _guide().JOURNAL_EDIT_HINT and "勾" not in _guide().JOURNAL_EDIT_HINT


def _reference_edit_paragraph(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("**改与删**"))


def test_the_reference_describes_the_delete_button_not_the_tick_box():
    said = _reference_edit_paragraph(REFERENCE)
    for part in ("删除按钮", "确认框", "会一起保存", "换不回来", "on_delete_click"):
        assert part in said, f"参考手册「改与删」一段没写到：{part}"
    assert "勾最左边" not in said and "勾了几行要删" not in said, "参考手册还在讲那一列勾选框"


def _flashes(monkeypatch) -> list[tuple[str, str]]:
    said: list[tuple[str, str]] = []
    monkeypatch.setattr(jui, "flash", lambda level, text: said.append((level, text)))
    return said


def test_delete_trades_removes_by_record_id_and_leaves_the_previous_version(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path = _three_trades(tmp_path)
    before = path.read_bytes()
    assert jui.delete_trades(["T2"], path=path, today=TODAY) is True
    assert list(store.load_trades(path)["trade_id"]) == ["T1", "T3"]
    assert store.backup_path(path).read_bytes() == before, "删之前的那一版得留着"
    assert [level for level, _ in said] == ["ok"], said
    assert "已删除 1 条" in said[0][1] and "「恢复上一版」" in said[0][1], said


def test_delete_trades_touches_nothing_when_the_record_is_already_gone(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path = _three_trades(tmp_path)
    before = path.read_bytes()
    for ids in (["T9"], ["T1", "T9"]):
        assert jui.delete_trades(ids, path=path, today=TODAY) is False
        assert path.read_bytes() == before and not store.backup_path(path).exists()
    assert [level for level, _ in said] == ["error", "error"] and "不在" in said[0][1], said
    assert "T9" not in said[0][1] and "trade_id" not in said[0][1], f"这句话是给使用者看的: {said[0][1]}"


def test_delete_trades_touches_nothing_when_an_edited_record_is_already_gone(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path = _three_trades(tmp_path)
    shown = jui.editor_frame(store.load_trades(path))
    edited = shown.copy()
    edited.loc[0, "note"] = "补一句"
    pending = jui.changed_rows(shown, edited, skip=["T2"])
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T1"], path)
    after, previous = path.read_bytes(), store.backup_path(path).read_bytes()
    assert jui.delete_trades(["T2"], path=path, today=TODAY, pending=pending) is False
    assert path.read_bytes() == after and store.backup_path(path).read_bytes() == previous
    level, text = said[0]
    assert level == "error" and "不在" in text, said
    for leaked in ("trade_id", "ValueError", "T1"):
        assert leaked not in text, f"这句话是给使用者看的，不该有 {leaked!r}: {text}"


def test_delete_trades_writes_the_unsaved_edits_of_other_rows_in_the_same_go(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path = _three_trades(tmp_path)
    before = path.read_bytes()
    shown = jui.editor_frame(store.load_trades(path))
    edited = shown.copy()
    edited.loc[0, "note"] = "补一句"
    pending = jui.changed_rows(shown, edited, skip=["T2"])
    assert jui.delete_trades(["T2"], path=path, today=TODAY, pending=pending) is True
    saved = store.load_trades(path)
    assert list(saved["trade_id"]) == ["T1", "T3"] and list(saved["note"]) == ["补一句", ""]
    assert store.backup_path(path).read_bytes() == before, "一次写入、一份上一版"
    assert "已删除 1 条" in said[0][1] and "保存了" in said[0][1] and "1 行" in said[0][1], said


def test_delete_trades_refuses_everything_when_an_unsaved_edit_is_broken(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path = _three_trades(tmp_path)
    before = path.read_bytes()
    shown = jui.editor_frame(store.load_trades(path))
    edited = shown.astype(object).copy()
    edited.loc[0, "shares"] = None
    pending = jui.changed_rows(shown, edited, skip=["T2"])
    assert len(pending) == 1, "前提：那一行算改过"
    assert jui.delete_trades(["T2"], path=path, today=TODAY, pending=pending) is False
    assert path.read_bytes() == before and not store.backup_path(path).exists()
    assert said[0][0] == "error" and "没有删除" in said[0][1], said


def test_delete_trades_reports_a_failed_write_and_leaves_the_file_alone(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path = _three_trades(tmp_path)
    before = path.read_bytes()

    def boom(*args, **kwargs):
        raise OSError("磁盘满了")
    monkeypatch.setattr(store, "save_trades", boom)
    assert jui.delete_trades(["T2"], path=path, today=TODAY) is False
    assert path.read_bytes() == before
    assert said[0][0] == "error" and "删除失败" in said[0][1] and "磁盘满了" in said[0][1], said


def _write_by_recording(path: Path) -> bool:
    return jui.submit(_buy(symbol="600036", name="招商银行", shares=500.0, price=40.0),
                      path=path, costs=COSTS, today=TODAY)


def _write_by_saving_an_edit(path: Path) -> bool:
    shown = jui.editor_frame(store.load_trades(path))
    edited = shown.copy()
    edited.loc[0, "note"] = "补一句"
    return jui.save_edits(edited, path=path, today=TODAY)


def _write_by_deleting(path: Path) -> bool:
    return jui.delete_trades(["T1"], path=path, today=TODAY)


_WAYS_TO_WRITE = [
    pytest.param(_write_by_recording, "这一笔没有记下来", id="记一笔"),
    pytest.param(_write_by_saving_an_edit, "日志文件未被修改", id="保存修改"),
    pytest.param(_write_by_deleting, "记录没有被修改", id="删除"),
]


@pytest.mark.parametrize("write, verdict", _WAYS_TO_WRITE)
def test_a_write_that_fails_leaves_the_journal_and_the_previous_version_as_they_were(
        tmp_path, monkeypatch, write, verdict):
    said = _flashes(monkeypatch)
    path = _three_trades(tmp_path)
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T3"], path)
    journal, previous = path.read_bytes(), store.backup_path(path).read_bytes()
    assert previous != journal, "前提：上一版与当前这版不一样，换没换才看得出来"

    def disk_full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")
    # 桩打在 to_csv 上，不换掉整个 save_trades：另存上一版和替换都走真的，才看得出上一版有没有被动过
    monkeypatch.setattr(pd.DataFrame, "to_csv", disk_full)

    assert write(path) is False

    assert path.read_bytes() == journal, "页面说没动，日志却变了"
    assert store.backup_path(path).read_bytes() == previous, \
        "页面说没动，上一版却被换成了当前这一版：点「恢复上一版」再也换不回原来那一版"
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]
    assert len(said) == 1, said
    level, text = said[0]
    assert level == "error" and verdict in text and "No space left" in text, said
    assert store.PREVIOUS_VERSION_SPENT not in text, f"上一版好好的，页面却说它没用了: {text}"


@pytest.mark.parametrize("write, verdict", _WAYS_TO_WRITE)
def test_when_the_previous_version_did_get_replaced_the_page_says_so(
        tmp_path, monkeypatch, write, verdict):
    said = _flashes(monkeypatch)
    path = _three_trades(tmp_path)
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T3"], path)
    journal = path.read_bytes()
    real_replace = store.os.replace

    def no_room_to_swap_the_journal(src, dst, *args, **kwargs):
        # 落盘那一层的测试用的是 PermissionError，这里用普通的 OSError：两种都得接上那句话
        if Path(dst) == path:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", no_room_to_swap_the_journal)

    assert write(path) is False

    assert path.read_bytes() == journal, "页面说没动，日志却变了"
    assert store.backup_path(path).read_bytes() == journal, "前提：上一版这时确实已经被换成了当前这一版"
    assert len(said) == 1, said
    level, text = said[0]
    assert level == "error" and verdict in text and "No space left" in text, said
    assert text.endswith(verdict + "。" + store.PREVIOUS_VERSION_SPENT), \
        f"上一版被换掉了，页面却没有提: {text}"


def _two_versions_on_disk(root: Path) -> tuple[Path, bytes, bytes]:
    path = _three_trades(root)
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T3"], path)
    return path, path.read_bytes(), store.backup_path(path).read_bytes()


def test_a_restore_that_could_not_finish_is_undone_and_says_nothing_changed(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path, journal, previous = _two_versions_on_disk(tmp_path)
    bak = store.backup_path(path)
    real_replace = store.os.replace

    def the_backup_is_locked(src, dst, *args, **kwargs):
        if Path(dst) == bak:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", the_backup_is_locked)

    assert jui.restore_backup(path=path) is False

    assert path.read_bytes() == journal and bak.read_bytes() == previous, "页面说没动，文件却变了"
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]
    assert len(said) == 1, said
    level, text = said[0]
    assert level == "error" and "恢复失败" in text and text.endswith("记录未被修改。"), said
    assert "Operation not permitted" in text, said


def test_a_restore_stuck_halfway_is_never_reported_as_nothing_changed(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path, journal, previous = _two_versions_on_disk(tmp_path)
    bak = store.backup_path(path)
    real_replace, renames = store.os.replace, []

    def only_the_first_rename_works(src, dst, *args, **kwargs):
        renames.append(Path(dst).name)
        # 第二次改名是换上一版，第三次是把日志换回去；两次报不同的错，才看得出页面引的是哪一次
        if len(renames) == 2:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        if len(renames) == 3:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", only_the_first_rename_works)

    assert jui.restore_backup(path=path) is True, "记录已经换了，确认框得关掉，让页面换上新的一批"

    kept = [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]
    assert len(kept) == 1 and kept[0].read_bytes() == journal, "点恢复之前的那一版得原样留着"
    assert path.read_bytes() == previous and bak.read_bytes() == previous, "前提：确实停在了半路"
    assert len(said) == 1, said
    level, text = said[0]
    assert level == "error" and "只恢复了一半" in text, said
    assert "未被修改" not in text and "没有被修改" not in text, f"记录明明已经换了: {text}"
    assert "记录已经换成了上一版" in text, f"没说现在是什么样: {text}"
    assert "换不回它" in text, f"没说再点一次没用: {text}"
    assert "它没有丢" in text, f"没说那一版还在: {text}"
    # 两处：说它在哪，和说拿哪个文件去改名
    assert text.count(f"`{kept[0].name}`") == 2, f"得写明那一版在哪个文件里: {text}"
    # 带反引号比：临时文件的名字也以 trades.csv.bak 开头，光比名字分不出说没说
    assert f"改名为 `{bak.name}`" in text and "恢复上一版" in text, f"得说怎么把它换回来: {text}"
    assert f"先把文件夹里现有的 `{bak.name}` 删掉" in text and "一模一样" in text, \
        f"照这句话在访达里做不下去: {text}"
    assert "Operation not permitted" in text and "No space left" not in text, f"原因说的不是那一下: {text}"
    assert "RestoreHalfDone" not in text, f"这句话是给使用者看的: {text}"


def test_only_our_own_sentence_is_carried_onto_the_page():
    plain, ours, both = OSError("写不进去"), OSError("写不进去"), OSError("写不进去")
    plain.add_note("some library: retry later")
    ours.add_note(store.PREVIOUS_VERSION_SPENT)
    both.add_note("some library: retry later")
    both.add_note(store.PREVIOUS_VERSION_SPENT)

    assert jui.spent_note(OSError("写不进去")) == "" and jui.spent_note(plain) == ""
    assert jui.spent_note(ours) == jui.spent_note(both) == store.PREVIOUS_VERSION_SPENT


def test_an_unreadable_previous_version_is_reported_as_such(tmp_path, monkeypatch):
    said = _flashes(monkeypatch)
    path, journal, _ = _two_versions_on_disk(tmp_path)
    bak = store.backup_path(path)
    bak.write_text("symbol,kind\n600519,buy\n", encoding="utf-8")
    broken = bak.read_bytes()

    assert jui.restore_backup(path=path) is False

    assert path.read_bytes() == journal and bak.read_bytes() == broken
    assert len(said) == 1, said
    level, text = said[0]
    assert level == "error" and "上一版备份读不出来" in text and text.endswith("记录未被修改。"), said
    assert ".bak.bak" not in text and "交易日志文件损坏" not in text and "不要删" not in text, said


def test_the_delete_plan_gathers_what_the_confirmation_has_to_say(tmp_path):
    path = _three_trades(tmp_path)
    trades = store.load_trades(path)
    shown = jui.editor_frame(trades)
    edited = shown.copy()
    edited.loc[0, "note"] = "补一句"
    edited.loc[1, "note"] = "要删的这一条也改了，不算数"
    rows, pending, fading = jui.delete_plan(["T2"], trades, (shown, edited), path)
    assert [row["trade_id"] for row in rows] == ["T2"] and rows[0]["kind"] == "sell"
    assert list(pending["trade_id"]) == ["T1"] and list(pending["note"]) == ["补一句"]
    assert fading == [], "还没有上一版"
    only_buys = jui.editor_frame(trades[trades["kind"] == "buy"])
    rows, pending, _ = jui.delete_plan(["T2"], trades, (only_buys, only_buys.copy()), path)
    assert [row["trade_id"] for row in rows] == ["T2"] and len(pending) == 0


def test_the_delete_plan_has_nothing_to_save_when_there_is_no_table(tmp_path):
    path = _three_trades(tmp_path)
    rows, pending, fading = jui.delete_plan(["T3"], store.load_trades(path), None, path)
    assert [row["trade_id"] for row in rows] == ["T3"]
    assert len(pending) == 0 and "trade_id" in pending.columns


def test_the_delete_plan_is_none_when_the_record_is_gone(tmp_path):
    path = _three_trades(tmp_path)
    trades = store.load_trades(path)
    assert jui.delete_plan(["T9"], trades, None, path) is None
    assert jui.delete_plan(["T1", "T9"], trades, None, path) is None


def test_the_delete_plan_measures_the_previous_version_against_the_whole_ledger(tmp_path):
    path = _three_trades(tmp_path)
    trades = store.load_trades(path)
    store.save_trades(trades, path)  # 原样再存一次才有上一版；没有上一版，fading 本来就是空的
    shown = jui.editor_frame(trades[trades["kind"] == "sell"])
    rows, pending, fading = jui.delete_plan(["T2"], trades, (shown, shown.copy()), path)
    assert fading == [], f"筛掉的记录被说成了换不回来: {[row['trade_id'] for row in fading]}"
    store.save_trades(trades[trades["trade_id"] != "T1"], path)
    rows, pending, fading = jui.delete_plan(["T2"], store.load_trades(path), None, path)
    assert [row["trade_id"] for row in fading] == ["T1"]


def _rewritten(path: Path, change) -> None:
    trades = store.load_trades(path)
    store.save_trades(change(trades), path)


def _three_kinds_of_change(root: Path) -> Path:
    """上一版：T1 T2 T3。现在：T1 改了两项，T2 删了，T3 没动，多了 T4。"""
    path = _three_trades(root)

    def change(trades):
        trades.loc[0, ["price", "reason"]] = [73.25, "改过的理由"]
        added = schema.apply_defaults(_buy(symbol="000651", name="格力电器", shares=300.0, price=41.0), costs=COSTS)
        added["trade_id"] = "T4"
        kept = trades[trades["trade_id"] != "T2"]
        return pd.concat([kept, pd.DataFrame([added], columns=list(schema.COLUMNS))], ignore_index=True)
    _rewritten(path, change)
    return path


def test_the_restore_plan_sorts_records_into_back_gone_and_reverted(tmp_path):
    path = _three_kinds_of_change(tmp_path)
    plan = jui.restore_plan(store.load_trades(path), path)
    assert [row["trade_id"] for row in plan.back] == ["T2"]
    assert [row["trade_id"] for row in plan.gone] == ["T4"]
    assert [(row["trade_id"], row["price"], columns) for row, columns in plan.reverted] == \
        [("T1", 71.5, ["成交价", "理由"])], plan.reverted


def test_the_restore_plan_does_not_mistake_a_blank_cell_for_a_change(tmp_path):
    path = _three_trades(tmp_path)
    _rewritten(path, lambda trades: trades)
    plan = jui.restore_plan(store.load_trades(path), path)
    assert plan == jui.RestorePlan(back=[], gone=[], reverted=[]), plan


def test_the_restore_plan_is_not_guessed_when_the_previous_version_cannot_be_read(tmp_path):
    path = _three_trades(tmp_path)
    store.backup_path(path).write_text("symbol,kind\n600519,buy\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        jui.restore_plan(store.load_trades(path), path)


def test_the_restore_confirmation_says_which_records_come_back_go_away_or_change(tmp_path):
    root = _root(tmp_path)
    path = _three_kinds_of_change(root)
    before = path.read_bytes()
    at = _ask_restore(_page(root))
    assert not at.exception, at.exception
    guide = _guide()
    assert _dialog(at).proto.dialog.title == guide.JOURNAL_RESTORE_TITLE
    said = " ".join(_dialog_text(at).split())
    places = [said.index(part) for part in (
        guide.JOURNAL_RESTORE_ASK,
        guide.JOURNAL_RESTORE_BACK.format(n=1), "2026-08-24 卖出",
        guide.JOURNAL_RESTORE_GONE.format(n=1), "格力电器（000651）",
        guide.JOURNAL_RESTORE_REVERTED.format(n=1), "美的集团（000333） 1,000 股 × 71.50，改回成交价、理由",
        guide.JOURNAL_RESTORE_UNDO)]
    assert places == sorted(places), said
    assert "贵州茅台" not in said, f"没有变化的那一条不该出现: {said}"
    assert "没保存" not in said, f"没有的事不许说: {said}"
    for key in ("T1", "T2", "T4", "buy", "reason", ".bak"):
        assert key not in said, f"确认框里冒出了 {key!r}: {said}"
    cancel, confirm = at.button(key=jui.RESTORE_CANCEL_KEY), at.button(key=jui.RESTORE_OK_KEY)
    assert (cancel.label, cancel.proto.type) == ("取消", "secondary")
    assert (confirm.label, confirm.proto.type, confirm.proto.icon) == ("恢复", "primary", ":material/undo:")
    assert path.read_bytes() == before


def test_only_the_kinds_of_change_that_happen_are_mentioned(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _ask_restore(_delete(_page(root), 1))
    guide, said = _guide(), _dialog_text(at)
    assert guide.JOURNAL_RESTORE_BACK.format(n=1) in said, said
    assert "会消失" not in said and "会改回" not in said, said


@pytest.mark.parametrize("leave", ["取消", "关掉", "去别的页"])
def test_walking_away_from_the_restore_confirmation_changes_nothing(leave, tmp_path):
    root = _root(tmp_path)
    path = _three_kinds_of_change(root)
    before = path.read_bytes(), store.backup_path(path).read_bytes()
    at = _ask_restore(_page(root))
    assert _dialog(at) is not None, "前提：确认框开了"
    if leave == "取消":
        at = _answer(at, confirm=False, keys=RESTORE_ANSWERS)
    elif leave == "关掉":
        at = _dismiss(at)
    else:
        at = goto_page(goto_page(at, REPORT_PAGE), PAGE)
    assert not at.exception, at.exception
    assert _dialog(at) is None and jui.RESTORE_ASK_KEY not in at.session_state
    at = at.run()
    assert _dialog(at) is None, "确认框自己又弹出来了"
    assert (path.read_bytes(), store.backup_path(path).read_bytes()) == before


def test_the_restore_confirmation_stays_open_through_reruns_it_did_not_ask_for(tmp_path):
    root = _root(tmp_path)
    _three_kinds_of_change(root)
    at = _ask_restore(_page(root))
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = at.run()
    assert not at.exception, at.exception
    said = _dialog_text(at)
    assert "格力电器" in said and "美的集团" in said, f"筛选只管表格，恢复的是整本记录: {said}"


def test_only_the_latest_question_is_asked(tmp_path):
    root = _root(tmp_path)
    _three_kinds_of_change(root)
    guide = _guide()
    at = _click_delete(_ask_restore(_page(root)), 0)
    assert not at.exception, at.exception
    assert _dialog(at).proto.dialog.title == guide.JOURNAL_DELETE_TITLE
    at = _answer(at, confirm=False)
    assert _dialog(at) is None, "答完删除，前面那次恢复又冒出来了"
    at = _ask_restore(_click_delete(at, 0))
    assert not at.exception, at.exception
    assert _dialog(at).proto.dialog.title == guide.JOURNAL_RESTORE_TITLE
    assert _dialog(_answer(at, confirm=False, keys=RESTORE_ANSWERS)) is None


def test_there_is_nothing_to_confirm_when_the_previous_version_is_the_same(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    _rewritten(path, lambda trades: trades)
    at = _ask_restore(_page(root))
    assert _guide().JOURNAL_RESTORE_SAME in _dialog_text(at), _dialog_text(at)
    assert at.button(key=jui.RESTORE_OK_KEY).disabled and not at.button(key=jui.RESTORE_CANCEL_KEY).disabled


def test_nothing_is_asked_once_the_previous_version_is_gone(tmp_path):
    root = _root(tmp_path)
    path = _three_kinds_of_change(root)
    at = _page(root)
    before = path.read_bytes()
    store.backup_path(path).unlink()
    at = _ask_restore(at)
    assert not at.exception, at.exception
    assert _dialog(at) is None and at.button(key=jui.RESTORE_KEY).disabled
    assert path.read_bytes() == before


def test_a_previous_version_that_cannot_be_read_is_said_before_confirming(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    store.backup_path(path).write_text("symbol,kind\n600519,buy\n", encoding="utf-8")
    before = path.read_bytes()
    at = _ask_restore(_page(root))
    assert not at.exception, at.exception
    said = _dialog_text(at)
    assert "上一版读不出来" in said and "列不匹配" in said and "没有受影响" in said, said
    assert "不要删" not in said, f"那是记录文件坏了时的话: {said}"
    assert at.button(key=jui.RESTORE_OK_KEY).disabled
    assert path.read_bytes() == before


def test_a_restore_that_fails_says_why_inside_the_confirmation(tmp_path, monkeypatch):
    root = _root(tmp_path)
    path = _three_kinds_of_change(root)
    before = path.read_bytes()
    at = _ask_restore(_page(root))

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(store, "_write_beside", full)
    at = _answer(at, keys=RESTORE_ANSWERS)
    assert not at.exception, at.exception
    assert "恢复失败" in _dialog_errors(at) and "记录未被修改" in _dialog_errors(at), _dialog_errors(at)
    assert not [e for e in at.main.error], "原因该写在确认框里"
    assert path.read_bytes() == before


def test_a_restore_stuck_halfway_closes_the_confirmation_and_shows_the_new_records(tmp_path, monkeypatch):
    root = _root(tmp_path)
    path = _three_kinds_of_change(root)
    at = _ask_restore(_page(root))
    real_replace, renames = store.os.replace, []

    def only_the_first_rename_works(src, dst, *args, **kwargs):
        renames.append(dst)
        if len(renames) > 1:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", only_the_first_rename_works)
    at = _answer(at, keys=RESTORE_ANSWERS)
    assert not at.exception, at.exception
    assert _dialog(at) is None, "记录已经换了，确认框里列的变化就不对了"
    assert any("只恢复了一半" in e.value for e in at.main.error), [e.value for e in at.main.error]
    assert list(store.load_trades(path)["trade_id"]) == ["T1", "T2", "T3"]


def test_only_in_backup_is_what_a_restore_could_still_bring_back(tmp_path):
    path = _three_trades(tmp_path)
    assert jui.only_in_backup(store.load_trades(path), path) == [], "还没有上一版"
    trades = store.load_trades(path)
    store.save_trades(trades[trades["trade_id"] != "T2"], path)
    left = jui.only_in_backup(store.load_trades(path), path)
    assert [row["trade_id"] for row in left] == ["T2"] and left[0]["kind"] == "sell", left
    store.restore_backup(path)
    assert jui.only_in_backup(store.load_trades(path), path) == []


def test_only_in_backup_shrugs_at_a_previous_version_it_cannot_read(tmp_path):
    path = _three_trades(tmp_path)
    store.backup_path(path).write_text("symbol,kind\n600519,buy\n", encoding="utf-8")
    assert jui.only_in_backup(store.load_trades(path), path) == []


def _column_row(at: AppTest, key: str):
    rows = [n for n in element_path(at, key)
            if any(getattr(c, "type", "") == "column" for c in getattr(n, "children", {}).values())]
    assert rows, f"{key} 不在任何一行分栏里"
    return rows[-1]


def _row_layout(at: AppTest, key: str) -> list[tuple[list[str], float]]:
    return [([k for e in _walk(col) if (k := getattr(e, "key", None))], col.weight)
            for col in _column_row(at, key).children.values()]


def _page_order(at: AppTest) -> list[str]:
    out = []
    for e in _walk(at.main):
        if key := getattr(e, "key", None):
            out.append(key)
        elif (body := getattr(getattr(e, "proto", None), "body", None)) and "qd-" in body:
            out.append(body)
    return out


def test_direction_is_a_toggle_above_the_fields_not_one_of_them(tmp_path):
    at = _page(_root(tmp_path))
    kind = at.button_group(key=jui.KIND_KEY)
    assert kind.options == ["买入", "卖出"] and kind.value == "buy"
    assert kind.proto.required, "点已经选中的那个不许变成「都没选」"
    assert kind.proto.label_visibility.value == kind.proto.label_visibility.COLLAPSED, \
        "「买入｜卖出」自己就说清了这是什么，上面不必再顶一行「方向」"
    assert getattr(element_path(at, jui.KIND_KEY)[-1], "type", "") != "column", \
        "方向又被塞回某一行分栏里了"
    order = _page_order(at)
    assert order.index(jui.KIND_KEY) < order.index(jui.SYMBOL_KEY), "切换在四个输入框上面"


def _nested_rows(at: AppTest, key: str) -> list[list[tuple[list[str], float]]]:
    """key 所在的那几层分栏，从外到里。"""
    return [[([k for e in _walk(col) if (k := getattr(e, "key", None))], col.weight)
             for col in n.children.values()]
            for n in element_path(at, key)
            if any(getattr(c, "type", "") == "column" for c in getattr(n, "children", {}).values())]


def _pixels(row: list[tuple[list[str], float]], width: float) -> list[float]:
    room = width - 16 * (len(row) - 1)
    return [room * weight / sum(w for _, w in row) for _, weight in row]


@pytest.mark.parametrize("first, second, third, fourth", [
    (jui.SYMBOL_KEY, jui.DATE_KEY, jui.SHARES_KEY, jui.PRICE_KEY),
    (jui.OTHER_SYMBOL_KEY, jui.OTHER_DATE_KEY, jui.OTHER_SHARES_KEY, jui.OTHER_AMOUNT_KEY),
    (jui.FEE_KEY, jui.TAX_KEY, jui.TIME_KEY, jui.NOTE_KEY)])
def test_four_fields_to_a_row_stay_readable_in_a_narrow_window(first, second, third, fourth, tmp_path):
    at = _page(_root(tmp_path))
    outer, left = _nested_rows(at, first)
    assert [keys for keys, _ in outer] == [[first, second], [third, fourth]], outer
    assert [keys for keys, _ in left] == [[first], [second]], left
    right = _nested_rows(at, third)[1]
    assert [keys for keys, _ in right] == [[third], [fourth]], right

    halves = _pixels(outer, 532)  # 1024 宽的窗口、侧栏开着时，表单里面的宽度
    symbol, day = _pixels(left, halves[0])
    assert day >= 145, f"日期显示不全: {day:.0f}"
    assert symbol >= 80, f"六位代码显示不全: {symbol:.0f}"
    # 数字框窄于 120 像素时不带加减按钮，地方都留给数字；比 120 宽一点点反而最挤
    assert all(90 <= width < 120 for width in _pixels(right, halves[1])), _pixels(right, halves[1])


@pytest.mark.parametrize("above, reason, inner", [
    (jui.SYMBOL_KEY, jui.REASON_KEY, [jui.SOURCE_KEY, jui.STOP_KEY]),
    (jui.OTHER_SYMBOL_KEY, jui.OTHER_REASON_KEY, [jui.OTHER_SOURCE_KEY, jui.OTHER_SUBMIT_KEY])])
def test_the_why_row_lines_up_with_the_four_fields_above(above, reason, inner, tmp_path):
    at = _page(_root(tmp_path))
    fields, why = _nested_rows(at, above), _nested_rows(at, reason)
    assert [keys for keys, _ in why[0]] == [[reason], inner], why
    assert [w for _, w in why[0]] == [w for _, w in fields[0]], "左右两半的宽度和上一行不一样"
    right = _nested_rows(at, inner[0])[1]
    assert [keys for keys, _ in right] == [[key] for key in inner], right
    assert len({w for _, w in right}) == 1, right


def test_the_filters_are_two_rows_of_three(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    rows = [_row_layout(at, key) for key in (jui.FILTER_START_KEY, jui.FILTER_KIND_KEY)]
    assert [[keys for keys, _ in row] for row in rows] == [
        [[jui.FILTER_START_KEY], [jui.FILTER_END_KEY], [jui.FILTER_SYMBOL_KEY]],
        [[jui.FILTER_KIND_KEY], [jui.FILTER_SOURCE_KEY], [jui.FILTER_REASON_KEY]]], rows
    for row in rows:
        assert min(_pixels(row, 564)) >= 145, f"窄窗口里日期显示不全: {_pixels(row, 564)}"


def test_an_empty_form_carries_no_standing_explanation(tmp_path):
    at = _page(_root(tmp_path))
    assert [c.value for c in at.main.caption] == [], [c.value for c in at.main.caption]
    shown = [b for b in _page_order(at) if "qd-task-lead" in b or "qd-task-status" in b]
    assert shown == [], f"什么都没填，表单底部却有字: {shown}"
    tip = at.text_input(key=jui.SYMBOL_KEY).proto.help
    assert tip == _guide().JOURNAL_SYMBOL_HELP and "价格区间" in tip and "离线" not in tip


@pytest.mark.parametrize("key", [jui.SYMBOL_KEY, jui.DATE_KEY, jui.SHARES_KEY, jui.PRICE_KEY,
                                 jui.REASON_KEY, jui.SOURCE_KEY, jui.STOP_KEY,
                                 jui.OTHER_SYMBOL_KEY, jui.OTHER_DATE_KEY, jui.OTHER_SHARES_KEY,
                                 jui.OTHER_AMOUNT_KEY, jui.OTHER_SOURCE_KEY, jui.OTHER_REASON_KEY])
def test_field_titles_carry_no_explanations_in_brackets(tmp_path, key):
    at = _page(_root(tmp_path))
    widget = next(e for e in _walk(at.main) if getattr(e, "key", None) == key)
    assert "（" not in widget.label and "(" not in widget.label, widget.label


def test_the_check_lines_sit_in_the_footer_beside_the_submit_button(tmp_path):
    at = _fill_entry(_page(_root(tmp_path)))
    left, right = _column_row(at, jui.SUBMIT_KEY).children.values()
    said = [b for e in _walk(left) if (b := getattr(getattr(e, "proto", None), "body", None))]
    assert len(said) == 1 and "qd-task-lead" in said[0] and "qd-task-status" in said[0], said
    assert "美的" in said[0] or "000333" in said[0], said
    assert "共付出 71,517.88 元" in said[0], said
    assert _keys_inside(right) == {jui.SUBMIT_KEY}
    order = _page_order(at)
    assert order.index(jui.FEE_KEY) < order.index(said[0]) < order.index(jui.SUBMIT_KEY), \
        "核对在「更多」之后、主按钮之前——它是表单的最后一样东西"


def test_the_submit_button_is_the_primary_one_in_the_bottom_right(tmp_path):
    at = _page(_root(tmp_path))
    button = at.button(key=jui.SUBMIT_KEY)
    assert (button.label, button.proto.type) == ("记这一笔", "primary")
    assert sits_on_the_right(at, jui.SUBMIT_KEY), "「记这一笔」应在表单右下角"
    card_keys = [k for k in _page_order(at) if k in (jui.KIND_KEY, jui.SYMBOL_KEY, jui.REASON_KEY,
                                                     jui.FEE_KEY, jui.SUBMIT_KEY)]
    assert card_keys[-1] == jui.SUBMIT_KEY, f"主按钮是表单里的最后一个控件: {card_keys}"


def test_other_records_form_is_laid_out_like_the_main_one(tmp_path):
    at = _page(_root(tmp_path))
    guide = _guide()
    box = next(e for e in at.expander if e.label.startswith("其他记录"))
    kind = at.button_group(key=jui.OTHER_KIND_KEY)
    assert kind.options == ["股数调整", "现金分红"] and kind.value == "adjust" and kind.proto.required
    assert at.button(key=jui.OTHER_SUBMIT_KEY).label == "记这一条"
    assert sits_on_the_right(at, jui.OTHER_SUBMIT_KEY)
    assert not [e for e in _walk(box) if getattr(e, "type", "") == "caption"], "折叠区里又有常驻的灰字了"
    assert at.number_input(key=jui.OTHER_SHARES_KEY).proto.help == guide.JOURNAL_ADJUST_HELP
    assert at.number_input(key=jui.OTHER_SHARES_KEY).proto.placeholder == "100 或 -50"
    assert at.number_input(key=jui.OTHER_AMOUNT_KEY).proto.help == guide.JOURNAL_DIVIDEND_HELP
    assert "不改成本总额" in guide.JOURNAL_ADJUST_HELP and "佣金" in guide.JOURNAL_DIVIDEND_HELP


def test_every_button_on_the_entry_page_sits_on_the_right(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = at.run()
    keys = action_button_keys(at)
    assert set(keys) == {jui.SUBMIT_KEY, jui.OTHER_SUBMIT_KEY, jui.FILTER_CLEAR_KEY, jui.SAVE_KEY,
                         jui.RESTORE_KEY, jui.CSV_KEY, jui.XLSX_KEY}, keys
    for key in keys:
        assert sits_on_the_right(at, key), f"{key} 不在右边"


def test_the_actions_under_the_table_are_one_row_ending_with_save(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    row = [jui.RESTORE_KEY, jui.CSV_KEY, jui.XLSX_KEY, jui.SAVE_KEY]
    assert [k for k in _page_order(at) if k in row] == row
    assert len({id(element_path(at, key)[-1]) for key in row}) == 1, "四个按钮应在同一行"
    editor = at.get("dataframe")[_log_table_index(at)]
    order = [e for e in _walk(at.main)]
    assert order.index(editor) < order.index(at.button(key=jui.SAVE_KEY)), "这一行在表格下面"


def test_the_pending_note_appears_below_the_actions_and_moves_no_button(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    row = [jui.RESTORE_KEY, jui.CSV_KEY, jui.XLSX_KEY, jui.SAVE_KEY]
    at = _page(root)
    quiet = {key: element_slot(at, key) for key in row}

    at = edit_table(at, {0: {"reason": "改了理由"}}, dataframe=_log_table_index(at))
    assert not at.exception, at.exception
    notes = [c for c in at.main.caption if "还没保存" in c.value]
    assert len(notes) == 1, [c.value for c in at.main.caption]
    assert {key: element_slot(at, key) for key in row} == quiet, "提醒一出现，按钮挪了位置"
    order = [e for e in _walk(at.main)]
    holder = element_path(at, jui.SAVE_KEY)[-1]
    assert order.index(holder) < order.index(notes[0]), "提醒要在按钮那一行下面"
    box = path_to_element(at, notes[0])[-1].proto.flex_container
    assert box.direction == box.Direction.HORIZONTAL and box.justify == box.Justify.JUSTIFY_END
    assert at.button(key=jui.SAVE_KEY).proto.type == "primary"


def test_the_submit_button_does_not_move_when_the_check_lines_appear(tmp_path):
    at = _page(_root(tmp_path))
    empty = element_slot(at, jui.SUBMIT_KEY)
    at = _fill_entry(at)
    assert _check_line(at), "前提：核对那两行出来了"
    assert element_slot(at, jui.SUBMIT_KEY) == empty
    for column in _column_row(at, jui.SUBMIT_KEY).children.values():
        align = column.proto.vertical_alignment
        assert align == column.proto.VerticalAlignment.TOP, "核对与按钮那一行要顶端对齐"


def test_the_action_row_survives_a_missing_excel_writer(tmp_path, monkeypatch):
    def no_excel(frame):
        raise RuntimeError("导出 Excel 需要另装一个库")
    monkeypatch.setattr(export, "to_excel_bytes", no_excel)
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    assert not at.exception, at.exception
    keys = action_button_keys(at)
    assert jui.XLSX_KEY not in keys and {jui.CSV_KEY, jui.SAVE_KEY, jui.RESTORE_KEY} <= set(keys), keys
    said = [c for c in at.main.caption if "导出 Excel 需要" in c.value]
    assert len(said) == 1, [c.value for c in at.main.caption]
    assert path_to_element(at, said[0])[-1] is element_path(at, jui.CSV_KEY)[-1], \
        "那句说明应在导出那一组里，占着 Excel 按钮的位置"
    for key in keys:
        assert sits_on_the_right(at, key), key


def test_the_longest_prefill_note_still_fits_on_one_line():
    guide = _guide()
    text = (guide.JOURNAL_PREFILLED.format(source="唐奇安通道突破信号", day="2026-08-25") + guide.JOURNAL_PREFILL_DATE
            + guide.JOURNAL_PREFILL_SHARES.format(shares="1,000") + guide.JOURNAL_PREFILL_FIX)
    assert len(text) < 85, (len(text), text)


def _report_section(at: AppTest, title: str) -> str:
    heads = [b for e in at.get("html")
             if f'class="qd-section">{title}' in (b := e.proto.body)]
    assert len(heads) == 1, heads
    return heads[0]


def test_the_report_page_keeps_how_the_numbers_are_counted_in_the_dashboard_dot(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    head = _report_section(at, "仪表盘")
    tip = head.split('class="qd-help-tip">', 1)[1]
    assert "收益率" in tip and "同一套口径" in tip and "不按 0 算" in tip, tip
    assert "qd-help-wide" in head, "三段话，要用宽档的提示框"
    shown = "\n".join(c.value for c in at.main.caption)
    for gone in ("同一套口径", "金额一律是", "同一个函数"):
        assert gone not in shown, f"页面上又常驻着一句口径说明：{gone}"


def test_positions_without_a_price_are_still_called_out_in_one_short_line(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    line = _guide().JOURNAL_UNPRICED.format(n=1)
    assert line in [c.value for c in at.main.caption], [c.value for c in at.main.caption]
    assert len(line) < 30 and "跑一次" not in line, line


def test_report_tables_in_tabs_get_a_short_help_line_above_them(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    guide, theme = _guide(), app_module("theme")
    lines = [b for e in at.get("html") if 'class="qd-help-line"' in (b := e.proto.body)
             and not b.lstrip().startswith("<style>")]
    assert lines == [theme.help_line(guide.TABLE_HELP_LABEL, guide.TABLE_HINTS["closings"]),
                     theme.help_line(guide.TABLE_HELP_LABEL, guide.TABLE_HINTS["by_source"])], lines
    shown = [c.value for c in at.main.caption]
    assert guide.TABLE_HINTS["closings"] not in shown and guide.TABLE_HINTS["by_source"] not in shown
    order = [e for e in _walk(at.main)]
    tables = list(at.get("dataframe"))
    assert len(tables) >= 2, "前提：平仓明细与来源对比两张表都画出来了"
    for body in lines:
        line = next(e for e in order if getattr(getattr(e, "proto", None), "body", None) == body)
        after = order[order.index(line) + 1]
        assert any(after is t for t in tables), "「读表说明」下面紧跟的应该是表格"


def test_an_empty_report_table_gets_no_help_line(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root, REPORT_PAGE)
    assert not at.exception, at.exception
    assert not [e for e in at.get("html") if 'class="qd-help-line"' in e.proto.body
                and not e.proto.body.lstrip().startswith("<style>")]


# 表格右上角的浮动工具条显出来时，顶边比表格顶边高出多少；streamlit 1.67.0，在真实浏览器里量的
TOOLBAR_RISE_REM = 2.75
# 页面上相邻两个元素之间的空隙，在真实浏览器里量的
ELEMENT_GAP_REM = 1.0
ROOT_PX = 16
# st.page_link 的链接上下各多出这么多像素可点：自己高 28，占的那一行只有 20；按钮占多大就能点多大
LINK_OVERHANG_PX = 4

FILTER_KEYS = (jui.FILTER_START_KEY, jui.FILTER_END_KEY, jui.FILTER_SYMBOL_KEY,
               jui.FILTER_KIND_KEY, jui.FILTER_SOURCE_KEY, jui.FILTER_REASON_KEY)


def _log_table(at: AppTest):
    return at.get("dataframe")[_log_table_index(at)]


def _just_above(at: AppTest, target):
    siblings = list(path_to_element(at, target)[-1].children.values())
    index = next(i for i, child in enumerate(siblings) if child is target)
    return siblings[index - 1] if index else None


def _is_room(element) -> bool:
    return getattr(element, "type", "") == "space"


def _filtered_page(tmp_path, **filters) -> AppTest:
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    for key, value in filters.items():
        widget = next(e for e in _walk(at.main) if getattr(e, "key", None) == key)
        widget.set_value(value)
    return at.run() if filters else at


def test_the_clear_button_is_kept_out_from_under_the_table_toolbar(tmp_path):
    at = _filtered_page(tmp_path, **{jui.FILTER_KIND_KEY: ["sell"]})
    assert not at.exception, at.exception
    room = _just_above(at, _log_table(at))
    assert _is_room(room), f"表格正上方应该是一条空当，实际是 {getattr(room, 'type', room)}"
    row = _just_above(at, room)
    assert jui.FILTER_CLEAR_KEY in _keys_inside(row), "空当上面紧挨着的应该是「清除筛选」那一行"
    assert sits_on_the_right(at, jui.FILTER_CLEAR_KEY)
    assert [c.value for c in _walk(row) if getattr(c, "type", "") == "caption"] == [
        _guide().JOURNAL_FILTERED.format(shown=1, total=2, summary="类型 卖出")]


def test_the_filter_box_ends_with_room_for_the_table_toolbar(tmp_path):
    at = _filtered_page(tmp_path)
    box = _expander(at, _guide().JOURNAL_FILTER)
    children = list(box.children.values())
    assert _is_room(children[-1]), \
        f"折叠区里最后一样应该是空当，实际是 {[getattr(c, 'type', '?') for c in children]}"
    inside = list(_walk(box))
    for key in FILTER_KEYS:
        widget = next(e for e in inside if getattr(e, "key", None) == key)
        assert inside.index(widget) < inside.index(children[-1]), f"{key} 排到空当后面去了"
    assert [e for e in inside if _is_room(e)] == [children[-1]], "折叠区里只垫这一条"


def test_without_a_filter_the_table_still_sits_right_under_the_filter_box(tmp_path):
    at = _filtered_page(tmp_path)
    above = _just_above(at, _log_table(at))
    assert above is _expander(at, _guide().JOURNAL_FILTER), \
        f"表格上面紧挨着的应该是「筛选」折叠区，实际是 {getattr(above, 'type', above)}"
    rooms = [e for e in _walk(at.main) if _is_room(e)]
    assert len(rooms) == 1, "没有筛选时，整页只有折叠区里那一条空当"


def test_filtering_everything_away_leaves_no_gap_for_a_table_that_is_not_there(tmp_path):
    at = _filtered_page(tmp_path, **{jui.FILTER_REASON_KEY: "根本没有这个词"})
    assert not at.exception, at.exception
    said = next(e for e in _walk(at.main)
                if getattr(e, "type", "") == "markdown" and e.value == _guide().JOURNAL_FILTER_NONE)
    assert jui.FILTER_CLEAR_KEY in _keys_inside(_just_above(at, said))
    box = _expander(at, _guide().JOURNAL_FILTER)
    outside = [e for e in _walk(at.main) if _is_room(e) and not any(e is i for i in _walk(box))]
    assert outside == [], "没有表格，却在折叠区外面垫了空当"


def test_every_gap_left_for_the_table_toolbar_is_the_agreed_size(tmp_path, monkeypatch):
    sizes: list = []
    monkeypatch.setattr(st, "space", lambda size="small": sizes.append(size))
    at = _filtered_page(tmp_path)
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    sizes.clear()
    at = at.run()
    assert not at.exception, at.exception
    room = app_module("ui").TOOLBAR_ROOM
    assert len(sizes) == 2, f"有筛选时垫两处（折叠区里面、表格上面），实际 {len(sizes)} 处"
    assert set(sizes) == {room}, sizes
    assert isinstance(room, int) and not isinstance(room, bool), f"空当的高度按像素给: {room!r}"
    # 空当自己也是一个元素，上下各有一道空隙
    clearance = 2 * ELEMENT_GAP_REM * ROOT_PX + room
    needed = TOOLBAR_RISE_REM * ROOT_PX + LINK_OVERHANG_PX
    assert clearance >= needed, f"表格上方只让出 {clearance} 像素，要让出 {needed} 像素"
    assert room <= 20, room


def test_gaps_for_the_table_toolbar_all_go_through_the_one_helper():
    app = ROOT / "app"
    elsewhere = sorted(p.name for p in app.glob("*.py")
                       if p.name != "ui.py" and ".space(" in p.read_text(encoding="utf-8"))
    assert elsewhere == [], f"这些页面自己垫了空当: {elsewhere}"
    assert (app / "ui.py").read_text(encoding="utf-8").count(".space(") == 1


def test_streamlit_still_lifts_the_table_toolbar_by_the_distance_we_measured():
    """这个距离没有公开接口，升级 streamlit 时变了别的测试也不会红，所以直接查装着的前端。
    红了就在真实浏览器里重新量（量法在 docs/superpowers/specs/2026-11-18-table-toolbar-room-design.md），
    再改 TOOLBAR_RISE_REM 与 ui.TOOLBAR_ROOM。
    """
    chunks = [path.read_text(encoding="utf-8", errors="ignore")
              for path in (Path(st.__file__).parent / "static").rglob("*.js")]

    def only(pattern: str, marker: str = "") -> str:
        found = [hit for text in chunks if marker in text for hit in re.findall(pattern, text)]
        assert len(found) == 1, \
            f"前端里 {pattern} 有 {len(found)} 处：streamlit 换了写法，重新量一遍"
        return found[0]

    toolbar = "top 100ms 100ms"  # 工具条显出来的那条过渡，整个前端里只有它这么写
    rest = float(only(r"top:\w+\?\w+:`-([\d.]+)rem`", toolbar)) * ROOT_PX
    formula = only(r"`calc\(-1 \* \((.+?)\)\)`", toolbar)
    assert re.sub(r"\$\{[^}]*\}", "x", formula) == "x + x + max(x, x) + x + x", \
        f"工具条上移的算式变了（现在是 {formula}）：重新量一遍"
    names = re.findall(r"\$\{\w+\.\w+\.(\w+)\}", formula)
    px = {name: float(only(rf"\b{name}:`([\d.]+)rem`", "smallElementHeight:`")) * ROOT_PX
          for name in names}
    floor = only(r"minHeight:`max\(\$\{\w+\.sizes\.smallElementHeight\}, \$\{(\w+)\}\)`")
    px["smallElementHeight"] = max(px["smallElementHeight"],
                                   float(only(rf"\b{floor}=`(\d+)px`", "minHeight:`max(${")))
    rise = sum(px[name] for name in names)
    assert (rise, rest) == (TOOLBAR_RISE_REM * ROOT_PX, ELEMENT_GAP_REM * ROOT_PX), \
        f"工具条的位置变了（现在抬 {rise} 像素，平时高出表格 {rest} 像素）：重新量一遍，再改空当的高度"
