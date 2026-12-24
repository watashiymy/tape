import dataclasses
import json
import os
import re
import sys
from datetime import datetime, time, timedelta

import pytest
import streamlit as st
from streamlit.runtime.scriptrunner_utils.script_run_context import ScriptRunContext
from streamlit.testing.v1 import AppTest

from quant import market
from quant.market import live, session, sources
from quant.market.sources import FetchError
from quant.runner import jobs, process
from tests.conftest import (FIXTURES_MARKET, app_module, copy_app, element_path, element_slot,
                            fixture_http_get, path_to_element, sits_on_the_right)

HOME = "市场概览"
TENCENT_QUOTES, SINA_QUOTES = "qt.gtimg.cn/q=", "hq.sinajs.cn"


def _htmls(at):
    return [b for e in at.get("html") if not (b := e.proto.body).lstrip().startswith("<style>")]


def _status(at) -> str:
    status = [h for h in _htmls(at) if 'class="qd-status"' in h]
    assert status, "状态条没画出来"
    return status[0]


def _captions(at) -> list[str]:
    return [c.value for c in at.caption]


def _section_tip(at, title: str) -> str:
    heads = [h for h in _htmls(at) if f'class="qd-section">{title}' in h]
    assert len(heads) == 1, f"「{title}」小标题应恰有一个: {heads}"
    if 'class="qd-help-tip">' not in heads[0]:
        return ""
    return heads[0].split('class="qd-help-tip">', 1)[1].split("</span></span>", 1)[0]


def _turnover_lines(at) -> list[str]:
    return [t for t in _captions(at) + [m.value for m in at.markdown] if t.startswith("两市成交额")]


def _home(tmp_path):
    return AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()


def _fixture_day():
    return market.now().date()  # conftest 把时钟冻结在录制日的 19:30


def _next_weekday(day):
    d = day + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _freeze(monkeypatch, when: datetime) -> None:
    monkeypatch.setattr(market, "now", lambda: when)


def _kill(*fragments):
    def http_get(url, headers=None):
        if any(f in url for f in fragments):
            raise FetchError("down")
        return fixture_http_get(url, headers)
    return http_get


def _auto_rerun_spy(monkeypatch) -> list[float]:
    """AppTest 不会按 run_every 定时重跑，只能在发给前端的消息里看挂的是几秒。"""
    seen: list[float] = []
    real = ScriptRunContext.enqueue

    def spy(self, msg):
        if msg.WhichOneof("type") == "auto_rerun":
            seen.append(msg.auto_rerun.interval)
        return real(self, msg)
    monkeypatch.setattr(ScriptRunContext, "enqueue", spy)
    return seen


def _fallback_parts() -> tuple[str, str]:
    head, tail = app_module("guide").HOME_FALLBACK.split("{stamp}")
    return head, tail


def test_the_home_page_head_renders_without_switching_pages(tmp_path):
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    heads = [e.proto.body for e in at.get("html") if 'class="qd-head"' in e.proto.body]
    assert len(heads) == 1, heads
    assert f'class="qd-title">{HOME}<' in heads[0], heads[0]


