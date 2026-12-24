from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import streamlit as st

import guide
import mine_ui
import stops_ui
import theme
import ui
from quant import market
from quant.market import breadth, live, session, sources, trend, turnover
from quant.market.session import Calendar, Decision, State, TradeDay
from quant.market.store import MarketStore
from quant.market.trend import ButtonState as B
from quant.report import charts, fmt, minicharts
from quant.runner import process, progress


def _store() -> MarketStore:
    return ui.market_store()


class _Uncached(Exception):
    """在缓存函数里抛它，这一轮就不进 st.cache_data（抛异常时什么都不存），下次刷新会重试。
    正常返回的话，失败的一轮会被钉住 25 / 600 秒。调用方接住后照用 .snap，日 K 失败时它是 None。
    """

    def __init__(self, snap: live.LiveSnapshot | None) -> None:
        super().__init__()
        self.snap = snap


def _round(allow_cross_day: bool, hint: date | None) -> live.LiveSnapshot:
    snap = live.fetch_round(live.HTTP_GET, market.now(), hint, live.STORE, allow_cross_day)
    if not snap.source_ok or snap.quotes is None or snap.quotes.fallback:
        raise _Uncached(snap)
    return snap


@st.cache_data(ttl=session.SHORT_TTL_S, show_spinner=False)
def _round_short(allow_cross_day: bool, hint: date | None) -> live.LiveSnapshot:
    return _round(allow_cross_day, hint)


@st.cache_data(ttl=session.LONG_TTL_S, show_spinner=False)
def _round_long(allow_cross_day: bool, hint: date | None) -> live.LiveSnapshot:
    return _round(allow_cross_day, hint)


def _snapshot(decision: Decision, hint: date | None) -> live.LiveSnapshot:
    fn = _round_short if decision.cache_ttl == session.SHORT_TTL_S else _round_long
    try:
        return fn(session.allow_cross_day(decision.state), hint)
    except _Uncached as e:
        return e.snap


DECISION_KEY = "home_decision"


def _remembered_decision(cal: Calendar | None) -> Decision:
    """优先用上一轮的判定：没有日历时 _decide(None) 只会是「未知」，
    交易时段会放行跨日旧值，休市日会走 25 秒的短缓存。
    """
    raw = st.session_state.get(DECISION_KEY)
    if raw:
        try:
            return Decision(State(raw[0]), int(raw[1]), int(raw[2]))
        except (ValueError, TypeError, IndexError):
            pass
    return _decide(None, cal)[0]


def _calendar() -> Calendar | None:
    return _store().load_calendar()


def _decide(snap: live.LiveSnapshot | None, cal: Calendar | None) -> tuple[Decision, TradeDay]:
    now = market.now()
    ok = bool(snap and snap.source_ok)
    src = snap.trade_date if ok else None
    td = session.trade_day(now.date(), cal, ok, src, now.time())
    return session.decide(now, td), td


def _hint(cal: Calendar | None) -> date | None:
    now = market.now()
    # 第一个参数（本轮源日期）只能给 None：传上一轮的日期会直接原样返回，日历永远用不上。
    return session.expected_trade_day(None, cal, now.time(),
                                      live.STORE.last_trade_date, today=now.date())


def _status(decision: Decision, snap: live.LiveSnapshot) -> str:
    text = guide.HOME_STATE_TEXT[decision.state.value]
    q = snap.quotes
    m = snap.minutes.get("sh000001")
    has_points = bool(m and m.points)
    kind = session.stamp_kind(decision.state)
    if kind == "date":
        if snap.trade_date:
            text += f" · {snap.trade_date.isoformat()}"
    elif kind == "minute":
        if has_points:
            text += f" · {m.points[-1][0]:%H:%M}"
        elif q is not None and q.ts is not None:
            text += f" · {q.ts:%H:%M}"
    elif q is not None and q.ts is not None:
        text += f" · {q.ts:%H:%M:%S}"
    last_point = datetime.combine(m.trade_date, m.points[-1][0]) if has_points else None
    stale = session.is_stale(market.now(), decision.state, last_point, q.ts if q else None)
    return theme.status_line(text, running=session.is_live(decision.state),
                             extra=guide.HOME_STALE if stale else "")


