import contextlib
import os
import threading
from dataclasses import asdict, replace
from datetime import date, datetime, time

import pytest

from quant import filelock
from quant.data.cache import BarCache
from quant.journal import store
from quant.market.session import Calendar
from quant.market.store import MarketStore
from quant.watch import alerts, feed, hold, loop, tail, touch, watchlist
from quant.watch import state as day_state
from quant.watch.tail import Call
from tests.watch_kit import (CALENDAR, PREV, TODAY, WEEKDAYS, Clock, FakeFetcher, bars, buy,
                             make_root, quote, save_bars)

FLAT = [10, 10, 10, 10, 10, 10]
HELD = [10, 10, 10, 11, 11, 11]
DOWN = "ConnectionError"


def start(root, at, fetcher=None, **kw):
    clock = Clock(at)
    fetcher = fetcher or FakeFetcher()
    kw.setdefault("calendar", CALENDAR)
    kw.setdefault("background", False)
    return loop.Watcher(root, TODAY, fetcher=fetcher, clock=clock, **kw), clock, fetcher


def turn(watcher, clock, times=1):
    wait = None
    for _ in range(times):
        wait = watcher.step()
        if wait is None:
            break
        clock.tick(wait)
    return wait


def until(watcher, clock, at):
    """一圈一圈转，转到钟走过 at，或者今天不用再转了。"""
    stop = datetime.combine(clock.now.date(), time.fromisoformat(at))
    while clock.now <= stop:
        wait = watcher.step()
        if wait is None:
            return
        clock.tick(wait)


def lines(root, label=None, day=TODAY):
    return [e.text for e in alerts.read(root, day) if label is None or e.label == label]


def labels(root, day=TODAY):
    return [e.label for e in alerts.read(root, day)]


def pooled(tmp_path, closes=None, pool=("000333",)):
    root = make_root(tmp_path, pool)
    for symbol in pool:
        save_bars(root, symbol, bars((closes or {}).get(symbol, FLAT)))
    return root


@contextlib.contextmanager
def unwritable(root):
    """提醒日志的位置上换成一个文件夹：这期间一行也写不进去。"""
    log = alerts.log_path(root, TODAY)
    kept = log.read_bytes() if log.exists() else None
    if kept is not None:
        log.unlink()
    log.mkdir(parents=True)
    try:
        yield
    finally:
        log.rmdir()
        if kept is not None:
            log.write_bytes(kept)


@pytest.mark.parametrize("since, till, seconds", [
    ("10:00:00", "10:02:00", 120),
    ("11:20:00", "13:10:00", 1200),
    ("11:35:00", "12:50:00", 0),
    ("09:00:00", "09:26:00", 60),
    ("14:59:00", "15:30:00", 60),
])
def test_only_time_inside_the_sessions_counts_as_trading_time(since, till, seconds):
    a = datetime.combine(TODAY, time.fromisoformat(since))
    b = datetime.combine(TODAY, time.fromisoformat(till))
    assert loop.trading_seconds(a, b) == seconds


def test_time_from_an_earlier_day_does_not_count():
    assert loop.trading_seconds(datetime(2026, 12, 29, 14, 0), datetime(2026, 12, 30, 9, 26)) == 60


def test_the_previous_trading_day_comes_from_the_calendar_and_is_guessed_without_one():
    after_holiday = Calendar(date(2026, 1, 1), date(2026, 12, 31), WEEKDAYS - {PREV})
    assert loop.previous_day(TODAY, CALENDAR) == PREV
    assert loop.previous_day(TODAY, after_holiday) == date(2026, 12, 28)
    assert loop.previous_day(date(2026, 12, 28), None) == date(2026, 12, 25)
    assert loop.previous_day(date(2027, 1, 4), CALENDAR) == date(2027, 1, 1)


def test_the_first_line_of_the_day_is_written_at_926_and_says_what_is_watched(tmp_path):
    root = pooled(tmp_path, pool=("000333", "600519"))
    save_bars(root, "600036", bars(FLAT))
    buy(root, "000333", 10.0, stop=9.5)
    buy(root, "600036", 10.0)
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.quotes = {s: quote(s, 10.0, 10.0) for s in ("000333", "600519", "600036")}
    assert turn(watcher, clock) == loop.POLL_S
    assert labels(root) == []
    turn(watcher, clock)
    [entry] = alerts.read(root, TODAY)
    assert (entry.at, entry.label) == (time(9, 26), "开盘前")
    assert entry.text == "今天盯持仓 2 只（1 只设了止损价）、信号池 2 只。行情正常。本地行情到 12 月 29 日。"
    assert fetcher.asked[-1] == ("000333", "600036", "600519")
    turn(watcher, clock, 5)
    assert labels(root) == ["开盘前"]


def test_with_nothing_held_and_no_stops_the_first_line_says_so(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.quotes = {"000333": quote("000333", 10.0, 10.0)}
    turn(watcher, clock, 2)
    assert lines(root) == ["今天没有持仓，信号池 1 只。行情正常。本地行情到 12 月 29 日。"]

    other = pooled(tmp_path / "other")
    buy(other, "600519", 10.0)
    watcher, clock, fetcher = start(other, "09:25:57")
    fetcher.quotes = {s: quote(s, 10.0, 10.0) for s in ("000333", "600519")}
    turn(watcher, clock, 2)
    assert lines(other)[0].startswith("今天盯持仓 1 只（都没设止损价）、信号池 1 只。")


def test_started_late_the_first_line_says_when(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 10.0, 10.0)}
    turn(watcher, clock)
    [entry] = alerts.read(root, TODAY)
    assert entry.at == time(10, 0)
    assert entry.text == "今天没有持仓，信号池 1 只。行情正常。本地行情到 12 月 29 日。10:00 才启动。"