def test_opening_the_home_page_starts_no_process(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(process, "start", lambda *a, **k: calls.append(a))
    at = AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run()
    assert not at.exception, at.exception
    assert calls == []


def test_home_opens_without_touching_baostock(tmp_path, monkeypatch):
    from quant.data import baostock_provider
    monkeypatch.setattr(baostock_provider.BaostockProvider, "__enter__",
                        lambda self: pytest.fail("首页打开时连了 baostock"))
    assert not _home(tmp_path).exception


def test_home_renders_six_index_cards_from_the_recording(tmp_path):
    at = _home(tmp_path)
    assert not at.exception, at.exception
    cards = [h for h in _htmls(at) if 'class="qd-card"' in h]
    names = [n for _, n in market.INDEXES]
    assert all(any(n in c for c in cards) for n in names), names
    assert all("<svg" not in h for h in _htmls(at)), "内联 svg 会被 st.html 删掉"
    assert any('qd-card-img' in c for c in cards), "指数卡片要有分时小图"


def test_all_sources_down_shows_unavailable_not_zero(tmp_path, monkeypatch):
    def dead(url, headers=None):
        raise FetchError("down")
    monkeypatch.setattr(live, "HTTP_GET", dead)
    at = _home(tmp_path)
    assert not at.exception
    body = " ".join(_htmls(at)) + " ".join(_captions(at))
    assert "暂不可用" in body and "0.00" not in body


def test_fallback_after_a_day_change_is_stamped_with_the_date(tmp_path, monkeypatch):
    day = _fixture_day()
    at = _home(tmp_path)
    assert not at.exception, at.exception
    st.cache_data.clear()
    monkeypatch.setattr(live, "HTTP_GET", _kill(TENCENT_QUOTES, SINA_QUOTES))
    _freeze(monkeypatch, datetime.combine(day + timedelta(days=1), time(10, 0)))
    at.run()
    assert not at.exception, at.exception
    head, tail = _fallback_parts()
    notes = [c for c in _captions(at) if c.startswith(head) and c.endswith(tail)]
    assert notes, _captions(at)
    stamp = notes[0][len(head):len(notes[0]) - len(tail)]
    assert re.fullmatch(rf"{day.month} 月 {day.day} 日 \d{{2}}:\d{{2}}", stamp), stamp


def test_trading_hours_never_show_a_previous_days_value(tmp_path, monkeypatch):
    day = _fixture_day()
    nxt = _next_weekday(day)
    # 先渲染一次让 live.STORE 记下录制日的值，之后只清缓存、不清它：没有旧值可捡的话，这条测试必过。
    at = _home(tmp_path)
    assert not at.exception, at.exception
    st.cache_data.clear()
    real = sources.parse_tencent_minute
    monkeypatch.setattr(sources, "parse_tencent_minute",
                        lambda raw, code: dataclasses.replace(real(raw, code), trade_date=nxt))
    monkeypatch.setattr(live, "HTTP_GET", _kill(TENCENT_QUOTES, SINA_QUOTES))
    _freeze(monkeypatch, datetime.combine(nxt, time(10, 15)))
    allow_args = []
    real_round = live.fetch_round

    def spy(http_get, now, hint, store, allow_cross_day):
        allow_args.append(allow_cross_day)
        return real_round(http_get, now, hint, store, allow_cross_day)
    monkeypatch.setattr(live, "fetch_round", spy)
    at.run()
    assert not at.exception, at.exception
    assert "交易中" in _status(at)
    assert allow_args and allow_args[-1] is False, allow_args
    head, _ = _fallback_parts()
    assert not [c for c in _captions(at) if c.startswith(head)], _captions(at)
    assert "暂不可用" in " ".join(_captions(at))


def test_unknown_to_trading_on_the_same_interval_drops_the_previous_days_fallback(tmp_path, monkeypatch):
    day = _fixture_day()
    nxt = _next_weekday(day)
    # 先渲染一次让 live.STORE 记下录制日的值，之后只清缓存、不清它：没有旧值可捡的话，这条测试必过。
    assert not _home(tmp_path).exception
    st.cache_data.clear()
    real = sources.parse_tencent_minute
    monkeypatch.setattr(sources, "parse_tencent_minute",
                        lambda raw, code: dataclasses.replace(real(raw, code), trade_date=nxt))
    monkeypatch.setattr(live, "HTTP_GET", _kill(TENCENT_QUOTES, SINA_QUOTES))
    _freeze(monkeypatch, datetime.combine(nxt, time(10, 0)))
    calls = {"n": 0}
    real_round = live.fetch_round

    def counting(*a, **k):
        calls["n"] += 1
        return real_round(*a, **k)
    monkeypatch.setattr(live, "fetch_round", counting)
    # 要开新会话：旧会话的 session_state 记着上一轮的判定，走不到「未知 → 交易中」。
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert calls["n"] == 1  # 两种状态同为 30 秒档，不会整页重跑
    assert "交易中" in _status(at)
    head, _ = _fallback_parts()
    assert not [c for c in _captions(at) if c.startswith(head)], _captions(at)
    cards = [h for h in _htmls(at) if 'class="qd-card"' in h]
    names = [n for _, n in market.INDEXES]
    assert not any(n in c for c in cards for n in names), cards
    assert app_module("guide").HOME_UNAVAILABLE in _captions(at)


def test_status_line_shows_closed_with_the_data_date(tmp_path):
    at = _home(tmp_path)
    status = _status(at)
    assert "已收盘" in status and _fixture_day().isoformat() in status
    assert "qd-pill-idle" in status
    assert status.startswith('<div class="qd-section">指数行情'), "状态说的是指数行情，要写在它的小标题里"


def test_unknown_state_shows_the_data_date_not_a_clock_time(tmp_path, monkeypatch):
    day = _fixture_day()
    # 9:20 还没到判休市的截止时刻，又没有日历，状态才是「未知」。
    _freeze(monkeypatch, datetime.combine(_next_weekday(day), time(9, 20)))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    status = _status(at)
    assert "状态未知" in status and day.isoformat() in status
    assert not re.search(r"\d{2}:\d{2}:\d{2}", status), status
    assert "qd-pill-idle" in status


def test_saturday_is_closed_and_never_marked_stale(tmp_path, monkeypatch):
    day = _fixture_day()
    saturday = day + timedelta(days=(5 - day.weekday()) % 7)
    # 10:15 在平日是交易时段：只看时钟的写法会误报「数据延迟」，换成收盘后的时刻就测不出来。
    _freeze(monkeypatch, datetime.combine(saturday, time(10, 15)))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert "休市" in _status(at)
    assert "数据延迟" not in " ".join(_htmls(at))


def test_trading_with_a_lagging_minute_series_is_marked_stale(tmp_path, monkeypatch):
    _freeze(monkeypatch, datetime.combine(_fixture_day(), time(10, 15)))
    real = sources.parse_tencent_minute

    def early(raw, code):
        m = real(raw, code)
        return dataclasses.replace(m, points=tuple(p for p in m.points if p[0] <= time(10, 0)))
    monkeypatch.setattr(sources, "parse_tencent_minute", early)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    status = _status(at)
    assert "交易中" in status and "数据延迟" in status


def test_cold_start_at_noon_shows_the_morning_close_not_unavailable(tmp_path, monkeypatch):
    _freeze(monkeypatch, datetime.combine(_fixture_day(), time(12, 0)))
    at = _home(tmp_path)
    assert not at.exception
    assert "午间休市" in _status(at)
    body = " ".join(_htmls(at))
    assert "暂不可用" not in body and any('class="qd-card"' in h for h in _htmls(at))


def test_turnover_line_after_close_names_two_full_days(tmp_path):
    at = _home(tmp_path)
    line = _turnover_lines(at)[0]
    assert "全天" in line and "截至" not in line
    assert "%" in line


def test_turnover_before_the_close_cutoff_has_no_percentage(tmp_path, monkeypatch):
    _freeze(monkeypatch, datetime.combine(_fixture_day(), time(15, 10)))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    line = _turnover_lines(at)[0]
    assert "全天" in line and "%" not in line


def test_turnover_from_the_sina_fallback_has_no_percentage(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "HTTP_GET", _kill(TENCENT_QUOTES))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    line = _turnover_lines(at)[0]
    assert "全天" in line and "%" not in line


def test_turnover_is_not_rendered_when_one_side_is_zero(tmp_path, monkeypatch):
    real = sources.parse_tencent_quotes

    def zero_sh(raw, codes):
        quotes = real(raw, codes)
        quotes["sh000001"] = dataclasses.replace(quotes["sh000001"], amount_wan=0)
        return quotes
    monkeypatch.setattr(sources, "parse_tencent_quotes", zero_sh)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert _turnover_lines(at) == []


def test_a_failed_kline_fetch_is_retried_on_the_next_run(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "HTTP_GET", _kill("newfqkline"))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    line = _turnover_lines(at)[0]
    assert " · " not in line and "%" not in line
    monkeypatch.setattr(live, "HTTP_GET", fixture_http_get)
    at.run()  # 故意不清缓存：失败的结果若进了缓存，这里就不会重取
    assert not at.exception, at.exception
    assert "%" in _turnover_lines(at)[0]


def test_trading_hours_use_the_30s_fragment(tmp_path, monkeypatch):
    intervals = _auto_rerun_spy(monkeypatch)
    _freeze(monkeypatch, datetime.combine(_fixture_day(), time(10, 15)))
    at = _home(tmp_path)
    assert not at.exception
    status = _status(at)
    assert "交易中" in status and "qd-pill-running" in status
    assert "数据延迟" not in status
    assert at.session_state["home_interval"] == session.LIVE_INTERVAL_S
    assert intervals and intervals[-1] == session.LIVE_INTERVAL_S


def test_holiday_without_calendar_converges_instead_of_looping(tmp_path, monkeypatch):
    intervals = _auto_rerun_spy(monkeypatch)
    _freeze(monkeypatch, datetime.combine(_fixture_day() + timedelta(days=1), time(10, 0)))
    calls = {"n": 0}
    real = live.fetch_round

    def counting(*a, **k):
        calls["n"] += 1
        return real(*a, **k)
    monkeypatch.setattr(live, "fetch_round", counting)
    at = _home(tmp_path)
    assert not at.exception
    assert "休市" in _status(at)
    assert calls["n"] == 2  # 没有日历：取数前判「未知」走 30 秒档，拿到数据判「休市」换 60 秒档，共取两次
    assert at.session_state["home_interval"] == session.TICK_INTERVAL_S
    assert intervals and intervals[-1] == session.TICK_INTERVAL_S


def test_a_failed_round_after_the_rerun_does_not_loop(tmp_path, monkeypatch):
    _freeze(monkeypatch, datetime.combine(_fixture_day() + timedelta(days=1), time(10, 0)))
    calls = {"n": 0}
    real = live.fetch_round

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            return live.LiveSnapshot(fetched_at=market.now(), trade_date=None, source_ok=False,
                                     sh_status=None)
        return real(*a, **k)
    monkeypatch.setattr(live, "fetch_round", flaky)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert "状态未知" in _status(at)
    # 第二次取到失败的一轮，判定翻回 30 秒档；每一跳至多整页重跑一次，所以仍是 2。
    assert calls["n"] == 2
    at.run()
    assert not at.exception, at.exception
    assert "休市" in _status(at) and calls["n"] <= 4


def test_cache_entries_have_no_spinner():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "app" / "pages_home.py").read_text("utf-8")
    decorators = [ln for ln in src.splitlines() if "@st.cache_data(" in ln]
    assert len(decorators) >= 3, decorators
    assert all("show_spinner=False" in ln for ln in decorators), decorators