def _fallback_note(block: live.Block) -> str:
    if not block.fallback or block.ts is None:
        return ""
    ts = block.ts
    if block.trade_date == market.now().date():
        stamp = f"{ts:%H:%M}"
    else:
        stamp = f"{fmt.cn_month_day(ts)} {ts:%H:%M}"
    return guide.HOME_FALLBACK.format(stamp=stamp)


def _index_cards(snap: live.LiveSnapshot, status: str) -> None:
    st.html(theme.section(guide.HOME_INDEX_TITLE, status, help=guide.HOME_SECTION_HELP["index"]))
    if snap.quotes is None:
        st.caption(guide.HOME_UNAVAILABLE)
        return
    if note := _fallback_note(snap.quotes):
        st.caption(note)
    quotes = snap.quotes.value
    for col, (code, name) in zip(st.columns(len(market.INDEXES)), market.INDEXES):
        q = quotes[code]
        m = snap.minutes.get(code)
        pts = [(i, p) for i, (_, p) in enumerate(m.points)] if m else []
        img = minicharts.sparkline(pts, q.prev_close) if pts else None
        sub = (f"{q.change:+.2f}", f"{q.pct:+.2f}%")
        col.html(theme.stat_card(name, f"{q.price:.2f}", sub=sub, color=fmt.signed_color(q.change),
                                 img=img))


def _turnover(snap: live.LiveSnapshot) -> None:
    q = snap.quotes
    if q is None:
        return
    quotes = q.value
    sh_wan, sz_wan = quotes["sh000001"].amount_wan, quotes["sz399001"].amount_wan
    if sh_wan <= 0 or sz_wan <= 0:
        return
    now = market.now()
    today = now.date()
    trade_date = snap.trade_date or today
    ts = q.ts.time() if q.ts else None
    prev, pct_ok = _prev_day(trade_date, quotes, q.source, now, today)
    st.caption(turnover.line(now, today, trade_date, sh_wan + sz_wan, ts, prev, pct_ok),
               help=guide.HOME_TURNOVER_HELP)


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def _klines(trade_date: date, settled: bool):
    """两个参数在函数体里用不到，只当缓存键：换交易日要重取，收盘定格后要再取一次做口径检查。"""
    sh = sources.fetch(live.HTTP_GET, sources.tencent_kline_url("sh000001"),
                       lambda raw: sources.parse_tencent_kline(raw, "sh000001"))
    sz = sources.fetch(live.HTTP_GET, sources.tencent_kline_url("sz399001"),
                       lambda raw: sources.parse_tencent_kline(raw, "sz399001"))
    if not (sh.ok and sz.ok):
        raise _Uncached(None)
    return sh.value, sz.value


def _prev_day(trade_date: date, quotes, source: str, now: datetime, today: date):
    settled = turnover.settled(now, trade_date, today)
    try:
        sh, sz = _klines(trade_date, settled)
    except _Uncached:
        return None, None
    prev = turnover.previous_day(sh, sz, trade_date)
    pct_ok = None
    if settled and source == "tencent":
        pct_ok = turnover.consistent(sh, sz, trade_date, quotes["sh000001"].amount_wan,
                                     quotes["sz399001"].amount_wan)
    return prev, pct_ok


INTERVAL_KEY = "home_interval"
RERUN_GUARD = "home_rerun_guard"


def _render_live(expected_interval: int, expected_key: str) -> None:
    cal = _calendar()
    hint = _hint(cal)
    snap = _snapshot(_remembered_decision(cal), hint)
    decision, _ = _decide(snap, cal)
    if not session.allow_cross_day(decision.state):
        snap = live.without_cross_day(snap, market.now().date())
    st.session_state[DECISION_KEY] = (decision.state.value, decision.interval_s, decision.cache_ttl)
    st.session_state[INTERVAL_KEY] = decision.interval_s
    if decision.interval_s != expected_interval or _job_key() != expected_key:
        # 每次定时刷新最多整页重跑一次：重跑后那轮碰巧取数失败，判定会翻回去，没有这道闸就是死循环。
        if not st.session_state.get(RERUN_GUARD):
            st.session_state[RERUN_GUARD] = True
            st.rerun()
    st.session_state.pop(RERUN_GUARD, None)
    _index_cards(snap, _status(decision, snap))
    _turnover(snap)
    _breadth_and_thermo(snap, decision)