def test_a_restart_does_not_write_the_first_line_again_or_call_itself_late(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:57")
    turn(watcher, clock, 2)
    again = loop.Watcher(root, TODAY, fetcher=fetcher, clock=clock, calendar=CALENDAR, background=False)
    turn(again, clock, 3)
    assert labels(root) == ["开盘前"]


def test_restarted_before_the_first_line_the_gap_explains_the_delay_and_the_start_time_stays(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:20:00")
    turn(watcher, clock)
    late = Clock("09:40:00")
    again = loop.Watcher(root, TODAY, fetcher=fetcher, clock=late, calendar=CALENDAR, background=False)
    turn(again, late)
    assert labels(root) == ["盯盘中断", "盯盘恢复", "开盘前"]
    assert lines(root, "盯盘恢复") == ["断了 15 分。"] and "才启动" not in lines(root, "开盘前")[0]
    assert day_state.peek(root).started == "2026-12-30T09:20:00"


def test_the_first_line_waits_up_to_a_minute_for_quotes_then_says_there_are_none(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "09:26:57")
    assert labels(root) == []
    turn(watcher, clock)
    assert labels(root) == ["盯盘中断", "开盘前"]
    assert lines(root, "盯盘中断") == [f"09:25:57 起取不到行情：腾讯 {DOWN}；新浪 {DOWN}。"]
    assert lines(root, "开盘前") == ["今天没有持仓，信号池 1 只。行情取不到。本地行情到 12 月 29 日。"]


def test_the_first_line_comes_as_soon_as_quotes_do(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "09:26:12")
    fetcher.down = {feed.SINA: DOWN}
    turn(watcher, clock)
    [entry] = alerts.read(root, TODAY)
    assert entry.at == time(9, 26, 15)
    assert "行情只有腾讯一家，新浪取不到。" in entry.text


def test_started_late_without_quotes_the_first_line_still_waits_for_them(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    turn(watcher, clock, 2)
    assert labels(root) == []
    fetcher.down = {}
    turn(watcher, clock)
    [entry] = alerts.read(root, TODAY)
    assert entry.at == time(10, 0, 6) and "行情正常。" in entry.text


def test_woken_up_after_926_the_first_line_waits_for_quotes_again(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "09:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.8, 10.0, halted=True)}
    turn(watcher, clock)
    clock.set("09:40:00")
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    turn(watcher, clock, 2)
    assert labels(root) == ["盯盘中断"]
    fetcher.down = {}
    turn(watcher, clock)
    assert labels(root) == ["盯盘中断", "盯盘恢复", "开盘前"]
    assert "行情正常。停牌 1 只：美的集团。" in lines(root, "开盘前")[0]


def test_yesterdays_quotes_before_the_open_do_not_count_as_quotes(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    fetcher.frozen = {s: datetime(2026, 12, 29, 15, 0, 3) for s in feed.SOURCES}
    until(watcher, clock, "09:27:00")
    assert [(e.at, e.label) for e in alerts.read(root, TODAY)] == [
        (time(9, 27), "盯盘中断"), (time(9, 27), "开盘前")]
    assert lines(root, "盯盘中断") == [
        "09:25:57 起取不到行情：腾讯给的不是今天的行情；新浪给的不是今天的行情。"]
    assert lines(root, "开盘前") == [
        "今天盯持仓 1 只（1 只设了止损价）、信号池 1 只。行情取不到。本地行情到 12 月 29 日。"]


def test_a_stock_whose_local_files_are_broken_is_only_left_out_of_the_prediction(tmp_path):
    root = held(tmp_path)
    BarCache(root / "data" / "cache").save_meta("000333", {"covered_start": "2026/01/01"})
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock)
    assert labels(root) == ["开盘前", "触及止损"]
    assert "1 只还没有完整的本地行情（美的集团），14:45 没法预判，先点“更新”。" in lines(root, "开盘前")[0]


def test_a_first_line_that_cannot_be_put_together_does_not_keep_the_stops_waiting(tmp_path, monkeypatch):
    root = held(tmp_path)

    def broken(*args):
        raise ZeroDivisionError

    monkeypatch.setattr(loop.Watcher, "_open", broken)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock, 3)
    assert labels(root) == ["开盘前", "触及止损"]
    assert lines(root, "开盘前") == ["这一条没写全（ZeroDivisionError）。止损照盯。"]


def test_the_first_line_names_what_cannot_be_watched_or_predicted(tmp_path):
    root = make_root(tmp_path, ("000333", "600519", "600036", "000651"))
    save_bars(root, "000333", bars(FLAT))
    save_bars(root, "600519", bars(FLAT, end=date(2026, 12, 28)))
    save_bars(root, "000651", bars(FLAT), covered="2026-06-01")
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.quotes = {"000333": quote("000333", 10.0, 10.0), "600519": quote("600519", 10.0, 10.0),
                      "600036": quote("600036", 10.0, 10.0, halted=True)}
    turn(watcher, clock, 2)
    assert lines(root) == [
        "今天没有持仓，信号池 4 只。行情正常。取不到行情的 1 只：000651。停牌 1 只：招商银行。"
        "1 只的本地行情没更新到 12 月 29 日（贵州茅台），14:45 没法预判，先点“更新”。"
        "2 只还没有完整的本地行情（招商银行、000651），14:45 没法预判，先点“更新”。"]


def test_unreadable_files_are_said_in_the_first_line_and_the_rest_still_runs(tmp_path):
    root = pooled(tmp_path)
    buy(root, "000333", 10.0, stop=9.5)
    (root / "config" / "settings.yaml").write_text("universe: [", encoding="utf-8")
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock, 2)
    assert lines(root, "开盘前") == [
        "今天盯持仓 1 只（1 只设了止损价），信号池读不出来，今天没有尾盘预判。行情正常。"]
    assert len(lines(root, "触及止损")) == 1


def test_an_ex_dividend_day_scales_the_stop_and_says_so(tmp_path):
    root = pooled(tmp_path)
    buy(root, "000333", 10.0, stop=9.5)
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.quotes = {"000333": quote("000333", 9.2, 9.0)}
    turn(watcher, clock, 2)
    assert "美的集团今天除权，止损价从 9.50 折算成 8.55。" in lines(root, "开盘前")[0]
    assert lines(root, "触及止损") == []
    fetcher.quotes = {"000333": quote("000333", 8.5, 9.0)}
    turn(watcher, clock)
    [text] = lines(root, "触及止损")
    assert "计划止损价 8.55" in text and "今天除权，止损价按比例折算过，原来是 9.50。" in text


def held(tmp_path, stop=9.5, **kw):
    root = pooled(tmp_path)
    buy(root, "000333", 10.0, stop=stop, **kw)
    return root


def test_a_stop_touched_is_written_the_round_it_happens_and_only_once(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock, 3)
    assert lines(root, "触及止损") == []
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock)
    [entry] = [e for e in alerts.read(root, TODAY) if e.label == "触及止损"]
    assert entry.at == time(10, 0, 9)
    assert entry.text == ("美的集团 000333 现价 9.40，计划止损价 9.50，低 1.1%；今天最低 9.40，"
                          "行情时间 10:00:07。收盘仍低于 9.50 才算跌破。")
    fetcher.quotes = {"000333": quote("000333", 9.2, 10.0)}
    turn(watcher, clock, 20)
    assert len(lines(root, "触及止损")) == 1


def test_a_touch_that_could_not_be_written_is_written_the_next_round(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock)
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    with unwritable(root), pytest.raises(OSError):
        watcher.step()
    assert watcher.state.sent == ["open"] and day_state.peek(root).sent == ["open"]
    clock.tick(3)
    turn(watcher, clock, 5)
    assert labels(root) == ["开盘前", "触及止损"]


@pytest.mark.parametrize("at, written", [
    ("09:25:57", ["开盘前"]),
    ("14:44:57", ["开盘前", "尾盘预判", "尾盘预判"]),
    ("15:04:57", ["收盘确认", "收盘确认", "收盘确认"])])
def test_a_timed_line_that_could_not_be_written_is_written_the_next_round(tmp_path, at, written):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, at)
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0)}
    turn(watcher, clock)
    said = labels(root)
    with unwritable(root), pytest.raises(OSError):
        watcher.step()
    assert labels(root) == said and not watcher.finished
    clock.tick(3)
    turn(watcher, clock, 3)
    assert labels(root) == written
    assert watcher.finished == (written[-1] == "收盘确认")
    assert day_state.peek(root).predicted == ("尾盘预判" in written)


def test_a_stop_typed_in_today_is_not_scaled_on_an_ex_dividend_day(tmp_path):
    root = pooled(tmp_path)
    buy(root, "000333", 9.0, stop=8.8, day=TODAY)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 8.9, 9.0)}
    turn(watcher, clock, 3)
    assert labels(root) == ["开盘前"] and "除权" not in lines(root, "开盘前")[0]
    fetcher.quotes = {"000333": quote("000333", 8.7, 9.0)}
    turn(watcher, clock)
    [text] = lines(root, "触及止损")
    assert "计划止损价 8.80" in text and "除权" not in text


def test_a_low_that_touched_and_came_back_is_still_a_touch(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.7, 10.0, low=9.45)}
    turn(watcher, clock)
    [text] = lines(root, "触及止损")
    assert text.startswith("美的集团 000333 今天最低 9.45，碰过计划止损价 9.50；现价 9.70 已经回到上方")


def test_an_open_below_the_stop_is_written_with_the_first_line(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:57")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0, at="09:25:03")}
    turn(watcher, clock)
    assert labels(root) == []
    turn(watcher, clock)
    assert labels(root) == ["开盘前", "触及止损"]
    assert lines(root, "触及止损")[0].startswith("美的集团 000333 开盘价 9.40，计划止损价 9.50")


def test_shares_bought_today_are_flagged_in_the_touch(tmp_path):
    root = held(tmp_path, day=TODAY)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock)
    assert lines(root, "触及止损")[0].endswith("今天买入，明天才能卖。")


def test_the_days_low_from_before_a_purchase_made_today_is_not_a_touch(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:30:00")
    fetcher.quotes = {"000333": quote("000333", 9.8, 10.0, low=9.0)}
    turn(watcher, clock, 2)
    buy(root, "000333", 9.8, stop=9.3, day=TODAY)
    until(watcher, clock, "10:31:00")
    assert lines(root, "触及止损") == []
    fetcher.quotes = {"000333": quote("000333", 9.2, 10.0, low=9.0)}
    turn(watcher, clock)
    [text] = lines(root, "触及止损")
    assert text.startswith("美的集团 000333 现价 9.20，计划止损价 9.30，低 1.1%；今天最低 9.00，")
    assert text.endswith("今天买入，明天才能卖。")


def test_an_earlier_purchase_and_todays_each_report_their_own_stop(tmp_path):
    root = held(tmp_path, stop=9.0)
    buy(root, "000333", 10.0, stop=9.5, day=TODAY)
    watcher, clock, fetcher = start(root, "14:59:00")
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock)
    fetcher.quotes = {"000333": quote("000333", 9.45, 10.0)}
    turn(watcher, clock, 3)
    [first] = lines(root, "触及止损")
    assert "计划止损价 9.50" in first
    assert first.endswith("这是今天买入那部分的止损价，这部分明天才能卖。")
    fetcher.quotes = {"000333": quote("000333", 8.9, 10.0)}
    turn(watcher, clock, 3)
    [_, second] = lines(root, "触及止损")
    assert "计划止损价 9.00" in second and second.endswith("其中今天买入的部分明天才能卖。")
    assert watcher.state.sent[-2:] == ["touch:000333:today", "touch:000333"]
    fetcher.quotes = {"000333": quote("000333", 9.2, 10.0, low=8.9)}
    until(watcher, clock, "15:05:00")
    assert [t for t in lines(root, "收盘确认") if t.startswith("止损")] == [
        "止损：美的集团 000333 盘中碰过计划止损价 9.00，收 9.20，没有跌破。",
        "止损：美的集团 000333 收 9.20，跌破今天买入那部分的计划止损价 9.50。"]


def test_a_touch_of_todays_stop_that_recovered_is_confirmed_under_its_own_name(tmp_path):
    root = held(tmp_path, stop=9.0)
    buy(root, "000333", 10.0, stop=9.5, day=TODAY)
    watcher, clock, fetcher = start(root, "14:59:30")
    fetcher.quotes = {"000333": quote("000333", 9.45, 10.0)}
    turn(watcher, clock)
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0, low=9.45)}
    until(watcher, clock, "15:05:00")
    assert len(lines(root, "触及止损")) == 1
    assert [t for t in lines(root, "收盘确认") if t.startswith("止损")] == [
        "止损：美的集团 000333 盘中碰过今天买入那部分的计划止损价 9.50，收 9.60，没有跌破。"]


def test_a_restart_does_not_write_the_same_touch_again(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock, 2)
    clock.tick(20)
    again = loop.Watcher(root, TODAY, fetcher=fetcher, clock=clock, calendar=CALENDAR, background=False)
    turn(again, clock, 5)
    assert labels(root) == ["开盘前", "触及止损"]