def test_distribution_block_counts_add_up_to_the_histogram(tmp_path):
    at = _home(tmp_path)
    htmls = _htmls(at)
    body = " ".join(htmls) + " ".join(_captions(at))
    assert any("涨跌分布" in h for h in htmls)
    assert "上涨" in body and "下跌" in body and "平盘" in body
    assert body.count('qd-card-img') >= 7, "6 张指数小图 + 1 幅分布柱状图（+ 比例条）"
    assert "沪深京 A 股，不含 ST 与停牌股" in body


def _card(at, label: str) -> str:
    cards = [h for h in _htmls(at) if f'<div class="qd-card-label">{label}<' in h]
    assert len(cards) == 1, (label, cards)
    return cards[0]


def _card_value(card: str) -> str:
    m = re.search(r'<div class="qd-card-value"[^>]*>([^<]*)</div>', card)
    assert m, card
    return m.group(1)


def _card_note(card: str) -> str:
    m = re.search(r'<div class="qd-card-note">([^<]*)</div>', card)
    return m.group(1) if m else ""


def test_thermometer_shows_four_readings_and_a_dash_for_zero_division(tmp_path, monkeypatch):
    at = _home(tmp_path)
    body = " ".join(_htmls(at))
    for label in ("涨停", "跌停", "炸板率", "最高连板"):
        assert label in body
    fenbu = {k: v for item in json.loads((FIXTURES_MARKET / "em_fenbu.bin").read_bytes())["data"]["fenbu"]
             for k, v in item.items()}
    assert fenbu["11"] != fenbu["-11"], "两档相等的话，涨停/跌停对调也看不出来"
    assert _card_value(_card(at, "涨停")) == str(fenbu["11"])
    assert _card_value(_card(at, "跌停")) == str(fenbu["-11"])

    def empty_pools(url, headers=None):
        if "Pool" in url:
            return b'{"rc":0,"data":{"tc":0,"pool":[],"qdate":"20260924"}}'
        return fixture_http_get(url, headers)
    monkeypatch.setattr(live, "HTTP_GET", empty_pools)
    st.cache_data.clear()
    live.STORE.reset()
    at2 = _home(tmp_path)
    body2 = " ".join(_htmls(at2)) + " ".join(_captions(at2))
    # 涨停池是空的、分布却有涨停家数，两边对不上，整块判「暂不可用」。
    assert "暂不可用" in body2 and "0.0%" not in body2