@st.fragment(run_every=f"{session.LIVE_INTERVAL_S}s")
def _live_30(expected_key: str) -> None:
    _render_live(session.LIVE_INTERVAL_S, expected_key)


@st.fragment(run_every=f"{session.TICK_INTERVAL_S}s")
def _live_60(expected_key: str) -> None:
    _render_live(session.TICK_INTERVAL_S, expected_key)


def _page_interval() -> int:
    """优先用行情区上一轮判出的间隔：没有日历时 _decide(None) 只会是「未知」，休市日会一直选回 30 秒那个。"""
    remembered = st.session_state.get(INTERVAL_KEY)
    if remembered in (session.LIVE_INTERVAL_S, session.TICK_INTERVAL_S):
        return remembered
    return _decide(None, _calendar())[0].interval_s


def _job_key() -> str:
    """跨过收盘数据就绪时刻时会变：按钮区不在行情 fragment 里，靠它触发整页重跑才会刷新。"""
    return "ready" if market.breadth_ready(market.now()) else "early"


def _breadth_and_thermo(snap: live.LiveSnapshot, decision: Decision) -> None:
    left, right = st.columns([1.4, 1])
    with left:
        _distribution(snap, decision)
    with right:
        _thermometer(snap)


def _distribution(snap: live.LiveSnapshot, decision: Decision) -> None:
    b = snap.breadth
    scope = b.scope if b is not None else ""
    tip = ""
    if b is not None and isinstance(b.value, sources.Distribution):
        closed = session.sealed_at_close(decision.state, b.trade_date, market.now().date())
        sealed = guide.HOME_SEALED_CLOSE if closed else guide.HOME_SEALED_INTRADAY
        tip = guide.HOME_SECTION_HELP["dist"].format(sealed=sealed)
    st.html(theme.section(guide.HOME_DIST_TITLE, theme.pill(scope, "idle") if scope else "",
                          help=tip))
    if b is None:
        st.caption(guide.HOME_UNAVAILABLE)
        return
    if note := _fallback_note(b):
        st.caption(note)
    v = b.value
    up_label, flat_label, down_label = guide.HOME_COUNT_LABELS
    up, flat, down = v.up, v.flat, v.down
    st.html(f'<div class="qd-card-sub">'
            f'<span class="qd-up">{up_label} {up}</span> · {flat_label} {flat} · '
            f'<span class="qd-down">{down_label} {down}</span></div>')
    st.html(theme.stat_card("", "", img=minicharts.ratio_bar(up, flat, down)))
    if isinstance(v, sources.Distribution):
        st.html(theme.stat_card("", "", img=minicharts.histogram(v.buckets)))
    else:
        st.caption(guide.HOME_COUNTS_ONLY)


THERMO_HELP_ALIGN = "end"


def _thermometer(snap: live.LiveSnapshot) -> None:
    st.html(theme.section(guide.HOME_THERMO_TITLE, theme.pill(guide.HOME_THERMO_PILL, "idle")))
    t = snap.thermo
    if t is None:
        st.caption(guide.HOME_UNAVAILABLE)
        return
    if note := _fallback_note(t):
        st.caption(note)
    v: live.Thermo = t.value
    denom = v.zt_tc + v.zb_tc
    rate = fmt.MISSING if denom == 0 else f"{100 * v.zb_tc / denom:.1f}%"
    lbc = fmt.MISSING if v.max_lbc is None else guide.HOME_LBC.format(n=v.max_lbc)
    labels, tips = guide.HOME_THERMO_LABELS, guide.HOME_HELP
    c1, c2 = st.columns(2)
    c1.html(theme.stat_card(labels["limit_up"], str(v.limit_up), color=fmt.UP,
                            help=tips["limit_up"], help_align=THERMO_HELP_ALIGN))
    c2.html(theme.stat_card(labels["limit_down"], str(v.limit_down), color=fmt.DOWN,
                            help=tips["limit_down"], help_align=THERMO_HELP_ALIGN))
    c3, c4 = st.columns(2)
    c3.html(theme.stat_card(labels["zb_rate"], rate, note=guide.HOME_ZB_COUNT.format(n=v.zb_tc),
                            help=tips["zb_rate"], help_align=THERMO_HELP_ALIGN))
    c4.html(theme.stat_card(labels["max_lbc"], lbc, help=tips["max_lbc"], help_align=THERMO_HELP_ALIGN))