def test_a_touch_only_one_source_sees_waits_for_the_other_to_agree(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    fetcher.only[feed.SINA] = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock, 2)
    assert lines(root, "触及止损") == []
    fetcher.only.clear()
    turn(watcher, clock)
    [text] = lines(root, "触及止损")
    assert "对不上" not in text and "只取到" not in text


def test_sources_that_keep_disagreeing_are_reported_after_nine_seconds_with_a_note(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    fetcher.only[feed.SINA] = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock, 3)
    assert lines(root, "触及止损") == []
    turn(watcher, clock)
    [entry] = [e for e in alerts.read(root, TODAY) if e.label == "触及止损"]
    assert entry.at == time(10, 0, 9)
    assert entry.text.endswith("两家行情对不上：另一家今天最低 9.60。")


def test_a_touch_one_source_showed_for_a_moment_is_dropped(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    fetcher.only[feed.TENCENT] = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock, 2)
    fetcher.only.clear()
    turn(watcher, clock, 5)
    fetcher.only[feed.TENCENT] = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock, 3)
    assert lines(root, "触及止损") == []
    turn(watcher, clock)
    assert len(lines(root, "触及止损")) == 1


def test_with_one_source_down_a_touch_is_written_at_once_and_says_it_was_not_cross_checked(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.down = {feed.SINA: DOWN}
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock)
    assert lines(root, "触及止损")[0].endswith("只取到腾讯一家的行情，没能和第二家核对。")


def test_limit_prices_one_source_gave_earlier_are_used_when_only_the_other_answers(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock)
    fetcher.down = {feed.TENCENT: DOWN}
    fetcher.quotes = {"000333": quote("000333", 9.0, 10.0, source=feed.SINA)}
    turn(watcher, clock)
    assert "已跌停，可能卖不出。" in lines(root, "触及止损")[0]

    other = held(tmp_path / "other")
    watcher, clock, fetcher = start(other, "09:25:57")
    yesterdays = replace(quote("000333", 11.0, 11.0), ts=datetime(2026, 12, 29, 15, 0, 3))
    fetcher.quotes = {"000333": yesterdays}
    turn(watcher, clock)
    fetcher.down = {feed.TENCENT: DOWN}
    fetcher.quotes = {"000333": quote("000333", 9.0, 10.0, source=feed.SINA)}
    turn(watcher, clock, 2)
    assert "已跌停" not in lines(other, "触及止损")[0]


@pytest.mark.parametrize("still", [
    dict(halted=True), dict(opened=False)])
def test_a_stock_not_trading_today_never_touches(tmp_path, still):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.0, 10.0, **still)}
    turn(watcher, clock, 5)
    assert lines(root, "触及止损") == []


def test_a_line_left_over_from_another_day_is_not_compared_with_the_stop(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:57")
    old = replace(quote("000333", 9.0, 10.0), ts=datetime(2026, 12, 29, 15, 0, 3))
    fetcher.quotes = {"000333": old}
    turn(watcher, clock, 5)
    assert lines(root, "触及止损") == []
    assert "取不到行情的 1 只：美的集团。" in lines(root, "开盘前")[0]


def test_stops_are_not_compared_before_the_first_line_or_after_the_close(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:30")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    until(watcher, clock, "09:25:57")
    assert labels(root) == []

    late = held(tmp_path / "late")
    watcher, clock, fetcher = start(late, "15:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock, 5)
    assert labels(late) == []


def test_a_close_below_the_stop_is_left_to_the_confirmation(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "14:59:51")
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    until(watcher, clock, "14:59:57")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    until(watcher, clock, "15:05:00")
    assert lines(root, "触及止损") == []
    assert "止损：美的集团 000333 收 9.40，跌破计划止损价 9.50。" in lines(root, "收盘确认")


def test_a_stop_set_during_the_day_is_watched_within_ten_seconds(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock, 2)
    buy(root, "000333", 10.0, stop=9.5, day=TODAY)
    until(watcher, clock, "10:00:15")
    [entry] = [e for e in alerts.read(root, TODAY) if e.label == "触及止损"]
    assert entry.at <= time(10, 0, 12)


def test_a_ledger_that_stops_being_readable_is_watched_as_it_was_last_read(tmp_path):
    root = held(tmp_path)
    said = []
    watcher, clock, fetcher = start(root, "10:00:00", echo=said.append)
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock)
    ledger = root / store.TRADES_PATH
    good = ledger.read_bytes()
    ledger.write_text("不是一张表\n", encoding="utf-8")
    until(watcher, clock, "10:00:12")
    assert said[1:] == ["10:00:12 交易记录读不出来（RuntimeError），止损先按上一次读到的盯。"]
    assert watcher.state.watching == {"holdings": 1, "stops": 1, "pool": 1}
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock)
    assert labels(root) == ["开盘前", "触及止损"]
    ledger.write_bytes(good)
    until(watcher, clock, "10:00:30")
    assert said[-1] == "10:00:24 交易记录读得出来了。"


def test_a_ledger_unreadable_from_the_start_is_said_in_the_window_too(tmp_path):
    root = pooled(tmp_path)
    (root / "journal").mkdir()
    (root / store.TRADES_PATH).write_text("不是一张表\n", encoding="utf-8")
    said = []
    watcher, clock, _ = start(root, "10:00:00", echo=said.append)
    turn(watcher, clock, 5)
    assert said[0] == "10:00:00 交易记录读不出来（RuntimeError），止损盯不了。"
    assert len([row for row in said if "读不出来（" in row]) == 1
    (root / store.TRADES_PATH).unlink()
    buy(root, "000333", 10.0, stop=9.5)
    until(watcher, clock, "10:00:30")
    assert said[-1].endswith(" 交易记录读得出来了。") and watcher.state.watching["stops"] == 1


def test_a_pool_that_stops_being_readable_is_predicted_as_it_was_last_read(tmp_path):
    root = pooled(tmp_path)
    said = []
    watcher, clock, fetcher = start(root, "14:44:30", echo=said.append)
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0)}
    turn(watcher, clock)
    (root / "config" / "settings.yaml").write_text("universe: [", encoding="utf-8")
    why = watchlist.load(root, TODAY).pool_error
    until(watcher, clock, "14:45:00")
    assert f"14:44:42 信号池读不出来（{why}），尾盘预判先按上一次读到的算。" in said
    assert lines(root, "尾盘预判")[0] == "按现价收盘，信号池会出 1 个信号。"


def test_a_source_whose_quotes_stopped_moving_is_not_used(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock)
    fetcher.frozen[feed.TENCENT] = datetime(2026, 12, 30, 10, 0, 1)
    until(watcher, clock, "10:00:30")
    assert watcher.state.misses == {}
    until(watcher, clock, "10:00:45")
    assert watcher.state.misses == {feed.TENCENT: 5}
    fetcher.only[feed.SINA] = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock)
    assert labels(root) == ["开盘前", "触及止损"]
    assert lines(root, "触及止损")[0].endswith("只取到新浪一家的行情，没能和第二家核对。")


def test_over_a_minute_without_quotes_is_an_outage_and_the_recovery_says_how_long(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    until(watcher, clock, "10:00:27")
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: "2.5 秒内没回来"}
    until(watcher, clock, "10:01:27")
    assert labels(root) == ["开盘前"]
    turn(watcher, clock)
    [lost] = [e for e in alerts.read(root, TODAY) if e.label == "盯盘中断"]
    assert (lost.at, lost.text) == (time(10, 1, 30),
                                    f"10:00:27 起取不到行情：腾讯 {DOWN}；新浪 2.5 秒内没回来。")
    until(watcher, clock, "10:02:57")
    fetcher.down = {}
    turn(watcher, clock)
    [back] = [e for e in alerts.read(root, TODAY) if e.label == "盯盘恢复"]
    assert (back.at, back.text) == (time(10, 3), "断了 2 分 33 秒。")
    assert watcher.state.lost_since == "" and watcher.state.lost_seconds == 153


def test_a_short_hiccup_is_not_an_outage(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    turn(watcher, clock)
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "10:01:00")
    fetcher.down = {}
    turn(watcher, clock, 5)
    assert labels(root) == ["开盘前"]


def test_two_sources_frozen_are_an_outage_that_says_where_they_stopped(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    turn(watcher, clock)
    fetcher.frozen = {feed.TENCENT: datetime(2026, 12, 30, 10, 0, 1),
                      feed.SINA: datetime(2026, 12, 29, 15, 0, 3)}
    until(watcher, clock, "10:02:00")
    [text] = lines(root, "盯盘中断")
    assert text == "10:00:30 起取不到行情：腾讯的行情停在 10:00:01；新浪给的不是今天的行情。"


def test_no_quotes_before_925_is_not_an_outage(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:15:00")
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "09:24:57")
    fetcher.down = {}
    until(watcher, clock, "09:27:00")
    assert labels(root) == ["开盘前"]


def test_losing_the_quotes_after_the_close_is_not_an_outage(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "14:59:27")
    turn(watcher, clock)
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "15:10:00")
    fetcher.down = {}
    until(watcher, clock, "15:11:00")
    assert watcher.finished and labels(root) == ["开盘前", "尾盘预判", "收盘确认", "收盘确认"]
    assert "中断" not in lines(root)[-1]


def test_an_outage_still_open_when_the_day_ends_is_counted_up_to_the_close(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "14:49:57")
    turn(watcher, clock)
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "23:00:00")
    assert watcher.finished and clock.now.time() == time(15, 30)
    assert labels(root) == ["开盘前", "尾盘预判", "盯盘中断", "收盘确认", "收盘确认"]
    assert lines(root)[-1].endswith("；中断 1 次，共 10 分 3 秒。")