def test_thermometer_zb_rate_is_a_dash_when_pools_are_legitimately_empty(tmp_path, monkeypatch):
    import json
    fixtures = FIXTURES_MARKET
    fenbu = json.loads((fixtures / "em_fenbu.bin").read_bytes())
    for item in fenbu["data"]["fenbu"]:
        if "11" in item:
            item["11"] = 0
        if "0" in item:
            item["0"] += 52  # +11 档原有的 52 只挪到这里，合计不变
    zero_fenbu = json.dumps(fenbu).encode()
    empty_pool = b'{"rc":0,"data":{"tc":0,"pool":[]}}'

    def http_get(url, headers=None):
        if "getTopicZDFenBu" in url:
            return zero_fenbu
        if "Pool" in url:
            return empty_pool
        return fixture_http_get(url, headers)
    monkeypatch.setattr(live, "HTTP_GET", http_get)
    st.cache_data.clear()
    live.STORE.reset()
    at = _home(tmp_path)
    assert not at.exception, at.exception
    body = " ".join(_htmls(at)) + " ".join(_captions(at))
    assert "暂不可用" not in body
    assert "0.0%" not in body
    assert "—" in body


def test_fenbu_down_falls_back_to_tencent_counts_with_its_own_scope(tmp_path, monkeypatch):
    def no_fenbu(url, headers=None):
        if "getTopicZDFenBu" in url:
            raise FetchError("down")
        return fixture_http_get(url, headers)
    monkeypatch.setattr(live, "HTTP_GET", no_fenbu)
    at = _home(tmp_path)
    body = " ".join(_htmls(at)) + " ".join(_captions(at))
    assert "沪深 A 股，含 ST，停牌计入平盘" in body
    assert "上涨" in body and "暂不可用" in body


def test_bucket_note_says_sealed_at_close_after_close_and_now_intraday(tmp_path, monkeypatch):
    g = app_module("guide")
    at = _home(tmp_path)
    tip = _section_tip(at, g.HOME_DIST_TITLE)
    assert "收盘封住" in tip and "23 档" in tip, tip
    assert not [c for c in _captions(at) if "区间按涨跌幅" in c], _captions(at)
    frozen = datetime.combine(_fixture_day(), time(10, 15))
    _freeze(monkeypatch, frozen)
    st.cache_data.clear()
    live.STORE.reset()
    at2 = _home(tmp_path)
    assert "封住涨停/跌停" in _section_tip(at2, g.HOME_DIST_TITLE)


def test_bucket_note_follows_the_datas_day_before_the_open(tmp_path, monkeypatch):
    day = _fixture_day()
    _freeze(monkeypatch, datetime.combine(_next_weekday(day), time(9, 0)))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert "已收盘" not in _status(at)
    tip = _section_tip(at, app_module("guide").HOME_DIST_TITLE)
    assert "区间按涨跌幅绝对值划分" in tip and "收盘封住" in tip, tip


def _fake_run(root, status, log="", exit_code=None, job="market_breadth"):
    runs = root / "output" / "runs"
    (runs / "logs").mkdir(parents=True, exist_ok=True)
    lp = runs / "logs" / f"{job}_x.log"
    lp.write_text(log, encoding="utf-8")
    (runs / f"{job}.json").write_text(json.dumps({
        "script": job, "run_id": "x", "pid": os.getpid(),
        "argv": [sys.executable, "-u", jobs.JOBS[job].script], "log_path": str(lp),
        "started_at": "2026-09-24T19:00:00", "status": status, "exit_code": exit_code,
        "finished_at": None if status == "running" else "2026-09-24T19:05:00"}), encoding="utf-8")


def _keys(at) -> set[str]:
    return {b.key for b in at.button}


