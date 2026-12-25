import json
from datetime import date, datetime, timedelta

import pytest
from streamlit.testing.v1 import AppTest

from quant import market
from quant.journal import importer, store
from quant.market.store import MarketStore
from tests import broker_files
from tests.conftest import app_module, element_path, element_slot, goto_page, sits_on_the_right
from tests.test_dashboard_journal import (PAGE, REPORT_PAGE, TODAY, _Browser, _answer, _ask_restore, _buy, _cache,
                                          _dialog, _dialog_text, _guide, _journal, _log_table_index, _page,
                                          _page_order, _pending_notes, _restore, _root, _sell, _toasts,
                                          _trades_path, _walk, jui)

HEADER = "成交日期,证券代码,证券名称,操作,成交数量,成交均价,佣金,印花税"
FILE = "成交记录.csv"

BOUGHT = "20260803,000333,美的集团,买入,1000,71.5,18.59,0"
SOLD = "20260824,000333,美的集团,卖出,1000,75,19.5,37.5"
BOTH_NEW = ("20260805,600519,贵州茅台,买入,100,1480,38.48,0", "20260806,600519,贵州茅台,卖出,100,1490,38.7,74.5")


def _csv(*rows: str, header: str = HEADER) -> bytes:
    return "\n".join([header, *rows]).encode("utf-8")


def _iui():
    return app_module("import_ui")


def _uploader(at: AppTest):
    found = at.get("file_uploader")
    assert len(found) == 1, found
    return found[0]


def _choose(at: AppTest, content: bytes, name: str = FILE) -> AppTest:
    at = _uploader(at).set_value((name, content, "text/csv")).run()
    assert not at.exception, at.exception
    return at


def _import(at: AppTest) -> AppTest:
    at = at.button(key=_iui().SUBMIT_KEY).click().run()
    assert not at.exception, at.exception
    return at


def _can_import(at: AppTest) -> bool:
    return any(b.key == _iui().SUBMIT_KEY for b in at.button)


def _box(at: AppTest):
    found = [e for e in at.expander if e.label == _guide().JOURNAL_IMPORT_TITLE]
    assert len(found) == 1, [e.label for e in at.expander]
    return found[0]


def _said(at: AppTest) -> str:
    """「导入交割单」那一块里说的话。"""
    parts = []
    for e in _walk(_box(at)):
        parts.append(getattr(getattr(e, "proto", None), "body", "") or "")
        if getattr(e, "type", "") in ("markdown", "error"):
            parts.append(str(e.value))
    return "\n".join(parts)


def _preview(at: AppTest) -> list[tuple]:
    inside = {id(e) for e in _walk(_box(at))}
    table, = [e.value for e in at.get("dataframe") if id(e) in inside]
    return [(row["状态"], row["日期"], row["类型"], row["股数"], row["成交价"]) for _, row in table.iterrows()]


def _log_ids(at: AppTest) -> list[str]:
    return list(at.get("dataframe")[_log_table_index(at)].value["trade_id"])


def _filter_notes(at: AppTest) -> list[str]:
    return [c.value for c in at.main.caption if "筛出" in c.value]


def _scripts(at: AppTest) -> int:
    return sum(_iui().LAND_ON_LOG in e.proto.body for e in at.get("html"))