def test_quotes_that_froze_before_lunch_do_not_count_as_back_after_it(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "11:20:00")
    turn(watcher, clock)
    fetcher.frozen = {s: datetime(2026, 12, 30, 11, 20, 1) for s in feed.SOURCES}
    until(watcher, clock, "13:03:00")
    assert labels(root) == ["开盘前", "盯盘中断"]
    fetcher.frozen = {}
    turn(watcher, clock)
    assert lines(root, "盯盘恢复") == ["断了 12 分 33 秒。"]


def test_nothing_is_fetched_over_lunch_and_lunch_is_not_an_outage(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "11:29:54")
    turn(watcher, clock, 2)
    asked = len(fetcher.asked)
    assert asked == 2 and clock.now.time() == time(11, 30)
    assert turn(watcher, clock) == loop.IDLE_S
    assert day_state.peek(root).phase == "午休"
    until(watcher, clock, "12:59:59")
    assert len(fetcher.asked) == asked and clock.now.time() == time(13, 0)
    fetcher.frozen = {s: datetime(2026, 12, 30, 11, 30, 1) for s in feed.SOURCES}
    until(watcher, clock, "13:00:57")
    fetcher.frozen = {}
    until(watcher, clock, "13:05:00")
    assert labels(root) == ["开盘前"]
    assert len(fetcher.asked) == asked + 101


def test_nothing_is_fetched_before_the_call_auction(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:00:00")
    assert turn(watcher, clock) == loop.IDLE_S
    assert day_state.peek(root).phase == "等开盘"
    until(watcher, clock, "09:14:59")
    assert fetcher.asked == [] and clock.now.time() == time(9, 15)
    turn(watcher, clock)
    assert len(fetcher.asked) == 1 and watcher.state.phase == "集合竞价"


def test_an_outage_that_runs_into_lunch_is_counted_from_the_afternoon_open(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "11:29:00")
    turn(watcher, clock)
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "13:01:00")
    assert lines(root, "盯盘中断") == []
    turn(watcher, clock)
    assert lines(root, "盯盘中断") == [f"13:00:00 起取不到行情：腾讯 {DOWN}；新浪 {DOWN}。"]
    until(watcher, clock, "13:01:57")
    fetcher.down = {}
    turn(watcher, clock)
    assert lines(root, "盯盘恢复") == ["断了 2 分。"]


def test_a_long_gap_between_rounds_means_the_machine_slept(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, _ = start(root, "10:00:00")
    turn(watcher, clock)
    clock.set("10:20:00")
    turn(watcher, clock)
    assert labels(root) == ["开盘前", "盯盘中断", "盯盘恢复"]
    assert lines(root, "盯盘中断") == ["10:00:00 之后程序没在跑，多半是电脑睡了，或者程序停过。"]
    assert lines(root, "盯盘恢复") == ["断了 20 分。"]


def test_rounds_that_kept_failing_are_reported_as_errors_not_as_the_program_being_away(tmp_path):
    root = pooled(tmp_path)

    class Flaky(FakeFetcher):
        broken = False

        def fetch(self, symbols, clock):
            if self.broken:
                raise RuntimeError("boom")
            return super().fetch(symbols, clock)

    watcher, clock, fetcher = start(root, "10:00:00", Flaky())
    turn(watcher, clock)
    fetcher.broken = True
    for _ in range(40):
        with pytest.raises(RuntimeError):
            watcher.step()
        clock.tick(3)
    fetcher.broken = False
    turn(watcher, clock)
    assert lines(root, "盯盘中断") == ["10:00:00 之后每一圈都出错（RuntimeError），没盯成。"]
    assert lines(root, "盯盘恢复") == ["断了 2 分 3 秒。"]
    clock.set("10:20:00")
    turn(watcher, clock)
    assert lines(root, "盯盘中断")[-1] == "10:02:03 之后程序没在跑，多半是电脑睡了，或者程序停过。"


def test_sleeping_through_lunch_only_is_not_a_gap(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, _ = start(root, "11:35:00")
    turn(watcher, clock)
    clock.set("12:50:00")
    turn(watcher, clock)
    clock.set("13:00:30")
    turn(watcher, clock, 3)
    assert labels(root) == ["开盘前"]

    other = pooled(tmp_path / "other")
    watcher, clock, _ = start(other, "11:20:00")
    turn(watcher, clock)
    clock.set("13:10:00")
    turn(watcher, clock)
    assert lines(other, "盯盘恢复") == ["断了 20 分。"]


def test_a_restart_after_the_program_was_stopped_writes_the_gap(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    turn(watcher, clock)
    late = Clock("10:05:00")
    again = loop.Watcher(root, TODAY, fetcher=fetcher, clock=late, calendar=CALENDAR, background=False)
    turn(again, late)
    assert lines(root, "盯盘中断") == ["10:00:00 之后程序没在跑，多半是电脑睡了，或者程序停过。"]
    assert lines(root, "盯盘恢复") == ["断了 5 分。"]


def test_without_a_calendar_a_gap_is_written_once_the_quotes_show_the_market_is_open(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00", calendar=None)
    turn(watcher, clock)
    late = Clock("10:05:00")
    again = loop.Watcher(root, TODAY, fetcher=fetcher, clock=late, calendar=None, background=False)
    turn(again, late)
    assert lines(root, "盯盘中断") == ["10:00:00 之后程序没在跑，多半是电脑睡了，或者程序停过。"]
    assert lines(root, "盯盘恢复") == ["断了 5 分。"]

    other = pooled(tmp_path / "other")
    watcher, clock, fetcher = start(other, "09:31:00", calendar=None)
    fetcher.frozen = {s: datetime(2026, 12, 29, 15, 0, 3) for s in feed.SOURCES}
    turn(watcher, clock)
    clock.set("09:40:00")
    until(watcher, clock, "09:46:00")
    assert watcher.trading is False and labels(other) == []


def test_a_gap_during_an_outage_is_part_of_the_same_outage(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    turn(watcher, clock)
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "10:02:00")
    clock.set("10:20:00")
    fetcher.down = {}
    turn(watcher, clock)
    assert labels(root) == ["开盘前", "盯盘中断", "盯盘恢复"]
    assert lines(root, "盯盘恢复") == ["断了 20 分。"]


def test_after_five_outages_the_rest_are_only_counted(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, _ = start(root, "10:00:00")
    turn(watcher, clock)
    for _ in range(7):
        clock.tick(117)
        turn(watcher, clock)
    assert labels(root).count("盯盘恢复") == 5
    lost = lines(root, "盯盘中断")
    assert len(lost) == 6 and lost[-1] == "今天已经断了 5 次，之后的中断和恢复不再一条条记，收盘确认里报总数。"
    clock.set("15:04:57")
    watcher._last_step = clock.now
    turn(watcher, clock, 2)
    assert lines(root, "收盘确认")[-1].endswith("；中断 7 次，共 14 分。")


def test_the_tail_prediction_is_written_once_at_1445_with_the_close_that_decides_each_signal(tmp_path):
    root = pooled(tmp_path, {"600519": HELD}, pool=("000333", "600519"))
    watcher, clock, fetcher = start(root, "14:44:57")
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0), "600519": quote("600519", 10.90, 11.0)}
    turn(watcher, clock)
    assert "尾盘预判" not in labels(root)
    turn(watcher, clock)
    said = [e for e in alerts.read(root, TODAY) if e.label == "尾盘预判"]
    assert {e.at for e in said} == {time(14, 45)}
    assert [e.text for e in said] == [
        "按现价收盘，信号池会出 2 个信号。",
        "买入 美的集团 000333 双均线交叉：现价 10.20，收在 10.01 以上成立（高 1.9%）。",
        "卖出 贵州茅台 600519 双均线交叉：现价 10.90，收在 11.00 以下成立（低 0.9%）。"]
    turn(watcher, clock, 10)
    assert labels(root).count("尾盘预判") == 3
    assert len(day_state.peek(root).calls) == 2


def test_a_close_just_short_of_a_signal_is_not_listed(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "14:44:57")
    fetcher.quotes = {"000333": quote("000333", 9.95, 10.0)}
    turn(watcher, clock, 2)
    assert lines(root, "尾盘预判") == ["按现价收盘，信号池今天没有新信号。"]


def test_a_signal_that_only_waits_for_turnover_is_listed_apart_and_followed_up_at_the_close(tmp_path):
    root = pooled(tmp_path)
    settings = root / "config" / "settings.yaml"
    settings.write_text(settings.read_text(encoding="utf-8").replace(
        "ma_cross: {fast: 2, slow: 4}",
        "donchian: {entry_n: 3, exit_n: 2, amount_n: 3, amount_ratio: 1.5}"), encoding="utf-8")
    watcher, clock, fetcher = start(root, "14:44:57")
    fetcher.quotes = {"000333": quote("000333", 10.30, 10.0, amount=1.4e8)}
    turn(watcher, clock, 2)
    assert lines(root, "尾盘预判") == [
        "按现价收盘，信号池今天没有新信号。另有 1 条还要看成交额。",
        "买入 美的集团 000333 唐奇安通道突破：现价 10.30，收在 10.01 以上成立（高 2.9%），"
        "成交额还差 1,000 万元。"]
    fetcher.quotes = {"000333": quote("000333", 10.30, 10.0, amount=1.6e8)}
    until(watcher, clock, "15:05:00")
    assert lines(root, "收盘确认")[:2] == [
        "信号池：14:45 没有预判到信号，收盘新出 1 条。",
        "新出：买入 美的集团 000333 唐奇安通道突破，收盘 10.30。14:45 时成交额还不够。"]


def test_the_tail_prediction_says_which_stocks_it_could_not_judge(tmp_path):
    root = make_root(tmp_path, ("000333", "600519", "600036", "000651"))
    save_bars(root, "000333", bars(FLAT))
    save_bars(root, "600519", bars(FLAT, end=date(2026, 12, 28)))
    save_bars(root, "600036", bars(FLAT))
    watcher, clock, fetcher = start(root, "14:44:57")
    fetcher.quotes = {"000333": quote("000333", 9.80, 10.0), "600519": quote("600519", 10.2, 10.0),
                      "600036": quote("600036", 10.0, 10.0, halted=True),
                      "000651": quote("000651", 10.2, 10.0)}
    turn(watcher, clock, 2)
    assert lines(root, "尾盘预判") == [
        "按现价收盘，信号池今天没有新信号。1 只本地行情没更新到 12 月 29 日（贵州茅台），没法预判。"
        "1 只还没有完整的本地行情（格力电器），没法预判。停牌 1 只。"]


def test_without_quotes_at_1445_the_prediction_waits_and_after_the_close_it_is_skipped(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "14:44:00")
    turn(watcher, clock)
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0)}
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "14:50:00")
    assert "尾盘预判" not in labels(root)
    fetcher.down = {}
    turn(watcher, clock)
    assert [e.at for e in alerts.read(root, TODAY) if e.label == "尾盘预判"] == [time(14, 50, 3)] * 2

    other = pooled(tmp_path / "other")
    watcher, clock, fetcher = start(other, "14:44:00")
    turn(watcher, clock)
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0)}
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "15:00:00")
    fetcher.down = {}
    until(watcher, clock, "15:05:00")
    assert "尾盘预判" not in labels(other)
    assert lines(other, "收盘确认")[:2] == [
        "信号池：按收盘价出 1 个信号（今天没做 14:45 的预判）。",
        "买入 美的集团 000333 双均线交叉，收盘 10.20。"]