def test_never_prepared_shows_the_explanation_and_a_start_button(tmp_path):
    at = _home(tmp_path)
    assert "home_breadth_start" in _keys(at), "从没准备过 → 「开始准备」"
    assert any("第一次准备需要" in c.value for c in at.caption)


def test_the_prepare_button_sits_right_of_the_sentence_about_the_wait(tmp_path):
    at = _home(tmp_path)
    g = app_module("guide")
    said, button = element_path(at, "home_breadth_start")[-1].children.values()
    assert getattr(said, "type", "") == "caption" and said.value == g.HOME_TREND_NEVER
    assert button.key == "home_breadth_start"
    assert sits_on_the_right(at, "home_breadth_start")
    # 按比例分的窄栏在窄屏上会把按钮挤成两行，所以外面不许有分栏。
    assert not [n for n in element_path(at, "home_breadth_start") if getattr(n, "type", "") == "column"]


def test_stop_never_turns_into_start_under_the_cursor_on_the_home_page(tmp_path):
    log = "待补 310 天\n[57/310] 2026-06-30 5220 行 用时 18.4s\n"
    _fake_run(tmp_path, "running", log=log)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    # 这一区在页面最底下：任务一停页面变短、内容整体下移，把停止和开始上下错开也防不住误点，
    # 只能放在同一行，开始按钮始终排在最后。
    row = element_path(at, "home_breadth_stop")[-1]
    assert [getattr(e, "key", None) or getattr(e, "type", "") for e in row.children.values()] == \
        ["progress", "home_breadth_stop", "home_breadth_start"], "一行：进度、停止、开始（点不了）"
    assert at.button(key="home_breadth_start").disabled, "运行中开始按钮留在原位、点不了"
    assert not at.button(key="home_breadth_stop").disabled
    for key in ("home_breadth_stop", "home_breadth_start"):
        assert sits_on_the_right(at, key), key
    row_while_running = element_slot(at, "home_breadth_start")[:-1]

    _fake_run(tmp_path, "stopped", log=log, exit_code=-15)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert "home_breadth_stop" not in _keys(at)
    assert not at.button(key="home_breadth_start").disabled
    assert element_slot(at, "home_breadth_start")[:-1] == row_while_running, \
        "任务停下前后，开始按钮所在的那一行不许换位置"
    after = element_path(at, "home_breadth_start")[-1]
    assert list(after.children.values())[-1].key == "home_breadth_start", "开始按钮仍是那一行的最后一个"


def test_a_running_update_keeps_the_update_button_in_place(tmp_path):
    _breadth_fixture(tmp_path, 70)
    _fake_run(tmp_path, "running", log="待补 3 天\n[1/3] 2026-09-22 5220 行 用时 18.4s\n")
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert {"home_breadth_stop", "home_breadth_update"} <= _keys(at) and "home_breadth_start" not in _keys(at)
    assert at.button(key="home_breadth_update").disabled
    row = element_path(at, "home_breadth_stop")[-1]
    assert list(row.children.values())[-1].key == "home_breadth_update"


