import json
import os
from datetime import date, datetime, time

import pytest

from quant.watch import ALERTS_DIR, STATE_DIR, alerts
from quant.watch import state as day_state
from quant.watch.alerts import Alert, Center

DAY = date(2026, 12, 30)
AT = datetime(2026, 12, 30, 10, 32, 9)


def _center(tmp_path, said=None):
    state = day_state.load(tmp_path, DAY)
    return Center(tmp_path, state, None if said is None else said.append), state


def _log(tmp_path) -> list[str]:
    return (tmp_path / ALERTS_DIR / "2026-12-30.log").read_text(encoding="utf-8").splitlines()


def test_each_alert_is_one_line_with_time_kind_and_text(tmp_path):
    said = []
    center, _ = _center(tmp_path, said)
    kept = center.send([Alert(alerts.TOUCH, "美的集团 000333 现价 74.70。"),
                        Alert(alerts.LOST, "10:31:05 起取不到行情。")], AT)
    assert len(kept) == 2
    assert _log(tmp_path) == ["10:32:09 触及止损 美的集团 000333 现价 74.70。",
                              "10:32:09 盯盘中断 10:31:05 起取不到行情。"]
    assert said == _log(tmp_path)


def test_line_breaks_inside_a_text_cannot_split_the_line(tmp_path):
    center, _ = _center(tmp_path)
    center.send([Alert(alerts.OPEN, "第一句。\n第二句。")], AT)
    assert _log(tmp_path) == ["10:32:09 开盘前 第一句。 第二句。"]


def test_the_same_thing_is_recorded_once_a_day_even_after_a_restart(tmp_path):
    center, state = _center(tmp_path)
    assert center.send([Alert(alerts.TOUCH, "一", key="touch:000333")], AT)
    assert center.send([Alert(alerts.TOUCH, "二", key="touch:000333")], AT) == []
    day_state.save(tmp_path, state)
    again, _ = _center(tmp_path)
    assert again.send([Alert(alerts.TOUCH, "三", key="touch:000333")], AT) == []
    assert again.send([Alert(alerts.TOUCH, "四", key="touch:600519")], AT)
    assert [row.split(" ", 2)[2] for row in _log(tmp_path)] == ["一", "四"]


def test_alerts_without_a_key_are_never_merged(tmp_path):
    center, _ = _center(tmp_path)
    center.send([Alert(alerts.TAIL, "甲"), Alert(alerts.TAIL, "甲")], AT)
    assert len(_log(tmp_path)) == 2


def test_outages_stop_being_listed_one_by_one_after_the_daily_limit(tmp_path):
    center, state = _center(tmp_path)
    for i in range(8):
        center.send([Alert(alerts.LOST, f"第 {i + 1} 次")], AT)
        center.send([Alert(alerts.BACK, f"恢复 {i + 1}")], AT)
    rows = [row.split(" ", 1)[1] for row in _log(tmp_path)]
    assert rows.count("盯盘中断 今天已经断了 5 次，之后的中断和恢复不再一条条记，收盘确认里报总数。") == 1
    assert [r for r in rows if r.startswith("盯盘恢复")] == [f"盯盘恢复 恢复 {i}" for i in range(1, 6)]
    assert [r for r in rows if r.startswith("盯盘中断 第")] == [f"盯盘中断 第 {i} 次" for i in range(1, 6)]
    assert state.counts == {alerts.LOST: 8, alerts.BACK: 8}


def test_other_kinds_have_no_limit(tmp_path):
    center, _ = _center(tmp_path)
    for i in range(30):
        center.send([Alert(alerts.TOUCH, "碰到", key=f"touch:{i}")], AT)
    assert len(_log(tmp_path)) == 30


def test_nothing_new_writes_nothing(tmp_path):
    center, _ = _center(tmp_path)
    assert center.send([], AT) == []
    assert not (tmp_path / ALERTS_DIR).exists()


def test_reading_the_log_back_skips_lines_that_are_not_alerts(tmp_path):
    center, _ = _center(tmp_path)
    center.send([Alert(alerts.TAIL, "按现价收盘，信号池今天没有新信号。")], AT)
    path = alerts.log_path(tmp_path, DAY)
    path.write_text(path.read_text(encoding="utf-8") + "\n乱写的一行\n25:99:00 x y\n", encoding="utf-8")
    assert alerts.read(tmp_path, DAY) == [
        alerts.Entry(time(10, 32, 9), "尾盘预判", "按现价收盘，信号池今天没有新信号。")]
    assert alerts.read(tmp_path, date(2026, 12, 29)) == []