def test_a_pool_that_cannot_be_read_gets_one_line_instead_of_a_prediction(tmp_path):
    root = make_root(tmp_path, ())
    watcher, clock, _ = start(root, "14:44:57")
    turn(watcher, clock, 5)
    assert lines(root, "尾盘预判") == ["信号池读不出来，今天没有尾盘预判。"]


def test_a_prediction_that_blows_up_is_said_and_the_day_goes_on(tmp_path, monkeypatch):
    root = pooled(tmp_path)

    def broken(*args):
        raise ZeroDivisionError

    monkeypatch.setattr(tail, "judge", broken)
    watcher, clock, fetcher = start(root, "14:44:57")
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0)}
    turn(watcher, clock, 5)
    assert lines(root, "尾盘预判") == ["没算成（ZeroDivisionError），今天没有尾盘预判。"]
    until(watcher, clock, "15:05:00")
    assert watcher.finished
    assert lines(root, "收盘确认")[0] == "信号池：按收盘价出 1 个信号（今天没做 14:45 的预判）。"


def test_a_prediction_that_cannot_be_put_into_words_does_not_hold_up_the_stops(tmp_path, monkeypatch):
    root = held(tmp_path)

    def broken(*args):
        raise ZeroDivisionError

    monkeypatch.setattr(loop.Watcher, "_call_text", broken)
    watcher, clock, fetcher = start(root, "14:44:57")
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0)}
    turn(watcher, clock)
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0, low=9.4)}
    turn(watcher, clock)
    assert labels(root) == ["开盘前", "触及止损", "尾盘预判"]
    assert lines(root, "尾盘预判") == ["没算成（ZeroDivisionError），今天没有尾盘预判。"]
    assert not day_state.peek(root).predicted


def test_stops_are_still_watched_while_the_prediction_is_being_worked_out(tmp_path, monkeypatch):
    root = pooled(tmp_path)
    buy(root, "600519", 10.0, stop=9.5)
    release, real = threading.Event(), tail.judge

    def slow(*args):
        release.wait(10)
        return real(*args)

    monkeypatch.setattr(tail, "judge", slow)
    clock, fetcher = Clock("14:44:57"), FakeFetcher()
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0), "600519": quote("600519", 9.8, 10.0)}
    watcher = loop.Watcher(root, TODAY, fetcher=fetcher, clock=clock, calendar=CALENDAR)
    try:
        turn(watcher, clock, 2)
        fetcher.quotes["600519"] = quote("600519", 9.4, 10.0)
        turn(watcher, clock)
        assert labels(root) == ["开盘前", "触及止损"]
        release.set()
        watcher._job.result(timeout=10)
        turn(watcher, clock)
        assert [e.at for e in alerts.read(root, TODAY) if e.label == "尾盘预判"] == [time(14, 45, 6)] * 2
    finally:
        release.set()
        watcher.shutdown()


def predicted(tmp_path, at_1445, closes=None, pool=("000333",)):
    root = pooled(tmp_path, closes, pool)
    watcher, clock, fetcher = start(root, "14:44:57")
    fetcher.quotes = dict(at_1445)
    turn(watcher, clock, 2)
    return root, watcher, clock, fetcher


def test_the_close_confirmation_is_written_at_1505_against_the_prediction(tmp_path):
    root, watcher, clock, fetcher = predicted(
        tmp_path, {"000333": quote("000333", 10.20, 10.0), "600519": quote("600519", 10.90, 11.0)},
        {"600519": HELD}, ("000333", "600519"))
    fetcher.quotes = {"000333": quote("000333", 10.30, 10.0), "600519": quote("600519", 11.05, 11.0)}
    until(watcher, clock, "15:04:57")
    assert "收盘确认" not in labels(root) and watcher.state.phase == "等收盘价"
    assert turn(watcher, clock) is None
    said = [e for e in alerts.read(root, TODAY) if e.label == "收盘确认"]
    assert {e.at for e in said} == {time(15, 5)}
    assert [e.text for e in said] == [
        "信号池：14:45 预判 2 条，成立 1 条、没成立 1 条。",
        "成立：买入 美的集团 000333 双均线交叉，收盘 10.30。",
        "没成立：卖出 贵州茅台 600519 双均线交叉，收盘 11.05，要收在 11.00 以下。",
        "行情：今天取了 402 轮，两家都没有取不到的。"]
    assert watcher.finished and watcher.step() is None
    done = day_state.peek(root)
    assert done.done == ["open", "tail", "close"] and done.phase == "已收盘"


def test_predictions_that_all_held_are_said_in_one_breath(tmp_path):
    root, watcher, clock, fetcher = predicted(tmp_path, {"000333": quote("000333", 10.20, 10.0)})
    until(watcher, clock, "15:05:00")
    assert lines(root, "收盘确认")[:2] == [
        "信号池：14:45 预判 1 条，都成立。", "成立：买入 美的集团 000333 双均线交叉，收盘 10.20。"]


def test_a_signal_that_only_appears_by_the_close_is_marked_new(tmp_path):
    root, watcher, clock, fetcher = predicted(tmp_path, {"000333": quote("000333", 9.95, 10.0)})
    fetcher.quotes = {"000333": quote("000333", 10.05, 10.0)}
    until(watcher, clock, "15:05:00")
    assert lines(root, "收盘确认")[:2] == [
        "信号池：14:45 没有预判到信号，收盘新出 1 条。",
        "新出：买入 美的集团 000333 双均线交叉，收盘 10.05。"]


def test_a_new_signal_next_to_kept_ones_is_counted_in_the_same_line(tmp_path):
    root, watcher, clock, fetcher = predicted(
        tmp_path, {"000333": quote("000333", 10.20, 10.0), "600519": quote("600519", 9.80, 10.0)},
        pool=("000333", "600519"))
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0), "600519": quote("600519", 10.30, 10.0)}
    until(watcher, clock, "15:05:00")
    assert lines(root, "收盘确认")[:3] == [
        "信号池：14:45 预判 1 条，都成立，另外新出 1 条。",
        "成立：买入 美的集团 000333 双均线交叉，收盘 10.20。",
        "新出：买入 贵州茅台 600519 双均线交叉，收盘 10.30。"]


def test_a_prediction_whose_close_cannot_be_read_is_not_called_failed(tmp_path):
    root, watcher, clock, fetcher = predicted(
        tmp_path, {"000333": quote("000333", 10.20, 10.0), "600519": quote("600519", 10.90, 11.0),
                   "600036": quote("600036", 10.20, 10.0), "000651": quote("000651", 10.20, 10.0)},
        {"600519": HELD}, ("000333", "600519", "600036", "000651"))
    fetcher.quotes = {"000333": quote("000333", 10.30, 10.0), "600519": quote("600519", 11.05, 11.0),
                      "000651": quote("000651", 10.20, 10.0, halted=True)}
    until(watcher, clock, "15:05:00")
    assert lines(root, "收盘确认")[:5] == [
        "信号池：14:45 预判 4 条，成立 1 条、没成立 1 条、没法确认 2 条。"
        "1 只取不到行情（招商银行），没法确认。停牌 1 只。",
        "成立：买入 美的集团 000333 双均线交叉，收盘 10.30。",
        "没成立：卖出 贵州茅台 600519 双均线交叉，收盘 11.05，要收在 11.00 以下。",
        "没法确认：买入 招商银行 600036 双均线交叉。",
        "没法确认：买入 格力电器 000651 双均线交叉。"]