def test_nothing_is_added_to_the_page_until_a_file_is_chosen(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _page(root)
    assert not at.exception, at.exception
    assert not _box(at).proto.expanded, "平时要收着"
    assert not _can_import(at) and _said(at).strip() == ""
    assert not at.main.caption, [c.value for c in at.main.caption]


def test_choosing_a_file_then_one_click_books_it(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    at = _choose(_page(root), _csv(BOUGHT, SOLD, *BOTH_NEW))
    assert "会导入 <b>2</b> 条，2 条账本里已经有了。" in _said(at), _said(at)
    assert _preview(at) == [("会导入", "2026-08-05", "买入", 100, 1480), ("会导入", "2026-08-06", "卖出", 100, 1490),
                            ("已经有了", "2026-08-03", "买入", 1000, 71.5), ("已经有了", "2026-08-24", "卖出", 1000, 75)]
    assert len(store.load_trades(path)) == 2, "还没点导入就写进去了"

    at = _import(at)
    booked = store.load_trades(path)
    assert list(booked["symbol"]) == ["000333", "000333", "600519", "600519"]
    assert list(booked["fee"])[2:] == [38.48, 38.7] and list(booked["tax"])[2:] == [0, 74.5]
    assert _toasts(at) == [_guide().JOURNAL_IMPORT_DONE.format(n=2)]
    assert _log_ids(at) == list(booked["trade_id"])[2:], "导完该停在能看到它们的地方，只列刚导入的"
    assert _filter_notes(at) == ["筛出 2 / 4 条：刚导入的"]
    assert not _can_import(at) and _said(at).strip() == "", "导完那一块要回到没选文件的样子"


@pytest.mark.parametrize("price, shown", [("1480", "%,.2f"), ("1480.125", "%,.3f")])
def test_the_preview_writes_its_numbers_like_the_log_does(tmp_path, price, shown):
    """十二笔里倒数第二笔的金额最长。表格定列宽时量不到那一行，不留宽度的话，截掉的是开头几位。"""
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _choose(_page(root), _csv(*(f"202608{day:02d},600519,贵州茅台,买入,{20000 if day == 13 else 100},{price},5,0"
                                     for day in range(3, 15))))
    inside = {id(e) for e in _walk(_box(at))}
    table, = [e for e in at.get("dataframe") if id(e) in inside]
    assert len(table.value) == 12 and table.value["股数"].iloc[10] == 20000, "前提没成立"
    columns = {name: json.loads(table.proto.columns)[label] for name, label in _iui().journal_ui.LOG_LABELS.items()
               if name in ("shares", "price", "amount", "fee", "tax")}
    assert {name: c["type_config"]["format"] for name, c in columns.items()} == {
        "shares": "localized", "price": shown, "amount": "%,.2f", "fee": "%,.2f", "tax": "%,.2f"}
    assert columns["amount"]["width"] >= 8.4 * len("29,600,000.00") + 16


@pytest.mark.parametrize("name", list(broker_files.ALL))
def test_every_sample_goes_all_the_way_in(tmp_path, name):
    root = _root(tmp_path)
    _journal(root, _buy(symbol="000651", name="格力电器", price=39.0))
    at = _import(_choose(_page(root), broker_files.ALL[name](), "交割单.xls"))
    assert len(store.load_trades(_trades_path(root))) == 1 + len(_log_ids(at)) > 2


def test_the_file_itself_is_never_kept(tmp_path):
    root = _root(tmp_path)
    at = _import(_choose(_page(root), broker_files.tdx(), f"{broker_files.HOLDER}.xls"))
    assert _toasts(at), "前提：导进去了"
    private = [text.encode(code) for text in (broker_files.HOLDER, broker_files.ACCOUNT, broker_files.BALANCE)
               for code in ("utf-8", "gbk")]
    for file in root.rglob("*"):
        if file.is_file() and "app" not in file.relative_to(root).parts:
            assert not any(word in file.read_bytes() for word in private), file
            assert broker_files.HOLDER not in file.name


def test_the_source_is_other_unless_chosen_for_the_whole_batch(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy())
    at = _choose(_page(root), _csv(*BOTH_NEW))
    source = at.selectbox(key=_iui().SOURCE_KEY)
    assert source.value == "other", "记成「自主决策」会混进来源对比里"
    source.set_value("ma_cross")
    _import(at)
    assert list(store.load_trades(path)["source"]) == ["ma_cross"] * 3

    root = _root(tmp_path / "second")
    path = _journal(root, _buy())
    _import(_choose(_page(root), _csv(*BOTH_NEW)))
    assert list(store.load_trades(path)["source"]) == ["ma_cross", "other", "other"]


def test_the_whole_batch_comes_back_out_with_one_restore(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    at = _restore(_import(_choose(_page(root), _csv(*BOTH_NEW))))
    assert not at.exception, at.exception
    assert path.read_bytes() == before
    assert _log_ids(at) == ["T1", "T2"] and not _filter_notes(at)


def test_a_first_import_into_an_empty_ledger_can_be_undone(tmp_path):
    root = _root(tmp_path)
    at = _import(_choose(_page(root), _csv(*BOTH_NEW)))
    assert len(_log_ids(at)) == 2
    assert not _filter_notes(at), "全都是刚导入的，没有筛掉什么，就别说筛选"
    at = _restore(at)
    assert not at.exception, at.exception
    assert store.load_trades(_trades_path(root)).empty


def test_restoring_a_large_batch_lists_a_dozen_and_counts_the_rest(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    rows = [f"202608{day:02d},600519,贵州茅台,买入,100,14{day:02d},5,0" for day in range(3, 23)]
    said = _dialog_text(_ask_restore(_import(_choose(_page(root), _csv(*rows)))))
    assert "这 20 条" in said
    assert said.count("<li>") == 13 and _guide().JOURNAL_IMPORT_MORE.format(n=8) in said, said


def test_long_lists_are_cut_only_when_that_hides_more_than_one(tmp_path):
    _page(_root(tmp_path))
    lines = [f"第 {n} 行" for n in range(1, 10)]
    assert _iui().brief(lines[:7], keep=6) == lines[:7], "只多出一条时，那句「还有几条」和它一样占一行"
    assert _iui().brief(lines[:8], keep=6) == [*lines[:6], "还有 2 条没列出来"]


def test_what_cannot_be_read_or_is_not_a_trade_is_spelled_out(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _choose(_page(root), _csv(
        *BOTH_NEW, "20260807,00700,某某,买入,100,300,5,0", "20260808,00700,某某,卖出,100,310,5,0",
        "20260809,,,银行转证券,0,0,0,0", "20260810,,,银行转证券,0,0,0,0", "20260811,,,利息归本,0,0,0,0"))
    said = _said(at)
    assert "2 条读不懂" in said and "跳过 3 条不是成交的：银行转证券 2、利息归本 1。" in said, said
    assert "第 4、5 行：「00700」不是 A 股的 6 位代码" in said, "同一个原因的合成一行说"
    assert '<div class="qd-notice">' in said, "有读不懂的，要人去看一眼，用警告色"
    assert '<div class="qd-notice qd-notice-plain">' in _said(_choose(at, _csv(*BOTH_NEW))), "都读懂了，只是陈述"


def test_rows_worth_a_second_look_are_listed_with_the_reason(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(symbol="600519", name="贵州茅台", date=date(2026, 8, 5), shares=200.0, price=1480.0))
    _cache(root, "600519", low=1400.0, high=1450.0, day=date(2026, 8, 5))
    said = _said(_choose(_page(root), _csv(*BOTH_NEW)))
    assert _guide().JOURNAL_IMPORT_CAREFUL in said
    assert "2026-08-05 买入 贵州茅台（600519）：账本里这天另有一笔买入：200 股 × 1,480，别记重了；" \
           "成交价 1480 不在当日区间 [1400.00, 1450.00] 内" in said.replace("\xa0", " "), said


def test_nothing_new_means_no_button(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _choose(_page(root), _csv(BOUGHT, SOLD))
    assert "没有要导入的，2 条账本里已经有了。" in _said(at)
    assert not _can_import(at) and not any(s.key == _iui().SOURCE_KEY for s in at.selectbox)


def test_estimated_fees_are_said_to_be_estimates(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    header = HEADER.removesuffix(",佣金,印花税")
    rows = [row.rsplit(",", 2)[0] for row in BOTH_NEW]
    at = _choose(_page(root), _csv(*rows, header=header))
    assert _guide().JOURNAL_IMPORT_ESTIMATED.format(names="佣金和印花税") in _said(at), _said(at)
    assert "估的" not in _said(_choose(at, _csv(*BOTH_NEW))), "文件里写了的就不是估的"


def test_a_column_that_is_not_recognised_can_be_pointed_at(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy())
    at = _choose(_page(root), _csv(*BOTH_NEW, header=HEADER.replace("操作", "做了什么")))
    assert _guide().JOURNAL_IMPORT_MISSING.format(names="「买入还是卖出」") in _said(at)
    assert not _can_import(at)
    pick = [s for s in at.selectbox if s.label == "买入还是卖出"][0]
    assert pick.value is None and pick.options == ["证券名称", "做了什么", "佣金", "印花税"], pick.options

    at = pick.select_index(1).run()
    assert not at.exception, at.exception
    _import(at)
    assert list(store.load_trades(path)["kind"]) == ["buy", "buy", "sell"]


UNDATED = ("成交时间,证券代码,证券名称,操作,成交数量,成交均价",
           "09:40:00,600519,贵州茅台,买入,100,1480", "14:20:00,600519,贵州茅台,卖出,100,1490")


def _open_days(root, *closed: date) -> None:
    days = [date(2026, 8, 1) + timedelta(days=i) for i in range(31)]
    MarketStore(root / "data" / "market").save_calendar(
        days, [d for d in days if d.weekday() < 5 and d not in closed])


@pytest.mark.parametrize("now, day", [
    (datetime(2026, 8, 20, 16, 0), date(2026, 8, 20)),  # 周四收盘后
    (datetime(2026, 8, 20, 8, 0), date(2026, 8, 19)),  # 周四一早，导的是昨天的
    (datetime(2026, 8, 22, 10, 0), date(2026, 8, 21)),  # 周六
])
def test_todays_fills_come_without_a_date_and_get_the_last_open_day(tmp_path, monkeypatch, now, day):
    monkeypatch.setattr(market, "now", lambda: now)
    root = _root(tmp_path)
    path = _journal(root, _buy())
    _open_days(root)
    at = _choose(_page(root), "\n".join(UNDATED).encode())
    assert _guide().JOURNAL_IMPORT_NO_DATE in _said(at)
    asked = [d for d in at.date_input if d.key.startswith("journal_import_day_")]
    assert [d.value for d in asked] == [day]
    _import(at)
    assert [d.date() if isinstance(d, datetime) else d for d in store.load_trades(path)["date"]][1:] == [day, day]


def test_the_day_of_an_undated_file_can_be_changed(tmp_path):
    root = _root(tmp_path)
    at = _choose(_page(root), "\n".join(UNDATED).encode())
    asked = [d for d in at.date_input if d.key.startswith("journal_import_day_")][0]
    assert asked.value <= TODAY
    at = asked.set_value(date(2026, 8, 18)).run()
    assert [row[1] for row in _preview(at)] == ["2026-08-18"] * 2


def test_a_date_column_with_an_odd_name_is_pointed_at_not_replaced_by_one_day(tmp_path):
    root = _root(tmp_path)
    at = _choose(_page(root), _csv(*BOTH_NEW, header=HEADER.replace("成交日期", "哪天")))
    pick = [s for s in at.selectbox if s.label == "成交日期"][0]
    assert pick.options == ["哪天"], "只列里面写着日期的那几列"
    assert not any(d.key.startswith("journal_import_day_") for d in at.date_input)


@pytest.mark.parametrize("content, said", [("只是几行字".encode("gbk"), importer.NO_HEADER),
                                           (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", importer.WRONG_FORMAT)])
def test_a_file_that_cannot_be_read_says_what_to_do_right_there(tmp_path, content, said):
    root = _root(tmp_path)
    at = _choose(_page(root), content)
    assert said in _said(at) and not _can_import(at)


def test_unsaved_edits_in_the_table_hold_the_import_back(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    browser = _Browser(_choose(_page(root), _csv(*BOTH_NEW)))
    browser.edit({1: {"note": "还没保存的备注"}})
    slot = element_slot(browser.at, _iui().SUBMIT_KEY)
    at = browser.rerun(click=_iui().SUBMIT_KEY)
    assert not at.exception, at.exception
    assert path.read_bytes() == before, "表里有没保存的改动时导入，那些改动会跟着没了"
    assert _guide().JOURNAL_IMPORT_UNSAVED.format(n=1) in _said(at)
    assert any("改了 1 行" in note for note in _pending_notes(at)), "没导成，表里的改动要还在"
    assert element_slot(at, _iui().SUBMIT_KEY) == slot, "原因要写在按钮下面，不许把按钮顶走"

    browser.rerun(click=jui.SAVE_KEY)
    at = browser.rerun(click=_iui().SUBMIT_KEY)
    booked = store.load_trades(path)
    assert len(booked) == 4 and booked["note"][1] == "还没保存的备注"
    assert _guide().JOURNAL_IMPORT_UNSAVED.format(n=1) not in _said(at)


def test_a_failed_write_says_so_next_to_the_button_and_keeps_the_file(tmp_path, monkeypatch):
    root = _root(tmp_path)
    path = _journal(root, _buy())
    before = path.read_bytes()
    at = _choose(_page(root), _csv(*BOTH_NEW))

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(importer, "write", full)
    at = _import(at)
    assert "导入失败" in _said(at) and "记录未被修改" in _said(at)
    assert path.read_bytes() == before and _can_import(at), "没导成，文件要还在，好再点一次"
    assert not _toasts(at) and not _filter_notes(at)
    at = at.run()
    assert "导入失败" not in _said(at), "说过一次就够了"


def test_a_batch_booked_in_another_tab_meanwhile_is_not_booked_twice(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy())
    first, second = _choose(_page(root), _csv(*BOTH_NEW)), _choose(_page(root), _csv(*BOTH_NEW))
    _import(first)
    kept = path.read_bytes(), store.backup_path(path).read_bytes()
    at = _import(second)
    assert (path.read_bytes(), store.backup_path(path).read_bytes()) == kept
    assert "没有要导入的，2 条账本里已经有了。" in _said(at)


def test_a_batch_that_turns_out_to_be_booked_at_the_last_moment_is_said_so(tmp_path, monkeypatch):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _choose(_page(root), _csv(*BOTH_NEW))
    monkeypatch.setattr(importer, "write", lambda *args, **kwargs: [])
    at = _import(at)
    assert _toasts(at) == [_guide().JOURNAL_IMPORT_ALREADY] and not _filter_notes(at)


def test_the_page_lands_on_the_log_once_right_after_importing(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _choose(_page(root), _csv(*BOTH_NEW))
    assert _scripts(at) == 0
    titles = [e for e in at.main.get("html") if 'class="qd-section"' in e.proto.body]
    assert len(titles) == 1, "落点认的是页面上第一个小节标题，多一个就会停错地方"
    at = _import(at)
    assert _scripts(at) == 1
    assert _scripts(at.run()) == 0, "留着它，之后每动一下页面都会被拽回来"


def test_filters_set_before_the_import_do_not_hide_what_came_in(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    at = _page(root)
    at.multiselect(key=jui.FILTER_SYMBOL_KEY).set_value(["000333"])
    at = _import(_choose(at.run(), _csv(*BOTH_NEW)))
    assert len(_log_ids(at)) == 2
    assert at.multiselect(key=jui.FILTER_SYMBOL_KEY).value == []


def _just_imported(root) -> AppTest:
    _journal(root, _buy(), _sell())
    at = _import(_choose(_page(root), _csv(*BOTH_NEW)))
    assert _filter_notes(at) == ["筛出 2 / 4 条：刚导入的"], "前提：只列着刚导入的"
    return at


def test_the_just_imported_view_holds_until_it_is_cleared(tmp_path):
    root = _root(tmp_path)
    at = _just_imported(root)
    at.multiselect(key=jui.FILTER_KIND_KEY).set_value(["sell"])
    at = at.run()
    assert _filter_notes(at) == ["筛出 1 / 4 条：刚导入的；类型 卖出"], _filter_notes(at)
    at = at.button(key=jui.FILTER_CLEAR_KEY).click().run()
    assert len(_log_ids(at)) == 4 and not _filter_notes(at)
    assert at.multiselect(key=jui.FILTER_KIND_KEY).value == []


def test_going_to_another_page_ends_the_just_imported_view(tmp_path):
    root = _root(tmp_path)
    at = goto_page(goto_page(_just_imported(root), REPORT_PAGE), PAGE)
    assert not at.exception, at.exception
    assert len(_log_ids(at)) == 4 and not _filter_notes(at)


def _record_by_hand(at: AppTest, shares: float | None) -> AppTest:
    at.text_input(key=jui.SYMBOL_KEY).set_value("000333")
    at.number_input(key=jui.PRICE_KEY).set_value(72.0)
    at.number_input(key=jui.SHARES_KEY).set_value(shares)
    at = at.run()
    return at.button(key=jui.SUBMIT_KEY).click().run()


def test_a_trade_recorded_by_hand_afterwards_is_not_hidden(tmp_path):
    root = _root(tmp_path)
    at = _record_by_hand(_just_imported(root), 100.0)
    assert not at.exception, at.exception
    assert len(store.load_trades(_trades_path(root))) == 5, "前提：记下来了"
    assert len(_log_ids(at)) == 5 and not _filter_notes(at)


def test_a_refused_trade_leaves_the_just_imported_view_alone(tmp_path):
    root = _root(tmp_path)
    at = _record_by_hand(_just_imported(root), None)
    assert len(store.load_trades(_trades_path(root))) == 4, "前提：没填股数，记不下来"
    assert _filter_notes(at) == ["筛出 2 / 4 条：刚导入的"], "换掉表里的行，没保存的改动就没了"


def test_following_a_link_to_one_stock_shows_all_its_trades(tmp_path):
    root = _root(tmp_path)
    at = _just_imported(root)
    at.query_params[jui.WHY_PARAM] = jui.LOOK_UP
    at.query_params[jui.SYMBOL_PARAM] = "000333"
    at = at.run()
    assert not at.exception, at.exception
    assert _log_ids(at) == ["T1", "T2"], _filter_notes(at)


def test_the_import_button_is_on_the_right_after_the_source(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy())
    at = _choose(_page(root), _csv(*BOTH_NEW))
    assert sits_on_the_right(at, _iui().SUBMIT_KEY)
    assert "column" not in [getattr(e, "type", "") for e in element_path(at, _iui().SUBMIT_KEY)], \
        "放进分栏里，窗口窄的时候两位数的「导入 12 条」会被切掉"
    order = _page_order(at)
    assert order.index(_iui().SOURCE_KEY) < order.index(_iui().SUBMIT_KEY)


def test_deleting_one_of_them_keeps_the_rest_in_view(tmp_path):
    root = _root(tmp_path)
    browser = _Browser(_just_imported(root))
    browser.rerun(delete=0)
    assert "贵州茅台" in _dialog_text(browser.at)
    at = browser.rerun(click=jui.DELETE_OK_KEY)
    assert not at.exception and _dialog(at) is None
    assert _filter_notes(at) == ["筛出 1 / 3 条：刚导入的"], _filter_notes(at)


def test_cancelling_the_restore_keeps_the_batch(tmp_path):
    root = _root(tmp_path)
    at = _answer(_ask_restore(_just_imported(root)), False, keys=(jui.RESTORE_OK_KEY, jui.RESTORE_CANCEL_KEY))
    assert len(store.load_trades(_trades_path(root))) == 4
    assert _filter_notes(at) == ["筛出 2 / 4 条：刚导入的"]