def test_a_failed_start_on_the_home_page_is_reported_outside_the_button_row(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise RuntimeError("另一个任务抢先了")
    monkeypatch.setattr(process, "start", refuse)
    at = _home(tmp_path)
    at = at.button(key="home_breadth_start").click().run()
    assert not at.exception, at.exception
    errors = [e for e in at.error if "启动失败" in e.value]
    assert len(errors) == 1, [e.value for e in at.error]
    row = element_path(at, "home_breadth_start")[-1]
    assert not [n for n in path_to_element(at, errors[0]) if n is row], "报错落在了按钮那一行里"


def test_the_home_page_keeps_its_notes_in_help_dots_not_in_plain_sight(tmp_path):
    _breadth_fixture(tmp_path, 70)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    g = app_module("guide")
    shown = "\n".join(_captions(at))
    for gone in ("门户网站", "区间按涨跌幅", "上半幅", "把全部股票按涨跌幅"):
        assert gone not in shown, f"首页又常驻着一句说明：{gone}"
    assert "延迟" in _section_tip(at, g.HOME_INDEX_TITLE)
    assert "23 档" in _section_tip(at, g.HOME_DIST_TITLE)
    assert "上半幅" in _section_tip(at, g.HOME_TREND_TITLE)


def test_the_distribution_dot_is_gone_when_there_is_no_chart_to_explain(tmp_path, monkeypatch):
    def no_fenbu(url, headers=None):
        if "getTopicZDFenBu" in url:
            raise FetchError("down")
        return fixture_http_get(url, headers)
    monkeypatch.setattr(live, "HTTP_GET", no_fenbu)
    at = _home(tmp_path)
    assert _section_tip(at, app_module("guide").HOME_DIST_TITLE) == ""


def test_running_shows_progress_and_stop(tmp_path):
    _fake_run(tmp_path, "running", log="待补 310 天\n[57/310] 2026-06-30 5220 行 用时 18.4s\n")
    at = _home(tmp_path)
    assert {"home_breadth_stop", "home_breadth_start"} <= _keys(at)
    assert at.button(key="home_breadth_start").disabled and not at.button(key="home_breadth_stop").disabled
    bars = [e.proto.text for e in at.get("progress")]
    assert any("57/310" in t for t in bars), bars
    assert any("已用" in c for c in _captions(at)), _captions(at)


def test_failed_first_run_shows_the_error_and_still_offers_start(tmp_path):
    _fake_run(tmp_path, "failed", log="待补 3 天\n补数失败：交易日历不完整（日历为空）\n", exit_code=2)
    at = _home(tmp_path)
    assert "home_breadth_start" in _keys(at)
    texts = [c.value for c in at.caption] + [e.value for e in at.error]
    assert any("交易日历不完整" in t for t in texts)


def test_up_to_date_shows_only_the_date_in_the_title(tmp_path):
    from quant.market.store import MarketStore
    import pandas as pd
    ms = MarketStore(tmp_path / "data" / "market")
    day = market.now().date()
    days = pd.date_range(day.replace(day=1), day + pd.Timedelta(days=40)).date
    ms.save_calendar(days, {day})
    ms.save_snapshot(day, pd.DataFrame({"code": ["sh.600000"], "close": [1.0], "preclose": [1.0],
                                        "tradestatus": [1], "isST": [0]}))
    ms.save_breadth(pd.DataFrame({"date": [day], "above20": [1], "n20": [2], "above60": [0], "n60": [0],
                                  "above200": [0], "n200": [0], "new_high": [0], "new_low": [0], "n_hl": [0]}))
    at = _home(tmp_path)
    assert not ({"home_breadth_start", "home_breadth_update"} & _keys(at))
    body = " ".join(_htmls(at)) + " ".join(c.value for c in at.caption)
    # 状态条一次，趋势宽度标题旁一次
    assert body.count(day.isoformat()) == 2, body
    assert "还差约" in body, "60/200 日线历史不足要说清缺多少天"


def _market_store(tmp_path):
    from quant.market.store import MarketStore
    return MarketStore(tmp_path / "data" / "market")


def _weekdays_until(last, k):
    out, d = [], last
    while len(out) < k:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


# (代码, 每天涨跌幅)：两只天天涨、一只天天跌，所以站上均线的是 2/3。
TREND_CODES = (("sh.600000", 0.01), ("sh.600001", -0.01), ("sz.000001", 0.02))


def _breadth_fixture(tmp_path, k, *, skip=(), permanent=()):
    """快照只到夹具日的前一个交易日，夹具日自己的还没有，页面应判成缺一天。
    skip：整天缺快照的日子；permanent：登记成永久缺口的日子。返回 (store, 有快照的日子)。
    """
    import pandas as pd
    from quant.market import breadth
    from quant.market.store import SNAPSHOT_COLUMNS
    ms = _market_store(tmp_path)
    day = _fixture_day()
    days = _weekdays_until(day - timedelta(days=1), k)
    cal_days = list(pd.date_range(days[0], day + timedelta(days=30)).date)
    ms.save_calendar(cal_days, [d for d in cal_days if d.weekday() < 5])
    snaps = {}
    for i, d in enumerate(days):
        if d in skip:
            continue
        rows = [(code, 10 * (1 + step) ** i, 10 * (1 + step) ** max(i - 1, 0), 1, 0)
                for code, step in TREND_CODES]
        snaps[d] = pd.DataFrame(rows, columns=SNAPSHOT_COLUMNS)
        ms.save_snapshot(d, snaps[d])
    for d in permanent:
        # 两个不同的日子各失败一次才算永久缺口，同一天失败两次只记一次。
        ms.record_failure(d, day - timedelta(days=100))
        ms.record_failure(d, day - timedelta(days=99))
    ms.save_breadth(breadth.compute(snaps, days + [day]))
    return ms, [d for d in days if d not in skip]


def test_missing_days_older_than_the_window_do_not_block_up_to_date(tmp_path, monkeypatch):
    import pandas as pd
    monkeypatch.setattr(market, "WINDOW_TRADING_DAYS", 3)
    ms = _market_store(tmp_path)
    day = _fixture_day()
    window_days = _weekdays_until(day - timedelta(days=1), 10)
    cal_days = list(pd.date_range(window_days[0] - timedelta(days=10), day + timedelta(days=30)).date)
    ms.save_calendar(cal_days, [*window_days, cal_days[-1]])
    for d in window_days[-3:]:
        ms.save_snapshot(d, pd.DataFrame({"code": ["sh.600000"], "close": [1.0], "preclose": [1.0],
                                           "tradestatus": [1], "isST": [0]}))
    ms.save_breadth(pd.DataFrame({"date": [window_days[-1]], "above20": [1], "n20": [1], "above60": [0],
                                  "n60": [0], "above200": [0], "n200": [0], "new_high": [0], "new_low": [0],
                                  "n_hl": [0]}))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert not ({"home_breadth_start", "home_breadth_update"} & _keys(at))


def test_trend_cards_date_and_shortfall_come_from_days_with_data(tmp_path):
    k = 22
    _, days = _breadth_fixture(tmp_path, k)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    body = " ".join(_htmls(at))
    assert f"收盘数据截至 {days[-1].isoformat()}" in body
    assert f"收盘数据截至 {_fixture_day().isoformat()}" not in body
    card20 = _card(at, "站上 20 日线")
    assert re.fullmatch(r"\d+\.\d%", _card_value(card20)), card20
    assert "2/3" in card20
    card60 = _card(at, "站上 60 日线")
    assert _card_value(card60) == "—"
    assert f"还差约 {60 - k} 天的收盘数据" in card60, card60
    assert f"还差约 {250 - k} 天的收盘数据" in _card(at, "52 周新高 / 新低")
    assert "home_breadth_update" in _keys(at)


def test_trend_card_names_the_permanent_gap_inside_its_lookback(tmp_path):
    k = 22
    # 缺口之后已有 5 个交易日的数据，20 日窗口还要再等 15 个。
    gap = _weekdays_until(_fixture_day() - timedelta(days=1), k)[-6]
    _breadth_fixture(tmp_path, k, skip={gap}, permanent={gap})
    at = _home(tmp_path)
    assert not at.exception, at.exception
    card20 = _card(at, "站上 20 日线")
    assert _card_value(card20) == "—"
    assert f"数据源缺 {gap.isoformat()} 的数据，还需约 15 个交易日" in card20, card20


def test_trend_block_has_numbers_only_cards_and_one_chart_with_a_span_switch(tmp_path):
    import json
    from quant.report import charts
    _breadth_fixture(tmp_path, 70)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    for label in ("站上 20 日线", "站上 60 日线", "站上 200 日线", "52 周新高 / 新低"):
        assert "qd-card-img" not in _card(at, label), label
    assert "qd-card-note" not in _card(at, "站上 20 日线"), "有数的卡片不再有「近 N 个交易日」注脚"
    assert "还差约" in _card_note(_card(at, "站上 200 日线")), "「—」的卡片仍写缺多少天"
    g = app_module("guide")
    assert g.HOME_HELP["above_ma"].format(n=20) in _card(at, "站上 20 日线")
    assert [name for _, name, _ in charts.BREADTH_LINES] == [g.HOME_ABOVE_MA.format(n=n) for n, _, _ in charts.BREADTH_LINES], \
        "图例名与卡片标签不许漂"
    r = at.radio(key="home_trend_span")
    assert r.options == [v[0] for v in charts.BREADTH_SPANS.values()] and r.value == "60"
    el = at.get("plotly_chart")
    assert len(el) == 1, "四张卡片下方恰一张图表"
    assert len(json.loads(el[0].proto.spec)["data"][0]["x"]) == 60
    assert "displayModeBar" in el[0].proto.config
    tip = _section_tip(at, g.HOME_TREND_TITLE)
    assert "上半幅" in tip and "下半幅" in tip and "不含 ST" in tip, tip
    assert "qd-help-wide" in [h for h in _htmls(at) if f'class="qd-section">{g.HOME_TREND_TITLE}' in h][0], \
        "两段话，要用宽档的提示框（窄档 15rem 会折成十几行）"
    assert not [c for c in _captions(at) if "上半幅" in c], _captions(at)
    trend_head = [h for h in _htmls(at) if f'class="qd-section">{g.HOME_TREND_TITLE}' in h][0]
    pill = trend_head.split('class="qd-section-pill">', 1)[1]
    assert "收盘数据截至" in pill and "不含 ST" not in pill, pill
    at = r.set_value("120").run()
    assert not at.exception, at.exception
    assert len(json.loads(at.get("plotly_chart")[0].proto.spec)["data"][0]["x"]) == 70
    assert at.radio(key="home_trend_span").value == "120"


def test_a_breadth_table_with_wrong_columns_degrades_only_that_block(tmp_path):
    import pandas as pd
    ms = _market_store(tmp_path)
    ms.save_breadth(pd.DataFrame({"date": [_fixture_day()], "whatever": [1]}))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert any('class="qd-section">趋势宽度' in h for h in _htmls(at))
    assert not [h for h in _htmls(at) if "站上 20 日线" in h]
    assert any(h.startswith('<div class="qd-card">') for h in _htmls(at)), "其余板块照常"
    assert at.get("plotly_chart") == [], "表读不出就没有图表"
    assert "home_trend_span" not in {r.key for r in at.radio}


def test_another_job_running_polls_the_button_area_every_two_seconds(tmp_path, monkeypatch):
    intervals = _auto_rerun_spy(monkeypatch)
    _fake_run(tmp_path, "running", log="开始扫描\n", job="market_scan")
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert app_module("guide").HOME_TREND_BUSY in _captions(at)
    assert not ({"home_breadth_start", "home_breadth_update", "home_breadth_stop"} & _keys(at))
    assert 2 in intervals, intervals


def test_before_ready_time_on_a_trading_day_says_when_to_update(tmp_path, monkeypatch):
    _breadth_fixture(tmp_path, 3)
    day = _fixture_day()
    _freeze(monkeypatch, datetime.combine(day, time(16, 0)))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    want = app_module("guide").HOME_TREND_NOT_READY.format(day=f"{day.month} 月 {day.day} 日")
    assert want in _captions(at), _captions(at)
    assert not ({"home_breadth_start", "home_breadth_update"} & _keys(at))


def test_a_missing_trading_day_offers_update(tmp_path):
    _breadth_fixture(tmp_path, 3)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert "home_breadth_update" in _keys(at) and "home_breadth_start" not in _keys(at)


def test_failed_update_shows_the_error_and_offers_update(tmp_path):
    import pandas as pd
    _market_store(tmp_path).save_snapshot(
        _fixture_day() - timedelta(days=1),
        pd.DataFrame({"code": ["sh.600000"], "close": [1.0], "preclose": [1.0], "tradestatus": [1], "isST": [0]}))
    _fake_run(tmp_path, "failed", exit_code=1,
              log="待补 1 天\n[1/1] 2026-09-03 跳过：重试后仍为 0 行\n"
                  "补数失败：2026-09-03 拿不到数据（已记录，再失败一次将不再重试）\n")
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert "home_breadth_update" in _keys(at) and "home_breadth_start" not in _keys(at)
    assert any("2026-09-03 拿不到数据" in c for c in _captions(at)), _captions(at)


def test_a_broken_state_file_shows_an_error_and_no_buttons(tmp_path):
    runs = tmp_path / "output" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "market_breadth.json").write_text("{", encoding="utf-8")
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert [e.value for e in at.error], "状态文件损坏要报错"
    assert not ({"home_breadth_start", "home_breadth_update", "home_breadth_stop"} & _keys(at))