def _first_run_hint() -> None:
    if not process.has_ever_run(ui.RUNS_DIR):
        st.page_link(ui.page_ref("guide"), label="第一次用？先看「使用说明」",
                     icon=":material/menu_book:", help=guide.guide_page("guide").lead)


def _holding_notices(ledger: mine_ui.Ledger | None) -> None:
    if ledger is None:
        ui.notice_card([(theme.notice(guide.STOP_LEDGER_UNREADABLE), "positions",
                         guide.STOP_LEDGER_LINK, ":material/account_balance_wallet:")])
        return
    held = [h for h in ledger.held if h.stop]
    ui.notice_card(stops_ui.notice_rows(held, breach_link=stops_ui.HOLDINGS_LINK,
                                        behind=guide.STOP_PRICES_BEHIND))


TREND_WINDOWS = ((20, "above20", "n20"), (60, "above60", "n60"), (200, "above200", "n200"))
TREND_HELP_ALIGN = ("start", "start", "end", "end")


def _trend_cards(ms: MarketStore) -> None:
    table = ms.load_breadth()
    if table is None or table.empty:
        st.html(theme.section(guide.HOME_TREND_TITLE))
        return
    asof = pd.Timestamp(table["date"].iloc[-1]).date()
    have, cal, gaps = set(ms.snapshot_dates()), ms.load_calendar(), ms.permanent_gaps()
    late = mine_ui.measure(asof, cal)
    pill = f'{theme.pill(guide.HOME_TREND_ASOF.format(day=asof), "idle")} {mine_ui.lag_pill(late)}'
    st.html(theme.section(guide.HOME_TREND_TITLE, pill, help=guide.HOME_SECTION_HELP["trend"],
                          help_wide=True))
    last = table.iloc[-1]
    cols = st.columns(4)

    def draw(col, card: str) -> None:
        col.html(theme.stale(card) if late.old else card)

    for i, (col, (n, above, denom)) in enumerate(zip(cols, TREND_WINDOWS)):
        label = guide.HOME_ABOVE_MA.format(n=n)
        tip = dict(help=guide.HOME_HELP["above_ma"].format(n=n), help_align=TREND_HELP_ALIGN[i])
        if last[denom] == 0:
            draw(col, theme.stat_card(label, fmt.MISSING, note=_shortfall_note(n, asof, cal, have, gaps), **tip))
            continue
        pct = 100 * last[above] / last[denom]
        draw(col, theme.stat_card(label, f"{pct:.1f}%", sub=f"{int(last[above])}/{int(last[denom])}", **tip))
    hl_tip = dict(help=guide.HOME_HELP["high_low"], help_align=TREND_HELP_ALIGN[3])
    if last["n_hl"] == 0:
        note = _shortfall_note(breadth.HIGH_LOW_WINDOW, asof, cal, have, gaps)
        draw(cols[3], theme.stat_card(guide.HOME_HIGH_LOW, fmt.MISSING, note=note, **hl_tip))
    else:
        draw(cols[3], theme.stat_card(guide.HOME_HIGH_LOW, f"{int(last['new_high'])} / {int(last['new_low'])}",
                                      sub=guide.HOME_HL_TOTAL.format(n=int(last["n_hl"])), **hl_tip))
    _trend_chart(table)


def _trend_chart(table: pd.DataFrame) -> None:
    span = st.radio(guide.HOME_TREND_SPAN_LABEL, list(charts.BREADTH_SPANS), horizontal=True,
                    key="home_trend_span", format_func=lambda k: charts.BREADTH_SPANS[k][0])
    st.plotly_chart(charts.breadth_chart(table, charts.BREADTH_SPANS[span][1]), width="stretch",
                    config={"displayModeBar": False, "displaylogo": False})


def _shortfall_note(n: int, asof: date, cal: Calendar | None, have: set[date], gaps: set[date]) -> str:
    s = trend.shortfall(n, asof, cal, have, gaps)
    if s.kind == "gap":
        return guide.HOME_TREND_GAP.format(days="、".join(d.isoformat() for d in s.gap_days), n=s.count)
    return guide.HOME_TREND_SHORT.format(n=s.count)