def test_a_line_still_being_written_is_left_for_the_next_read(tmp_path):
    center, _ = _center(tmp_path)
    center.send([Alert(alerts.OPEN, "今天没有持仓。")], AT)
    path = alerts.log_path(tmp_path, DAY)
    whole = path.read_bytes()
    path.write_bytes(whole + "10:40:11 触及止损 美的集团".encode()[:-1])
    assert [entry.text for entry in alerts.read(tmp_path, DAY)] == ["今天没有持仓。"]
    path.write_bytes(whole + "10:40:11 触及止损 美的集团".encode()[:-1] + b" 000333\n")
    assert [entry.label for entry in alerts.read(tmp_path, DAY)] == ["开盘前", "触及止损"]


def test_a_window_that_cannot_be_printed_to_does_not_lose_or_repeat_the_line(tmp_path):
    def gone(row):
        raise BrokenPipeError

    state = day_state.load(tmp_path, DAY)
    kept = Center(tmp_path, state, gone).send([Alert(alerts.TOUCH, "一", key="touch:000333")], AT)
    assert len(kept) == 1 and len(_log(tmp_path)) == 1 and state.sent == ["touch:000333"]


def test_every_kind_has_a_label_and_labels_have_no_spaces():
    kinds = (alerts.OPEN, alerts.TOUCH, alerts.LOST, alerts.BACK, alerts.TAIL, alerts.CLOSE)
    assert set(alerts.LABELS) == set(kinds)
    assert all(" " not in label for label in alerts.LABELS.values())


def test_state_from_another_day_or_a_broken_file_starts_the_day_afresh(tmp_path):
    state = day_state.load(tmp_path, DAY)
    state.sent.append("open")
    state.rounds = 7
    day_state.save(tmp_path, state)
    assert day_state.load(tmp_path, DAY).sent == ["open"]
    assert day_state.peek(tmp_path).rounds == 7
    assert day_state.load(tmp_path, date(2026, 12, 31)) == day_state.DayState(day="2026-12-31")
    day_state.path(tmp_path).write_text("{", encoding="utf-8")
    assert day_state.load(tmp_path, DAY) == day_state.DayState(day="2026-12-30")
    assert day_state.peek(tmp_path) is None
    day_state.path(tmp_path).write_text(json.dumps({"day": "2026-12-30", "gone": 1}), encoding="utf-8")
    assert day_state.load(tmp_path, DAY) == day_state.DayState(day="2026-12-30")


@pytest.mark.parametrize("text", [
    "[]", "null", '"x"', "7", '{"day": 5}', '{"day": "2026-12-30", "sent": null}',
    '{"day": "2026-12-30", "sent": [1]}', '{"day": "2026-12-30", "done": "close"}',
    '{"day": "2026-12-30", "counts": []}', '{"day": "2026-12-30", "counts": {"lost": "2"}}',
    '{"day": "2026-12-30", "calls": [1]}', '{"day": "2026-12-30", "alive": 5}',
    '{"day": "2026-12-30", "lost_seconds": "3"}', '{"day": "2026-12-30", "lost_seconds": NaN}',
    '{"day": "2026-12-30", "predicted": 1}', '{"day": "2026-12-30", "rounds": 1.5}'])
def test_a_state_file_that_is_not_what_the_program_writes_starts_the_day_afresh(tmp_path, text):
    day_state.path(tmp_path).parent.mkdir(parents=True)
    day_state.path(tmp_path).write_text(text, encoding="utf-8")
    assert day_state.peek(tmp_path) is None
    assert day_state.load(tmp_path, DAY) == day_state.DayState(day="2026-12-30")


def test_state_is_written_whole_or_not_at_all(tmp_path, monkeypatch):
    state = day_state.load(tmp_path, DAY)
    day_state.save(tmp_path, state)
    assert [p.name for p in (tmp_path / STATE_DIR).iterdir()] == [day_state.FILE]
    assert day_state.moment("2026-12-30T10:32:09") == AT and day_state.moment("") is None

    def refuse(src, dst):
        raise PermissionError

    monkeypatch.setattr(os, "replace", refuse)
    state.rounds = 9
    with pytest.raises(PermissionError):
        day_state.save(tmp_path, state)
    assert [p.name for p in (tmp_path / STATE_DIR).iterdir()] == [day_state.FILE]
    assert day_state.peek(tmp_path).rounds == 0