THERMO_HELP = {"涨停": "limit_up", "跌停": "limit_down", "炸板率": "zb_rate", "最高连板": "max_lbc"}
TREND_HELP = {"站上 20 日线": ("above_ma", 20, False), "站上 60 日线": ("above_ma", 60, False),
              "站上 200 日线": ("above_ma", 200, True), "52 周新高 / 新低": ("high_low", None, True)}


def test_home_has_no_popover(tmp_path):
    _breadth_fixture(tmp_path, 22)
    at = _home(tmp_path)
    assert not at.exception, at.exception
    assert at.get("popover") == [], "带下拉箭头的「? ⌄」弹出框不该再出现"


def test_each_thermometer_card_explains_only_itself_and_opens_leftward(tmp_path):
    at = _home(tmp_path)
    tips = app_module("guide").HOME_HELP
    for label, key in THERMO_HELP.items():
        card = _card(at, label)
        assert tips[key] in card, label
        assert not [k for k in THERMO_HELP.values() if k != key and tips[k] in card], label
        assert "qd-help-end" in card, f"{label}：温度计整块在右栏，提示框要向左展开"


def test_each_trend_card_explains_only_itself_and_the_right_half_opens_leftward(tmp_path):
    _breadth_fixture(tmp_path, 22)  # 22 天：20 日线有数、其余是「—」，两种卡片都画到
    at = _home(tmp_path)
    assert not at.exception, at.exception
    help_ = app_module("guide").HOME_HELP
    texts = {label: (help_[key].format(n=n) if n else help_[key])
             for label, (key, n, _) in TREND_HELP.items()}
    for label, (_, _, end) in TREND_HELP.items():
        card = _card(at, label)
        assert texts[label] in card, label
        assert not [o for other, o in texts.items() if other != label and o in card], label
        assert ("qd-help-end" in card) is end, label
    assert "近 60 日均价" in _card(at, "站上 60 日线")
    assert "qd-card-sub" not in _card(at, "52 周新高 / 新低"), "「—」时不出「共 N 只」"