def _job_area(ms: MarketStore) -> None:
    state, busy, broken, message = None, None, False, ""
    try:
        state = process.read_state("market_breadth", ui.RUNS_DIR)
        busy = process.any_running(ui.RUNS_DIR)
    except RuntimeError as e:
        broken, message = True, str(e)
    running = state is not None and state.status == process.RUNNING
    now = market.now()
    data = dict(snapshot_dates=ms.snapshot_dates(), calendar=ms.load_calendar(),
                permanent=ms.permanent_gaps(), now=now, ready=market.BREADTH_READY,
                window=market.WINDOW_TRADING_DAYS)
    bstate = trend.button_state(
        state_broken=broken, running=running,
        busy_other=bool(busy) and busy != "market_breadth",
        last_failed=state is not None and state.status == process.FAILED, **data)
    if bstate is B.BROKEN:
        st.error(message)
        return
    if bstate is B.RUNNING:
        # 运行中也把停下之后会出现的开始按钮画在这一行最右端（点不了）。不占住这个位置的话，
        # 任务一停它就落到停止按钮原来的地方，顺手再点一下又起了一趟。
        idle = trend.button_state(state_broken=False, running=False, busy_other=False,
                                  last_failed=False, **data)
        prog = progress.parse_market_breadth(process.read_log(state))
        detail = ui.running_row(state, prog, stop_key="home_breadth_stop",
                                trailing=lambda: _start_button(idle, disabled=True))
        if detail:
            st.caption(detail)
        return
    if bstate is B.BUSY_OTHER:
        st.caption(guide.HOME_TREND_BUSY)
        return
    if bstate in (B.FAILED_START, B.FAILED_UPDATE):
        log = process.read_log(state)
        st.caption(progress.parse_market_breadth(log).extras.get("错误") or guide.HOME_JOB_FAILED)
        with st.expander(guide.HOME_LOG_TITLE):
            st.code(log or guide.HOME_LOG_EMPTY, language="text", height=ui.LOG_BOX_HEIGHT)
    if bstate is B.NOT_READY:
        st.caption(guide.HOME_TREND_NOT_READY.format(day=fmt.cn_month_day(now)))
        return
    if _start_row(bstate):
        ui.start_job("market_breadth", {})


def _start_row(bstate: B) -> bool:
    if _start_label(bstate) is None:
        return False
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        if bstate is B.NEVER:
            st.caption(guide.HOME_TREND_NEVER)
        return _start_button(bstate)


def _start_label(bstate: B) -> tuple[str, str] | None:
    if bstate in (B.NEVER, B.FAILED_START):
        return guide.HOME_BTN_START, "home_breadth_start"
    if bstate in (B.UPDATE, B.FAILED_UPDATE):
        return guide.HOME_BTN_UPDATE, "home_breadth_update"
    return None


def _start_button(bstate: B, *, disabled: bool = False) -> bool:
    found = _start_label(bstate)
    if found is None:
        return False
    label, key = found
    return st.button(label, key=key, icon=":material/play_arrow:", disabled=disabled,
                     help=guide.JOB_HELP["market_breadth"])


@st.fragment(run_every=ui.AUTO_REFRESH_S)
def _job_live(was_busy: str) -> None:
    ms = _store()
    _job_area(ms)
    try:
        busy = process.any_running(ui.RUNS_DIR) or ""
    except RuntimeError:
        busy = was_busy
    if busy != was_busy:
        st.rerun()


@st.fragment
def _job_idle(was_busy: str) -> None:
    _job_area(_store())


def page_home() -> None:
    ui.page_head("市场概览")
    _first_run_hint()
    ledger = mine_ui.load_ledger()
    _holding_notices(ledger)
    mine_ui.section(ledger, _calendar())
    key = _job_key()
    (_live_30 if _page_interval() == session.LIVE_INTERVAL_S else _live_60)(key)
    ms = _store()
    _trend_cards(ms)
    try:
        busy = process.any_running(ui.RUNS_DIR) or ""
    except RuntimeError:
        busy = ""
    (_job_live if busy else _job_idle)(busy)
