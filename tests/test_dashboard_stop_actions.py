"""止损提醒上的“知道了”和“改止损”。"""
from pathlib import Path

import pytest
from streamlit.proto.WidgetStates_pb2 import WidgetStates
from streamlit.testing.v1 import AppTest
from streamlit.util import calc_hash

from quant.journal import stop_seen, store
from tests.conftest import PAGE_URL_PATHS, app_module, click_row_button
from tests.test_dashboard_journal import _dialog, _dialog_errors, _dialog_text, _dismiss, _flashes, _toasts, jui
from tests.test_dashboard_stops import (CMB, HOME, MIDEA, MOUTAI, REPORT, SIGNALS, _below, _buttons, _notices, _open,
                                        _prices, _table, _today, _trade, _weekday, root)

__all__ = ["root"]

PRICE_KEY, SAVE_KEY = "stop_change_price", "stop_change_save"
SEEN_KEY, CHANGE_KEY = "stop_seen_000333", "stop_change_000333"


def _click(at: AppTest, key: str) -> AppTest:
    at = at.button(key=key).click().run()
    assert not at.exception, at.exception
    return at


def _save(at: AppTest, stop: float | None) -> AppTest:
    at.number_input(key=PRICE_KEY).set_value(stop)
    return _click(at, SAVE_KEY)


def _switch(at: AppTest, title: str) -> AppTest:
    """浏览器换页时不带上一页控件的值；conftest 的 goto_page 会带着。"""
    at._page_hash = calc_hash(PAGE_URL_PATHS[title])
    at = at._run(widget_state=WidgetStates())
    assert not at.exception, at.exception
    return at


def _ledger(root: Path) -> Path:
    return root / store.TRADES_PATH


def _stops(root: Path) -> list[float]:
    return store.load_trades(_ledger(root))["stop_plan"].tolist()


def _two_lots(root: Path) -> None:
    """两次买入，第二次之后除过权：第一笔除过两次，第二笔除过一次。"""
    _trade(root, MIDEA, _weekday(4), stop_plan=80.0, price=88.0)
    _trade(root, MIDEA, _weekday(2), stop_plan=78.0, price=86.0, shares=200.0)
    _prices(root, MIDEA, 88.0, 87.0, 86.0, 82.0, 81.5, factors=(1.0, 1.013, 1.013, 1.0574, 1.0574))


# 知道了

@pytest.mark.parametrize("page", [HOME, SIGNALS, REPORT])
def test_got_it_quiets_every_page_while_the_table_still_shows_the_breach(root, page):
    _below(root)
    before = _ledger(root).read_bytes()
    at = _click(_open(root, page), SEEN_KEY)
    assert _notices(at) == [] and _toasts(at) == ["美的集团（000333）先不提醒了，情况有变时再说。"]
    for other in (HOME, SIGNALS, REPORT):
        assert _notices(_open(root, other)) == [], other
    assert _table(_open(root, REPORT)).loc["000333", "离止损%"] == pytest.approx((1 - 73 / 71.5) * 100)
    assert _ledger(root).read_bytes() == before and not store.backup_path(_ledger(root)).exists()


def test_got_it_only_quiets_the_one_it_was_pressed_for(root):
    _below(root)
    _trade(root, MOUTAI, _weekday(1), stop_plan=1400.0, price=1450.0)
    _prices(root, MOUTAI, 1450.0, 1388.0)
    at = _click(_open(root), SEEN_KEY)
    [notice] = _notices(at)
    assert "贵州茅台" in notice and 'class="qd-help-tip"' in notice, notice


AGAIN = {
    "改了止损价": lambda root: store.save_trades(
        store.load_trades(_ledger(root)).assign(stop_plan=72.0), _ledger(root)),
    "又买了": lambda root: _trade(root, MIDEA, _weekday(0), price=71.5),
    "收回去又跌破": lambda root: _prices(root, MIDEA, 75.0, 74.0, 71.0),
}


@pytest.mark.parametrize("change", list(AGAIN))
def test_it_is_said_again_once_something_changed(root, change):
    _below(root)
    _click(_open(root), SEEN_KEY)
    assert _notices(_open(root)) == []
    AGAIN[change](root)
    [notice] = _notices(_open(root))
    assert "美的集团（000333）跌破了计划止损价" in notice, notice