def test_high_low_card_shows_its_denominator_and_help(tmp_path):
    import pandas as pd
    ms = _market_store(tmp_path)
    day = _fixture_day()
    days = pd.date_range(day.replace(day=1), day + pd.Timedelta(days=40)).date
    ms.save_calendar(days, {day})
    ms.save_snapshot(day, pd.DataFrame({"code": ["sh.600000"], "close": [1.0], "preclose": [1.0],
                                        "tradestatus": [1], "isST": [0]}))
    ms.save_breadth(pd.DataFrame({"date": [day], "above20": [1], "n20": [2], "above60": [0], "n60": [0],
                                  "above200": [0], "n200": [0], "new_high": [36], "new_low": [104],
                                  "n_hl": [4922]}))
    at = _home(tmp_path)
    assert not at.exception, at.exception
    g = app_module("guide")
    card = _card(at, "52 周新高 / 新低")
    assert _card_value(card) == "36 / 104"
    assert g.HOME_HL_TOTAL.format(n=4922) in card
    assert g.HOME_HELP["high_low"] in card and "qd-help-end" in card


def test_index_cards_put_change_and_percent_on_two_lines(tmp_path):
    at = _home(tmp_path)
    for _, name in market.INDEXES:
        card = _card(at, name)
        assert card.count('class="qd-card-sub"') == 2, card
        assert " · " not in card, card


def test_the_start_button_carries_the_job_help(tmp_path):
    at = _home(tmp_path)
    assert at.button(key="home_breadth_start").help == app_module("guide").JOB_HELP["market_breadth"]


def test_the_start_button_is_words_plus_a_material_icon(tmp_path):
    at = _home(tmp_path)
    btn = at.button(key="home_breadth_start")
    assert (btn.label, btn.proto.icon) == (app_module("guide").HOME_BTN_START,
                                           ":material/play_arrow:")


def test_the_update_button_carries_the_job_help(tmp_path):
    _breadth_fixture(tmp_path, 22)
    at = _home(tmp_path)
    assert at.button(key="home_breadth_update").help == app_module("guide").JOB_HELP["market_breadth"]
