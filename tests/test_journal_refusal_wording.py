import re

import pandas as pd
import pytest

from quant.journal import schema, store
from tests.test_dashboard_journal import (REFERENCE, TODAY, _Browser, _buy, _delete, _dialog_errors,
                                          _fill_entry, _journal, _page, _pending_notes, _record,
                                          _root, _sell, _three_trades, _toasts, jui)


def _assert_no_program_words(said: str) -> None:
    assert said, "前提：有那句拒绝"
    for word in ("nan", "none", "nat"):
        assert not re.search(rf"(?<![a-z]){word}(?![a-z])", said, re.IGNORECASE), \
            f"拒绝的话里冒出了 {word!r}: {said}"
    for key in schema.KINDS:
        assert key not in said, f"拒绝的话里冒出了存进文件的键 {key!r}: {said}"


def _page_errors(at) -> str:
    return "".join(str(e.value) for e in at.error)


def test_clearing_a_kind_and_saving_is_refused_in_the_pages_own_words(tmp_path):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    browser = _Browser(_page(root))
    at = browser.edit({0: {"kind": None}})
    assert not at.exception, at.exception
    assert any("改了 1 行" in note for note in _pending_notes(at)), "清空类型是一处改动"
    at = browser.rerun(click=jui.SAVE_KEY)
    assert not at.exception, f"清空类型后保存不该崩页: {at.exception}"
    assert path.read_bytes() == before, "没有类型的行竟然落盘了"
    said = _page_errors(at)
    assert "没有保存" in said and "类型" in said, said
    assert "T1（2026-08-03 000333）：" in said, said
    _assert_no_program_words(said)
    for name in jui.KIND_LABELS.values():
        assert name in said, f"没告诉他可以选「{name}」: {said}"


def test_a_cleared_kind_stops_the_delete_in_the_pages_own_words(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    before = path.read_bytes()
    at = _delete(_page(root), 2, edits={0: {"kind": None}})
    assert not at.exception, at.exception
    assert path.read_bytes() == before, "没有类型的行竟然落盘了，或者那一条竟然被删了"
    said = _dialog_errors(at)
    assert "没有删除" in said and "T1" in said and "类型" in said, said
    _assert_no_program_words(said)


def test_a_refused_row_is_not_introduced_as_none(tmp_path):
    root = _root(tmp_path)
    _journal(root, _buy(), _sell())
    browser = _Browser(_page(root))
    browser.edit({0: {"date": None}})
    at = browser.rerun(click=jui.SAVE_KEY)
    said = _page_errors(at)
    assert "T1（000333）：" in said and "成交日期" in said, said
    _assert_no_program_words(said)


@pytest.mark.parametrize("cells, intro", [
    ({}, "T1（2026-08-03 000333）："),
    ({"date": pd.NaT}, "T1（000333）："),
    ({"symbol": float("nan")}, "T1（2026-08-03）："),
    ({"symbol": "   "}, "T1（2026-08-03）："),
    ({"symbol": " 000333 "}, "T1（2026-08-03 000333）："),
    ({"date": None, "symbol": None}, "T1："),
], ids=["都在", "日期空着", "代码是清空的格子", "代码只有空白", "代码两头带空白", "都空着"])
def test_a_refused_row_is_named_by_whatever_it_still_has(cells, intro):
    row = {**_record(shares=None), "trade_id": "T1", **cells}
    lines = jui.blocking_rows(pd.DataFrame([row]).astype(object), today=TODAY)
    assert len(lines) == 1 and lines[0].startswith(intro), lines
    _assert_no_program_words(lines[0])


# st.data_editor 里清空一格有两种结果：按删除键交回空值（NaN），把字删光交回空串。
@pytest.mark.parametrize("cleared", [None, ""], ids=["按删除键清空", "把字删光"])
def test_clearing_a_code_and_saving_is_refused_and_nothing_is_written(tmp_path, cleared):
    root = _root(tmp_path)
    path = _journal(root, _buy(), _sell())
    before = path.read_bytes()
    browser = _Browser(_page(root))
    at = browser.edit({0: {"symbol": cleared}})
    assert any("改了 1 行" in note for note in _pending_notes(at)), "清空代码是一处改动"
    at = browser.rerun(click=jui.SAVE_KEY)
    assert not at.exception, at.exception
    assert path.read_bytes() == before, "代码是空的一行竟然落盘了"
    assert not store.backup_path(path).exists(), "没存成，却换了一份上一版"
    assert not any("已保存" in t for t in _toasts(at)), _toasts(at)
    said = _page_errors(at)
    assert "没有保存" in said and "T1（2026-08-03）：" in said and "缺少标的代码" in said, said
    _assert_no_program_words(said)


def test_a_cleared_code_stops_the_delete_too(tmp_path):
    root = _root(tmp_path)
    path = _three_trades(root)
    before = path.read_bytes()
    at = _delete(_page(root), 2, edits={0: {"symbol": None}})
    assert not at.exception, at.exception
    assert path.read_bytes() == before, "代码是空的一行竟然落盘了，或者那一条竟然被删了"
    said = _dialog_errors(at)
    assert "没有删除" in said and "T1" in said and "缺少标的代码" in said, said
    _assert_no_program_words(said)


def test_a_million_share_odd_lot_is_written_out_in_full(tmp_path):
    root = _root(tmp_path)
    at = _fill_entry(_page(root), shares=1000050.0, price=1.234)
    at = at.button(key=jui.SUBMIT_KEY).click().run()
    assert not at.exception, at.exception
    said = " ".join(str(w.value) for w in at.warning)
    assert "买入 1,000,050 股不是 100 股的整数倍" in said, said
    assert "e+" not in said, said


def test_a_short_code_is_quoted_the_way_the_page_quotes_things(tmp_path):
    root = _root(tmp_path)
    at = _fill_entry(_page(root), symbol="333", shares=100.0, price=7.1)
    at = at.button(key=jui.SUBMIT_KEY).click().run()
    assert not at.exception, at.exception
    said = " ".join(str(w.value) for w in at.warning)
    assert "代码「333」不是 6 位数字" in said, said
    assert "'" not in said, said


def test_the_reference_quotes_the_missing_kind_refusal_as_the_page_says_it():
    [issue] = [i for i in schema.validate_trade(_buy(kind=float("nan")), today=TODAY)
               if i.field == "kind"]
    assert f"「{issue.message}」" in REFERENCE, issue.message