def test_a_got_it_that_cannot_be_saved_says_so_and_keeps_reminding(root, monkeypatch):
    _below(root)
    at = _open(root)

    def refuse(*_args):
        raise PermissionError("没有权限")

    monkeypatch.setattr(stop_seen, "remember", refuse)
    at = _click(at, SEEN_KEY)
    assert len(_notices(at)) == 1 and _toasts(at) == []
    [said] = [e.value for e in at.error]
    assert "没能记住“知道了”" in said and "没有权限" in said and "还会出现" in said, said


# 改止损

@pytest.mark.parametrize("page", [HOME, SIGNALS, REPORT])
def test_one_box_changes_the_stop_right_where_the_reminder_is(root, page):
    _below(root)
    before = _ledger(root).read_bytes()
    at = _click(_open(root, page), CHANGE_KEY)
    assert _dialog(at).proto.dialog.title == "改止损价：美的集团（000333）"
    facts = _dialog_text(at)
    assert ">71.50（" in facts and "日收盘）<" in facts and ">73.00<" in facts, facts
    assert at.number_input(key=PRICE_KEY).value == 73.0, "现在的止损价要先填好"

    at = _save(at, 70.0)
    assert _dialog(at) is None and _notices(at) == []
    assert _toasts(at) == ["美的集团（000333）的止损价改成 70.00 了，最新价再跌 2.10% 就到。"
                           "改错了，到“记账”页点“恢复上一版”换回。"]
    assert _stops(root) == [70.0]
    assert store.backup_path(_ledger(root)).read_bytes() == before, "上一版没留着，换不回来"


def test_the_stop_cell_in_the_table_opens_the_same_box(root):
    """最该看的排前面，和记账的先后不同：行号要对上表，不是对上账本。"""
    _trade(root, CMB, _weekday(3), price=42.0)
    _trade(root, MOUTAI, _weekday(3), price=1450.0, stop_plan=1200.0)
    _trade(root, MIDEA, _weekday(3), stop_plan=73.0)
    _prices(root, CMB, 42.0, 41.0)
    _prices(root, MOUTAI, 1450.0, 1500.0)
    _prices(root, MIDEA, 75.0, 74.0)
    at = _open(root, REPORT)
    names = _table(at)["名称"].tolist()
    assert names == ["美的集团", "贵州茅台", "招商银行"]
    for row, (label, now) in enumerate((("73.00", 73.0), ("1,200.00", 1200.0), ("没填", None))):
        assert _table(at)["计划止损"].iloc[row] == label
        at = click_row_button(at, "计划止损", row, label)
        assert not at.exception, at.exception
        assert names[row] in _dialog(at).proto.dialog.title
        assert at.number_input(key=PRICE_KEY).value == now
        at = _dismiss(at)


@pytest.mark.parametrize("typed", [None, 0.0])
def test_clearing_the_box_takes_the_stop_off(root, typed):
    _below(root)
    at = _save(_click(_open(root, REPORT), CHANGE_KEY), typed)
    assert _dialog(at) is None and _notices(at) == []
    assert _toasts(at) == ["美的集团（000333）不设止损价了，跌多少都不再提醒。改错了，到“记账”页点“恢复上一版”换回。"]
    assert store.load_trades(_ledger(root))["stop_plan"].isna().all()
    row = _table(at).loc["000333"]
    assert row["计划止损"] == "没填" and row[["离止损%"]].isna().all()


@pytest.mark.parametrize("stop", [79.99, 80.01, 71.23, 0.01])
def test_after_an_ex_rights_day_the_table_shows_exactly_what_was_typed(root, stop):
    _two_lots(root)
    at = click_row_button(_open(root, REPORT), "计划止损", 0, "75.66")
    assert at.number_input(key=PRICE_KEY).label == "新的止损价（没卖完的 2 笔买入都改成它）"
    assert at.number_input(key=PRICE_KEY).value == 75.66, "要填现在价位的，不是买入那天记的 80"
    at = _save(at, stop)
    assert _table(at).loc["000333", "计划止损"] == f"{stop:.2f}"
    bought_at = (1.0, 1.013)
    assert [round(plan * factor / 1.0574, 2) for plan, factor in zip(_stops(root), bought_at)] == [stop, stop]


def test_a_purchase_already_sold_keeps_the_stop_it_had(root):
    _trade(root, MIDEA, _weekday(4), stop_plan=66.0)
    _trade(root, MIDEA, _weekday(3), kind="sell", price=76.0)
    _below(root)
    at = _save(_click(_open(root), CHANGE_KEY), 70.0)
    assert not at.exception, at.exception
    first, sold, held = _stops(root)
    assert (first, held) == (66.0, 70.0) and sold != sold