def test_a_signal_that_only_holds_inside_a_band_is_worded_with_both_ends(tmp_path):
    root, watcher, clock, fetcher = predicted(tmp_path, {"000333": quote("000333", 10.20, 10.0)})
    [call] = [Call(**doc) for doc in watcher.state.calls]
    band = replace(call, threshold=10.10, far=10.50)
    assert watcher._call_text(band) == ("买入 美的集团 000333 双均线交叉：现价 10.20，"
                                        "收在 10.10 到 10.50 之间成立（离 10.10 差 1.0%）。")
    watcher.state.calls = [asdict(band)]
    fetcher.quotes = {"000333": quote("000333", 9.90, 10.0)}
    until(watcher, clock, "15:05:00")
    assert lines(root, "收盘确认")[1] == (
        "没成立：买入 美的集团 000333 双均线交叉，收盘 9.90，要收在 10.10 到 10.50 之间。")


def test_a_quiet_close_after_a_quiet_prediction_is_one_line(tmp_path):
    root, watcher, clock, fetcher = predicted(tmp_path, {"000333": quote("000333", 9.80, 10.0)})
    until(watcher, clock, "15:05:00")
    assert lines(root, "收盘确认") == [
        "信号池：按收盘价没有新信号，和 14:45 的预判一样。",
        "行情：今天取了 402 轮，两家都没有取不到的。"]


def test_the_close_confirmation_says_which_stops_broke_and_which_only_touched(tmp_path):
    root = pooled(tmp_path)
    for symbol in ("000333", "600519", "600036"):
        save_bars(root, symbol, bars(FLAT))
        buy(root, symbol, 10.0, stop=9.5)
    watcher, clock, fetcher = start(root, "14:59:51")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0), "600519": quote("600519", 9.6, 10.0, low=9.45),
                      "600036": quote("600036", 9.8, 10.0)}
    turn(watcher, clock)
    assert len(lines(root, "触及止损")) == 2
    until(watcher, clock, "15:05:00")
    assert [t for t in lines(root, "收盘确认") if t.startswith("止损")] == [
        "止损：美的集团 000333 收 9.40，跌破计划止损价 9.50。",
        "止损：贵州茅台 600519 盘中碰过计划止损价 9.50，收 9.60，没有跌破。"]


def test_stops_that_all_held_get_one_line_and_a_missing_close_is_named(tmp_path):
    root = pooled(tmp_path)
    for symbol in ("000333", "600519", "600036"):
        save_bars(root, symbol, bars(FLAT))
        buy(root, symbol, 10.0, stop=9.5)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.quotes = {"000333": quote("000333", 9.8, 10.0), "600519": quote("600519", 9.6, 10.0)}
    turn(watcher, clock, 2)
    assert [t for t in lines(root, "收盘确认") if t.startswith("止损")] == [
        "止损：2 只设了止损价的持仓都收在止损价上方。", "止损：招商银行 的收盘价取不到。"]