def test_saving_the_same_stop_leaves_the_file_and_the_backup_alone(root):
    _below(root)
    before = _ledger(root).read_bytes()
    at = _click(_click(_open(root), CHANGE_KEY), SAVE_KEY)
    assert _dialog(at) is None and _toasts(at) == ["止损价没有变。"]
    assert _ledger(root).read_bytes() == before
    assert not store.backup_path(_ledger(root)).exists(), "没改也写了一遍，会把真正的上一版顶掉"


def test_a_stop_above_the_price_is_kept_but_called_a_breach(root):
    _below(root)
    at = _save(_click(_open(root), CHANGE_KEY), 72.0)
    assert "它比最新价还高，按跌破算" in _toasts(at)[0], _toasts(at)
    [notice] = _notices(at)
    assert "止损价 72.00" in notice, notice


def test_a_save_that_fails_says_why_inside_the_box_and_keeps_the_number(root, monkeypatch):
    _below(root)
    before = _ledger(root).read_bytes()
    at = _click(_open(root), CHANGE_KEY)

    def refuse(*_args):
        raise PermissionError("没有权限")

    monkeypatch.setattr(store, "save_trades", refuse)
    at = _save(at, 70.0)
    assert "止损价没有改" in _dialog_errors(at) and "没有权限" in _dialog_errors(at)
    assert at.number_input(key=PRICE_KEY).value == 70.0 and _toasts(at) == []
    assert _ledger(root).read_bytes() == before


def test_a_holding_that_is_gone_by_the_time_of_saving_is_refused(root, monkeypatch):
    _below(root)
    _trade(root, MIDEA, _weekday(0), kind="sell", price=71.5)
    before = _ledger(root).read_bytes()
    said = _flashes(monkeypatch)
    assert jui.change_stop("000333", 70.0, path=_ledger(root), cache_dir=root / "data" / "cache") is False
    assert [level for level, _ in said] == ["error"] and "已经没有这只票的持仓" in said[0][1], said
    assert _ledger(root).read_bytes() == before


def test_a_box_closed_without_saving_stays_closed_and_forgets_the_number(root):
    _below(root)
    before = _ledger(root).read_bytes()
    at = _click(_open(root), CHANGE_KEY)
    at.number_input(key=PRICE_KEY).set_value(70.0)
    at = _dismiss(at)
    assert _dialog(at) is None and _dialog(at.run()) is None
    assert _ledger(root).read_bytes() == before
    assert at.button(key=CHANGE_KEY).click().run().number_input(key=PRICE_KEY).value == 73.0


def test_the_box_stays_open_when_something_else_reruns_the_page(root):
    """填了还没保存的数在浏览器那边，输入框的编号不变就还在。"""
    _below(root)
    at = _click(_open(root), CHANGE_KEY)
    box = at.number_input(key=PRICE_KEY).id
    at = at.run()
    assert _dialog(at) is not None and at.number_input(key=PRICE_KEY).id == box


def test_an_unanswered_box_does_not_follow_to_another_page(root):
    _below(root)
    at = _click(_open(root), CHANGE_KEY)
    assert _dialog(at) is not None
    at = _switch(at, REPORT)
    assert _notices(at) and _dialog(at) is None
    assert _dialog(_switch(at, HOME)) is None


def test_a_box_does_not_come_back_by_itself_after_a_run_that_could_not_show_it(root):
    _below(root)
    good = _ledger(root).read_bytes()
    at = _click(_open(root, REPORT), CHANGE_KEY)
    _ledger(root).write_text("这不是一份交易记录\n", encoding="utf-8")
    at = at.run()
    assert at.error and _dialog(at) is None, "前提：这一轮账本读不出来"
    _ledger(root).write_bytes(good)
    at = at.run()
    assert _notices(at) and _dialog(at) is None


def test_the_reminder_and_its_help_do_not_send_anyone_to_the_ledger_to_change_a_stop(root):
    _below(root)
    [notice] = _notices(_open(root))
    guide = app_module("guide")
    tip = notice.split('class="qd-help-tip">', 1)[1]
    assert tip.startswith(f"<p>{guide.STOP_BREACH_HELP.replace('**收盘价**', '<b>收盘价</b>')}</p>"), tip
    for button in (guide.STOP_SEEN, guide.STOP_CHANGE, "去记账"):
        assert button not in tip, f"按钮就摆在这一行右边，“？”里不用再逐个讲一遍：{button}"
    assert "历史记录里把它改掉" not in notice, notice
    assert _today() is not None and _buttons(_open(root)) == [SEEN_KEY, CHANGE_KEY]