def test_a_stock_that_did_not_trade_today_is_left_out_of_the_stop_confirmation(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.quotes = {"000333": quote("000333", 10.0, 10.0, halted=True, opened=False)}
    turn(watcher, clock, 2)
    assert watcher.finished and [t for t in lines(root, "收盘确认") if t.startswith("止损")] == []


def test_a_stock_suspended_after_it_traded_today_is_named_as_not_confirmed(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.quotes = {"000333": quote("000333", 9.0, 10.0, halted=True)}
    turn(watcher, clock, 2)
    assert [t for t in lines(root, "收盘确认") if t.startswith("止损")] == [
        "止损：美的集团 盘中停牌，收盘价没法确认。"]


@pytest.mark.parametrize("broken, said", [
    ((tail, "settled"), "信号池：没算成（ZeroDivisionError）。"),
    ((touch, "close_line"), "止损：没算成（ZeroDivisionError）。")])
def test_one_part_of_the_confirmation_failing_leaves_the_other_parts(tmp_path, monkeypatch, broken, said):
    root = held(tmp_path)

    def boom(*args):
        raise ZeroDivisionError

    monkeypatch.setattr(*broken, boom)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    assert turn(watcher, clock, 2) is None and watcher.finished
    got = lines(root, "收盘确认")
    assert len(got) == 3 and said in got and got[-1].startswith("行情：今天取了 2 轮")


def test_a_close_below_the_stop_that_was_never_seen_intraday_is_still_a_break(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    turn(watcher, clock, 2)
    assert "止损：美的集团 000333 收 9.40，跌破计划止损价 9.50。" in lines(root, "收盘确认")
    assert lines(root, "触及止损") == []


def test_a_touch_while_the_quotes_were_gone_is_owned_up_to_at_the_close(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "14:39:57")
    fetcher.quotes = {"000333": quote("000333", 9.8, 10.0)}
    turn(watcher, clock)
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    until(watcher, clock, "15:02:00")
    fetcher.down = {}
    fetcher.quotes = {"000333": quote("000333", 9.8, 10.0, low=9.3)}
    until(watcher, clock, "15:05:00")
    assert lines(root, "触及止损") == []
    assert [t for t in lines(root, "收盘确认") if t.startswith("止损")] == [
        "止损：美的集团 000333 今天最低 9.30，碰过计划止损价 9.50，盘中没报；收 9.80，没有跌破。"]


def test_started_after_the_close_a_low_under_the_stop_is_still_said(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "15:10:00")
    fetcher.quotes = {"000333": quote("000333", 9.8, 10.0, low=9.3)}
    turn(watcher, clock)
    assert watcher.finished
    [text] = [t for t in lines(root, "收盘确认") if t.startswith("止损")]
    assert text.endswith("碰过计划止损价 9.50，盘中没报；收 9.80，没有跌破。")


def test_at_the_close_the_days_low_says_nothing_about_shares_bought_today(tmp_path):
    root = held(tmp_path, stop=9.3, day=TODAY)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.quotes = {"000333": quote("000333", 9.8, 10.0, low=9.0)}
    turn(watcher, clock, 2)
    assert [t for t in lines(root, "收盘确认") if t.startswith("止损")] == [
        "止损：1 只设了止损价的持仓都收在止损价上方。"]


def test_the_close_confirmation_waits_for_a_source_that_shows_closing_prices(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.quotes = {"000333": quote("000333", 10.30, 10.0)}
    fetcher.only[feed.SINA] = {"000333": quote("000333", 9.00, 10.0)}
    fetcher.frozen = {s: datetime(2026, 12, 30, 14, 59, 57) for s in feed.SOURCES}
    until(watcher, clock, "15:06:00")
    assert labels(root) == []
    fetcher.frozen[feed.TENCENT] = datetime(2026, 12, 30, 15, 0, 3)
    assert turn(watcher, clock) is None
    assert lines(root, "收盘确认")[:2] == [
        "信号池：按收盘价出 1 个信号（今天没做 14:45 的预判）。",
        "买入 美的集团 000333 双均线交叉，收盘 10.30。"]


def test_without_closing_prices_by_1530_the_day_ends_saying_so(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.frozen = {s: datetime(2026, 12, 30, 14, 59, 57) for s in feed.SOURCES}
    until(watcher, clock, "15:29:57")
    assert labels(root) == [] and not watcher.finished
    assert turn(watcher, clock) is None
    assert lines(root, "收盘确认") == ["收盘价取不到，今天没法确认。",
                                    "行情：今天取了 502 轮，两家都没有取不到的。"]
    assert watcher.finished


def test_started_after_1530_it_still_waits_a_minute_for_closing_prices(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "16:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    turn(watcher, clock, 5)
    assert labels(root) == []
    fetcher.down = {}
    assert turn(watcher, clock) is None
    assert "止损：美的集团 000333 收 9.40，跌破计划止损价 9.50。" in lines(root, "收盘确认")

    other = held(tmp_path / "other")
    watcher, clock, fetcher = start(other, "16:00:00")
    fetcher.down = {feed.TENCENT: DOWN, feed.SINA: DOWN}
    assert turn(watcher, clock, loop.LAST_TRIES) == loop.POLL_S and labels(other) == []
    assert turn(watcher, clock) is None and clock.now.time() == time(16, 1)
    assert lines(other, "收盘确认")[0] == "收盘价取不到，今天没法确认。"


def test_woken_up_after_1530_it_tries_again_for_closing_prices(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "15:04:57")
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    fetcher.frozen = {s: datetime(2026, 12, 30, 14, 59, 57) for s in feed.SOURCES}
    until(watcher, clock, "15:10:00")
    clock.set("16:30:00")
    turn(watcher, clock, 3)
    assert labels(root) == [] and not watcher.finished
    fetcher.frozen = {}
    assert turn(watcher, clock) is None
    assert "止损：美的集团 000333 收 9.40，跌破计划止损价 9.50。" in lines(root, "收盘确认")


def test_started_after_the_close_it_confirms_at_once_and_is_done(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "16:00:00")
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0)}
    assert turn(watcher, clock) is None
    assert labels(root) == ["收盘确认"] * 4
    assert lines(root)[:3] == ["信号池：按收盘价出 1 个信号（今天没做 14:45 的预判）。",
                               "买入 美的集团 000333 双均线交叉，收盘 10.20。",
                               "止损：1 只设了止损价的持仓都收在止损价上方。"]

    again, clock, fetcher = start(root, "16:10:00")
    assert again.finished and again.step() is None
    assert fetcher.asked == [] and len(labels(root)) == 4


def test_a_gap_found_in_the_same_round_as_the_confirmation_is_counted_in_it(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "14:50:00")
    turn(watcher, clock)
    late = Clock("15:06:00")
    again = loop.Watcher(root, TODAY, fetcher=fetcher, clock=late, calendar=CALENDAR, background=False)
    assert turn(again, late) is None
    assert labels(root) == ["开盘前", "尾盘预判", "盯盘中断", "盯盘恢复", "收盘确认", "收盘确认"]
    assert lines(root, "盯盘恢复") == ["断了 10 分。"]
    assert lines(root)[-1] == "行情：今天取了 2 轮，两家都没有取不到的；中断 1 次，共 10 分。"


def test_a_whole_quiet_day_writes_three_things_on_time(tmp_path):
    root = pooled(tmp_path)
    save_bars(root, "600519", bars(FLAT))
    buy(root, "600519", 10.0, stop=9.5)
    watcher, clock, fetcher = start(root, "09:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.80, 10.0), "600519": quote("600519", 10.0, 10.0)}
    until(watcher, clock, "23:00:00")
    assert watcher.finished and clock.now.time() == time(15, 5)
    assert [(e.at, e.label) for e in alerts.read(root, TODAY)] == [
        (time(9, 26), "开盘前"), (time(14, 45), "尾盘预判"),
        (time(15, 5), "收盘确认"), (time(15, 5), "收盘确认"), (time(15, 5), "收盘确认")]
    assert lines(root)[-1] == "行情：今天取了 5,201 轮，两家都没有取不到的。"
    assert len(fetcher.asked) == 5201


def test_what_the_panel_reads_is_kept_up_to_date(tmp_path):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.down = {feed.SINA: DOWN}
    until(watcher, clock, "10:00:30")
    seen = day_state.peek(root)
    assert (seen.day, seen.phase, seen.pid) == ("2026-12-30", "盯盘中", os.getpid())
    assert seen.watching == {"holdings": 1, "stops": 1, "pool": 1}
    assert seen.started == "2026-12-30T10:00:00"
    assert seen.alive >= "2026-12-30T10:00:20" and seen.beat >= "2026-12-30T10:00:20"
    assert seen.rounds >= 7 and seen.misses == {feed.SINA: seen.rounds}


def test_the_state_file_is_written_every_ten_seconds_not_every_round(tmp_path, monkeypatch):
    root = pooled(tmp_path)
    saves = []
    real = day_state.save

    def counted(*args):
        saves.append(args)
        real(*args)

    monkeypatch.setattr(day_state, "save", counted)
    watcher, clock, _ = start(root, "10:00:00")
    until(watcher, clock, "10:01:00")
    assert len(saves) == 6


def flaky_saves(monkeypatch, fails):
    """状态文件有几次存不上：fails 里是第几次，从 1 数。"""
    real, calls = day_state.save, []

    def save(*args):
        calls.append(args)
        if len(calls) in fails:
            raise OSError("disk full")
        real(*args)

    monkeypatch.setattr(day_state, "save", save)


def test_an_alert_whose_state_could_not_be_saved_is_not_written_again(tmp_path, monkeypatch):
    root = held(tmp_path)
    watcher, clock, fetcher = start(root, "10:00:00")
    fetcher.quotes = {"000333": quote("000333", 9.6, 10.0)}
    turn(watcher, clock)
    flaky_saves(monkeypatch, {1, 2})
    fetcher.quotes = {"000333": quote("000333", 9.4, 10.0)}
    for _ in range(2):
        with pytest.raises(OSError):
            watcher.step()
        clock.tick(3)
    assert labels(root) == ["开盘前", "触及止损"] and "touch:000333" not in day_state.peek(root).sent
    turn(watcher, clock)
    assert labels(root) == ["开盘前", "触及止损"] and "touch:000333" in day_state.peek(root).sent


def test_a_gap_after_a_round_that_only_failed_to_save_is_not_blamed_on_errors(tmp_path, monkeypatch):
    root = pooled(tmp_path)
    watcher, clock, _ = start(root, "10:00:00")
    turn(watcher, clock)
    flaky_saves(monkeypatch, {1})
    clock.set("10:00:12")
    with pytest.raises(OSError):
        watcher.step()
    clock.set("10:20:00")
    turn(watcher, clock)
    assert lines(root, "盯盘中断") == ["10:00:12 之后程序没在跑，多半是电脑睡了，或者程序停过。"]


def test_a_day_the_calendar_calls_a_holiday_is_not_watched(tmp_path):
    root = pooled(tmp_path)
    holiday = Calendar(date(2026, 1, 1), date(2026, 12, 31), WEEKDAYS - {TODAY})
    watcher, clock, fetcher = start(root, "10:00:00", calendar=holiday)
    assert watcher.trading is False and watcher.step() is None
    assert fetcher.asked == [] and labels(root) == []


def test_without_a_calendar_the_date_on_the_quotes_decides(tmp_path):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:25:57", calendar=None)
    assert watcher.trading is None
    turn(watcher, clock, 2)
    assert watcher.trading is True and labels(root) == ["开盘前"]

    other = pooled(tmp_path / "other")
    watcher, clock, fetcher = start(other, "09:30:00", calendar=None)
    fetcher.frozen = {s: datetime(2026, 12, 29, 15, 0, 3) for s in feed.SOURCES}
    until(watcher, clock, "09:44:57")
    assert watcher.trading is None and not watcher.finished
    assert turn(watcher, clock) is None
    assert watcher.trading is False and watcher.finished and labels(other) == []
    left = day_state.peek(other)
    assert (left.phase, left.alive) == ("休市", "2026-12-30T09:45:00")


def test_a_holiday_found_from_the_quotes_is_saved_even_if_that_takes_a_second_try(tmp_path, monkeypatch):
    root = pooled(tmp_path)
    watcher, clock, fetcher = start(root, "09:44:57", calendar=None)
    fetcher.frozen = {s: datetime(2026, 12, 29, 15, 0, 3) for s in feed.SOURCES}
    turn(watcher, clock)
    flaky_saves(monkeypatch, {1})
    assert watcher.step() == loop.POLL_S and watcher.finished and watcher.trading is False
    clock.tick(3)
    assert watcher.step() is None and day_state.peek(root).phase == "休市"


def test_a_calendar_refreshed_during_the_day_changes_which_local_bars_count_as_fresh(tmp_path):
    root = make_root(tmp_path)
    save_bars(root, "000333", bars(FLAT, end=date(2026, 12, 28)))
    watcher, clock, fetcher = start(root, "14:40:00", calendar=None)
    fetcher.quotes = {"000333": quote("000333", 10.20, 10.0)}
    turn(watcher, clock)
    assert "1 只的本地行情没更新到 12 月 29 日" in lines(root, "开盘前")[0]
    days = sorted(WEEKDAYS)
    MarketStore(root / "data" / "market").save_calendar(days, [d for d in days if d != PREV])
    until(watcher, clock, "14:45:00")
    assert lines(root, "尾盘预判")[0] == "按现价收盘，信号池会出 1 个信号。"


class Done(Exception):
    pass


def run(root, clock, fetcher, sleep=None, **kw):
    said = []
    code = loop.run(root, fetcher=fetcher, clock=clock, echo=said.append,
                    sleep=sleep or (lambda seconds: clock.tick(3)), **kw)
    return code, said


def test_run_goes_round_until_the_confirmation_then_exits_and_lets_go_of_the_lock(tmp_path):
    root = pooled(tmp_path)
    clock, fetcher = Clock("15:04:51"), FakeFetcher()
    taken = []

    def sleep(seconds):
        taken.append(filelock.is_taken(day_state.lock_path(root)))
        clock.tick(3)

    code, said = run(root, clock, fetcher, sleep)
    assert code == 0 and taken and all(taken)
    assert not filelock.is_taken(day_state.lock_path(root))
    assert said[0] == f"15:04:51 开始盯盘，提醒记在 {alerts.log_path(root, TODAY)}"
    assert said[-1] == "15:05:00 今天盯完了。"
    assert said[1:-1] == [f"15:05:00 收盘确认 {text}" for text in lines(root, "收盘确认")]


def test_run_keeps_going_until_the_confirmation_is_really_in_the_log(tmp_path):
    root = pooled(tmp_path)
    clock, fetcher = Clock("15:04:57"), FakeFetcher()
    log = alerts.log_path(root, TODAY)
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        if len(naps) == 1:
            log.mkdir(parents=True)
        if len(naps) == 3:
            log.rmdir()
        clock.tick(3)

    code, said = run(root, clock, fetcher, sleep)
    assert code == 0 and said[-1] == "15:05:06 今天盯完了。"
    [trouble] = [row for row in said if "出错" in row]
    assert trouble.startswith("15:05:00 这一圈出错了，3 秒后接着转：IsADirectoryError")
    assert labels(root) == ["收盘确认"] * 2 and day_state.peek(root).done == ["close"]


def test_a_log_that_stays_unwritable_is_said_every_minute_and_the_day_is_given_up_after_1530(tmp_path):
    root = pooled(tmp_path)
    clock = Clock("15:04:57")
    log = alerts.log_path(root, TODAY)
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        if len(naps) == 1:
            log.mkdir(parents=True)
        clock.tick(3)

    code, said = run(root, clock, FakeFetcher(), sleep)
    assert code == 1 and said[-1] == "15:30:00 一直出错，今天不再试了。"
    assert said[1].startswith("15:05:00 这一圈出错了，3 秒后接着转：IsADirectoryError")
    again = [row[:13] for row in said if "还在出错" in row]
    assert again[:2] == ["15:06:00 还在出错", "15:07:00 还在出错"] and len(again) == 25
    assert not filelock.is_taken(day_state.lock_path(root))


def test_failures_with_good_rounds_in_between_do_not_add_up_to_giving_up(tmp_path):
    root = pooled(tmp_path)

    class Flaky(FakeFetcher):
        rounds = 0

        def fetch(self, symbols, clock):
            self.rounds += 1
            if self.rounds % 2:
                raise RuntimeError("boom")
            return super().fetch(symbols, clock)

    fetcher = Flaky()
    fetcher.frozen = {s: datetime(2026, 12, 30, 14, 59, 0) for s in feed.SOURCES}
    code, said = run(root, Clock("15:28:00"), fetcher)
    assert code == 0 and said[-1] == "15:30:03 今天盯完了。"
    failed = [row[:8] for row in said if "这一圈出错了" in row]
    assert len(failed) > loop.LAST_TRIES and failed[-1] == "15:30:00"
    assert lines(root, "收盘确认")[0] == "收盘价取不到，今天没法确认。"


def test_run_gets_the_days_state_saved_before_it_exits(tmp_path, monkeypatch):
    root = pooled(tmp_path)
    flaky_saves(monkeypatch, {2, 3, 4})
    code, said = run(root, Clock("15:04:57"), FakeFetcher())
    assert code == 0 and said[-1] == "15:05:09 今天盯完了。"
    assert [row for row in said if "出错" in row] == ["15:05:00 这一圈出错了，3 秒后接着转：OSError: disk full"]
    assert labels(root) == ["收盘确认"] * 2 and day_state.peek(root).done == ["close"]
    code, said = run(root, Clock("15:20:00"), FakeFetcher())
    assert said == ["15:20:00 今天已经盯完了，收盘确认记过了。"]


def test_a_state_file_that_never_saves_does_not_keep_the_program_from_exiting(tmp_path, monkeypatch):
    root = pooled(tmp_path)
    flaky_saves(monkeypatch, set(range(2, 100)))
    code, said = run(root, Clock("15:04:57"), FakeFetcher())
    assert code == 0 and said[-1] == "15:06:03 今天盯完了。"


def test_run_leaves_no_worker_behind(tmp_path, monkeypatch):
    root = pooled(tmp_path)
    made = []
    real = loop.Watcher.__init__

    def remembered(self, *args, **kw):
        real(self, *args, **kw)
        made.append(self)

    monkeypatch.setattr(loop.Watcher, "__init__", remembered)
    run(root, Clock("15:04:57"), FakeFetcher())
    [watcher] = made
    with pytest.raises(RuntimeError):
        watcher._workers.submit(print)


def test_a_second_copy_does_not_start(tmp_path):
    root = pooled(tmp_path)
    fd = filelock.take(day_state.lock_path(root))
    try:
        code, said = run(root, Clock("10:00:00"), FakeFetcher())
    finally:
        os.close(fd)
    assert code == 1 and said == ["已经有一个盯盘程序在跑，这一个不启动。"]
    assert labels(root) == []


def test_run_on_a_weekend_says_the_market_is_closed(tmp_path):
    root = pooled(tmp_path)
    fetcher = FakeFetcher()
    code, said = run(root, Clock("10:00:00", day=date(2026, 12, 26)), fetcher)
    assert (code, said) == (0, ["10:00:00 今天休市，不盯。"])
    assert fetcher.asked == []


def test_run_on_a_holiday_nobody_told_it_about_finds_out_from_the_quotes(tmp_path):
    root = pooled(tmp_path)
    clock, fetcher = Clock("09:44:51"), FakeFetcher()
    fetcher.frozen = {s: datetime(2026, 12, 29, 15, 0, 3) for s in feed.SOURCES}
    code, said = run(root, clock, fetcher)
    assert code == 0 and said[-1] == "09:45:00 今天休市，不盯。"
    assert labels(root) == []


def test_run_after_the_days_confirmation_says_it_is_done(tmp_path):
    root = pooled(tmp_path)
    run(root, Clock("15:04:57"), FakeFetcher())
    fetcher = FakeFetcher()
    code, said = run(root, Clock("15:20:00"), fetcher)
    assert (code, said) == (0, ["15:20:00 今天已经盯完了，收盘确认记过了。"])
    assert fetcher.asked == []


def test_a_round_that_blows_up_is_said_once_and_the_watch_goes_on(tmp_path, capsys):
    root = pooled(tmp_path)

    class Flaky(FakeFetcher):
        def fetch(self, symbols, clock):
            if len(self.asked) in (1, 2):
                self.asked.append(())
                raise RuntimeError("boom")
            return super().fetch(symbols, clock)

    code, said = run(root, Clock("15:04:48"), Flaky())
    assert code == 0 and said[-1] == "15:05:00 今天盯完了。"
    assert [s for s in said if "出错" in s] == ["15:04:51 这一圈出错了，3 秒后接着转：RuntimeError: boom"]
    assert "RuntimeError: boom" in capsys.readouterr().err


def test_a_program_left_running_overnight_starts_the_next_day_afresh(tmp_path):
    root = pooled(tmp_path)
    clock, fetcher = Clock("14:00:00"), FakeFetcher()
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        if len(naps) == 2:
            clock.now = datetime(2026, 12, 31, 9, 0)
        elif len(naps) > 3:
            raise Done
        else:
            clock.tick(3)

    with pytest.raises(Done):
        run(root, clock, fetcher, sleep)
    assert not filelock.is_taken(day_state.lock_path(root))
    assert day_state.peek(root).day == "2026-12-31"
    assert labels(root) == ["开盘前"] and labels(root, date(2026, 12, 31)) == []


def test_a_stop_ends_the_run_at_the_next_nap_and_lets_go_of_the_lock(tmp_path):
    root = pooled(tmp_path)
    clock, fetcher = Clock("10:00:00"), FakeFetcher()
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        clock.tick(3)
        if len(naps) == 2:
            hold.put(root, clock())

    code, said = run(root, clock, fetcher, sleep)
    assert code == 0 and len(naps) == 2 and len(fetcher.asked) == 2
    assert said[-1] == "10:00:06 面板上按了“停止”，今天不盯了。"
    assert not filelock.is_taken(day_state.lock_path(root))
    assert hold.on(root, TODAY)


def test_a_stop_at_lunch_does_not_wait_out_the_half_minute_nap(tmp_path):
    root = pooled(tmp_path)
    clock = Clock("12:00:00")
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        clock.tick(seconds)
        hold.put(root, clock())

    code, said = run(root, clock, FakeFetcher(), sleep)
    assert code == 0 and naps == [loop.POLL_S]
    assert said[-1] == "12:00:03 面板上按了“停止”，今天不盯了。"


def test_a_long_nap_is_taken_in_short_pieces_that_add_up(tmp_path):
    root = pooled(tmp_path)
    clock = Clock("12:00:00")
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        clock.tick(seconds)
        if len(naps) == 10:
            raise Done

    with pytest.raises(Done):
        run(root, clock, FakeFetcher(), sleep)
    assert max(naps) <= loop.POLL_S and sum(naps) == pytest.approx(loop.IDLE_S, abs=0.5)


def test_started_by_the_panel_on_a_day_already_stopped_it_does_not_watch(tmp_path):
    root = pooled(tmp_path)
    hold.put(root, datetime(2026, 12, 30, 9, 50))
    fetcher = FakeFetcher()
    code, said = run(root, Clock("10:00:00"), fetcher, by_panel=True)
    assert (code, said) == (0, ["10:00:00 今天手动停过，不盯。"])
    assert fetcher.asked == [] and hold.on(root, TODAY) and day_state.peek(root) is None
    assert not filelock.is_taken(day_state.lock_path(root))


def test_started_by_hand_it_watches_whatever_was_stopped_before_and_clears_the_stop(tmp_path):
    root = pooled(tmp_path)
    hold.put(root, datetime(2026, 12, 30, 9, 50))
    code, said = run(root, Clock("15:04:57"), FakeFetcher())
    assert code == 0 and said[-1] == "15:05:00 今天盯完了。"
    assert not hold.on(root, TODAY)


def test_a_second_copy_that_finds_one_running_leaves_the_stop_alone(tmp_path):
    root = pooled(tmp_path)
    hold.put(root, datetime(2026, 12, 30, 9, 50))
    fd = filelock.take(day_state.lock_path(root))
    try:
        code, said = run(root, Clock("10:00:00"), FakeFetcher())
    finally:
        os.close(fd)
    assert code == 1 and hold.on(root, TODAY)


def test_a_stop_from_yesterday_does_not_keep_the_panel_from_starting_it_today(tmp_path):
    root = pooled(tmp_path)
    hold.put(root, datetime(2026, 12, 29, 14, 0))
    code, said = run(root, Clock("15:04:57"), FakeFetcher(), by_panel=True)
    assert code == 0 and said[-1] == "15:05:00 今天盯完了。"


def test_run_reads_the_clock_that_is_current_when_it_is_called(tmp_path, monkeypatch):
    from quant import watch
    root = pooled(tmp_path)
    monkeypatch.setattr(watch, "now", lambda: datetime(2026, 12, 26, 10, 0))
    said = []
    assert loop.run(root, fetcher=FakeFetcher(), echo=said.append, sleep=lambda seconds: None) == 0
    assert said == ["10:00:00 今天休市，不盯。"]
