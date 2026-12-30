"""盯盘程序的一天：Watcher.step() 转一圈，run() 一圈一圈地转到收盘确认记完为止。"""
from __future__ import annotations

import os
import time as stopwatch
import traceback
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from quant import filelock, watch
from quant.data.cache import BarCache
from quant.data.pipeline import last_close
from quant.market import session
from quant.market.session import Calendar, TradeDay
from quant.market.sources import StockQuote
from quant.market.store import MarketStore
from quant.strategy import build_strategies, strategy_label
from quant.watch import alerts, feed, hold, tail, touch, watchlist, words
from quant.watch import state as day_state
from quant.watch.alerts import Alert, Center
from quant.watch.feed import Tick
from quant.watch.tail import Call
from quant.watch.watchlist import Watchlist

POLL_S = 3.0
IDLE_S = 30.0
LOST_AFTER_S = 60.0
STALE_S = 30.0  # 连续竞价时，一家的行情比现在旧这么多秒，就当这一家没取到
DOUBT_S = 9.0  # 两家对不上时最多等这么久，再对不上也照报
SAVE_EVERY_S = 10.0
RELOAD_EVERY_S = 10.0
REPEAT_S = 60.0
WARM_UP, FIRST_PRICE = time(9, 15), time(9, 25)
OPEN_AT, TAIL_AT, CLOSE_AT = time(9, 26), time(14, 45), time(15, 5)
GIVE_UP_AT = time(15, 30)
LAST_TRIES = 20  # 过了 15:30，刚启动或刚醒来的也再试这么多圈（一分钟），还取不到收盘价才放弃
SESSIONS = ((FIRST_PRICE, session.LUNCH_START), (session.LUNCH_END, session.CLOSE))

OPENED, TAILED, CLOSED = "open", "tail", "close"
STALE, MISSING, NO_QUOTE, HALTED, IDLE = "stale", "missing", "no_quote", "halted", "idle"
WAITING, AUCTION, WATCHING, LUNCH, SETTLING, DONE, HOLIDAY = (
    "等开盘", "集合竞价", "盯盘中", "午休", "等收盘价", "已收盘", "休市")


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def trading_seconds(since: datetime, until: datetime) -> float:
    """两个时刻之间有多少秒落在交易时段里。跨天的只算 until 那一天。"""
    day = until.date()
    since = max(since, datetime.combine(day, time.min))
    total = 0.0
    for first, last in SESSIONS:
        start, end = max(since, datetime.combine(day, first)), min(until, datetime.combine(day, last))
        total += max(0.0, (end - start).total_seconds())
    return total


def _stamp(got: feed.Feed) -> datetime | None:
    """这一家的行情走到哪一刻了：指数那一行和各只票里最新的那个时刻。"""
    seen = [q.ts for q in got.quotes.values()]
    if got.beat is not None:
        seen.append(got.beat)
    return max(seen, default=None)


def previous_day(day: date, calendar: Calendar | None) -> date:
    """上一个交易日。日历不够用时按工作日猜，长假后的第一天会猜晚。"""
    if calendar is not None and calendar.covers(day):
        found = calendar.previous_trading_day(day)
        if found is not None:
            return found
    guess = day - timedelta(days=1)
    while guess.weekday() >= 5:
        guess -= timedelta(days=1)
    return guess


class Book:
    """各只票今天之前的本地行情，读一次留着，文件变了才重读。"""

    def __init__(self, root: Path, day: date, prev_day: date) -> None:
        self._cache = BarCache(root / watchlist.CACHE)
        self._day, self._prev_day = day, prev_day
        self._kept: dict[str, tuple[tuple[int, ...], pd.DataFrame | None, str]] = {}

    def raw(self, symbol: str, start: date) -> tuple[pd.DataFrame | None, str]:
        """第二项不是空的，就是这只票算不了信号的原因。"""
        try:
            stamp = self._cache.stamp(symbol)
            kept = self._kept.get(symbol)
            if kept is None or kept[0] != stamp:
                kept = (stamp, *self._read(symbol, start))
                self._kept[symbol] = kept
        except Exception:
            # 一只票的本地文件坏了，只是这一只算不了信号；抛出去的话，开盘前那一条和止损都会被它挡住。
            return None, MISSING
        return kept[1], kept[2]

    def _read(self, symbol: str, start: date) -> tuple[pd.DataFrame | None, str]:
        bars = watchlist.past_bars(self._cache, symbol, self._day)
        try:
            covered = self._cache.load_meta(symbol).get("covered_start")
        except RuntimeError:
            covered = None
        # 历史没从头拉全的，算出来的信号和“信号跟踪”对不上，宁可不算。
        if bars is None or not covered or date.fromisoformat(covered) > start:
            return None, MISSING
        updated = last_close(bars).updated
        if updated is None or updated < self._prev_day:
            return None, STALE
        return bars, ""


class Watcher:
    def __init__(self, root: Path, day: date, *, fetcher: feed.Fetcher,
                 clock: Callable[[], datetime] = watch.now, calendar: Calendar | None = None,
                 echo: Callable[[str], None] | None = None, background: bool = True) -> None:
        self.root, self.day = root, day
        self.fetcher, self.clock, self.calendar = fetcher, clock, calendar
        self.state = day_state.load(root, day)
        self.center = Center(root, self.state, echo)
        self._echo = echo
        self.prev_day = previous_day(day, calendar)
        self.book = Book(root, day, self.prev_day)
        self._calendar_stamp = _calendar_stamp(root)
        self.list = Watchlist()
        self.finished = CLOSED in self.state.done
        started = clock()
        verdict = session.trade_day(day, calendar, False, None, started.time())
        self.trading: bool | None = {TradeDay.TRADING: True, TradeDay.NON_TRADING: False}.get(verdict)
        self._late = "" if self.state.started or started.time() < OPEN_AT else f"{started:%H:%M}"
        self._open_due = max(started, datetime.combine(day, OPEN_AT))
        self._last_step = day_state.moment(self.state.alive)
        self._last_ok = started
        self._signature: tuple[int, ...] | None = None
        self._listed_at: datetime | None = None
        self._saved_at: datetime | None = None
        self._saved_phase = self.state.phase
        self._doubt: dict[str, datetime] = {}
        self._quoted: dict[str, str] = {}
        self._job: Future | None = None
        self._logged = False
        self._gap_from: datetime | None = None
        self._gap_why = ""
        self._broken = ""
        self._close_tries = 0
        self._unsaved = False
        self._save_tries = 0
        self._limits: dict[str, tuple[float, float]] = {}
        self._stuck: datetime | None = None
        self._read_ok = {"ledger": False, "pool": False}
        self._trouble = {"ledger": "", "pool": ""}
        self._workers = ThreadPoolExecutor(max_workers=1) if background else None
        self.state.started = self.state.started or _iso(started)
        self.state.pid = os.getpid()

    def step(self) -> float | None:
        """转一圈，返回过多久再转；返回 None 是今天不用再转了。"""
        now = self.clock()
        if now.date() != self.day:
            return None
        if self.finished or self.trading is False:
            return self._settled(now)
        kept = (asdict(self.state), self.finished, self._last_step, self._gap_from, self._gap_why,
                self._close_tries)
        self._logged = False
        try:
            wait = self._turn(now)
        except Exception as e:
            # 提醒还没落进日志就出了错：这一圈当没转过，下一圈重来。不退回去的话，这条提醒就再也不记了。
            if not self._logged:
                (doc, self.finished, self._last_step, self._gap_from, self._gap_why,
                 self._close_tries) = kept
                for name, value in doc.items():
                    setattr(self.state, name, value)
            # 当没转过的那几圈，之后补报这段空当时要说是出了错，不是程序没在跑。
            self._broken = "" if self._logged else type(e).__name__
            raise
        self._broken = ""
        return wait

    def _settled(self, now: datetime) -> float | None:
        """今天不用再转了。最后那一次状态没存上的话再存几圈：没存上就退出，下次启动会把记过的再记一遍。"""
        if not self._unsaved or self._save_tries >= LAST_TRIES:
            return None
        self._save_tries += 1
        try:
            self._save(now, force=True)
        except OSError:
            return POLL_S
        return None

    def _turn(self, now: datetime) -> float | None:
        out: list[Alert] = []
        self._notice_gap(now, out)
        self.state.alive = _iso(now)
        self._refresh_list(now)
        if now.time() < WARM_UP:
            return self._rest(now, WAITING, WARM_UP, out)
        if session.LUNCH_START <= now.time() < session.LUNCH_END:
            return self._rest(now, LUNCH, session.LUNCH_END, out)
        tick = self.fetcher.fetch(self.list.symbols, self.clock)
        now = tick.at
        self._remember(tick)
        usable = self._usable(tick, now)
        self._count(usable)
        self._judge_day(tick, now)
        if self.trading is False:
            self.finished = True
            # 面板靠这个认出今天是休市，不然会把它当成“中途停了”。
            self.state.phase = HOLIDAY
            self._unsaved = True
            return self._settled(now)
        self._settle_gap(now, out)
        self._outage(now, tick, usable, out)
        moment = now.time()
        self.state.phase = (AUCTION if moment < FIRST_PRICE else
                            WATCHING if moment < session.CLOSE else SETTLING)
        if self.trading:
            done = self.state.done
            # 开盘前那一条等行情取到了再记；一分钟还取不到，就照实写取不到。
            waited = (now - self._open_due).total_seconds() >= LOST_AFTER_S
            if OPEN_AT <= moment < session.CLOSE and OPENED not in done and (usable or waited):
                out.append(self._opening(now, tick, usable))
                done.append(OPENED)
            if OPENED in done and moment < session.CLOSE:
                out.extend(self._touches(now, tick, usable))
            if TAIL_AT <= moment < session.CLOSE and TAILED not in done:
                self._tail(tick, usable, out)
            if moment >= CLOSE_AT and CLOSED not in done:
                self._close(now, tick, usable, out)
        self._flush(now, out)
        return None if self.finished else POLL_S

    def shutdown(self) -> None:
        if self._workers is not None:
            self._workers.shutdown(wait=False, cancel_futures=True)

    def _flush(self, now: datetime, out: Sequence[Alert]) -> None:
        sent = self.center.send(out, now) if out else []
        self._logged = True
        self._save(now, force=bool(sent) or self.finished)

    def _save(self, now: datetime, force: bool = False) -> None:
        due = self._saved_at is None or (now - self._saved_at).total_seconds() >= SAVE_EVERY_S
        if force or due or self._unsaved or self.state.phase != self._saved_phase:
            # 没存上的下一圈接着存，不等那十秒。
            self._unsaved = True
            day_state.save(self.root, self.state)
            self._unsaved = False
            self._saved_at, self._saved_phase = now, self.state.phase

    def _rest(self, now: datetime, phase: str, until: time, out: Sequence[Alert]) -> float:
        self.state.phase = phase
        self._flush(now, out)
        left = (datetime.combine(self.day, until) - now).total_seconds()
        return max(0.5, min(IDLE_S, left))

    def _notice_gap(self, now: datetime, out: list[Alert]) -> None:
        last, self._last_step = self._last_step, now
        if last is not None and (now - last).total_seconds() > LOST_AFTER_S:
            if self._gap_from is None:
                self._gap_from, self._gap_why = last, self._broken
            # 刚醒来、刚重启，网络多半还没连上：收盘价和开盘前那一条都重新等。
            self._close_tries = 0
            self._open_due = max(self._open_due, now)
        self._settle_gap(now, out)

    def _settle_gap(self, now: datetime, out: list[Alert]) -> None:
        """还认不出今天开不开市的时候先记着，认出来了再报。"""
        since = self._gap_from
        if since is None or self.trading is None:
            return
        self._gap_from = None
        if self.trading and not self.state.lost_since and trading_seconds(since, now) > LOST_AFTER_S:
            self.state.lost_since = _iso(since)
            why = (f"每一圈都出错（{self._gap_why}），没盯成" if self._gap_why
                   else "程序没在跑，多半是电脑睡了，或者程序停过")
            out.append(Alert(alerts.LOST, f"{since:%H:%M:%S} 之后{why}。"))

    def _refresh_list(self, now: datetime) -> None:
        due = self._listed_at is None or (now - self._listed_at).total_seconds() >= RELOAD_EVERY_S
        if not due:
            return
        self._listed_at = now
        if (stamp := _calendar_stamp(self.root)) != self._calendar_stamp:
            # 点过“更新”，日历可能补上了今天：上一个交易日要重新认，各只票的行情新不新也要重新看。
            self._calendar_stamp = stamp
            self.calendar = load_calendar(self.root) or self.calendar
            self.prev_day = previous_day(self.day, self.calendar)
            self.book = Book(self.root, self.day, self.prev_day)
        signature = watchlist.signature(self.root)
        if signature == self._signature:
            return
        self._signature = signature
        got = watchlist.load(self.root, self.day)
        # 盘中手改交易记录、改配置，会有读不出来的时候：沿用上一次读到的，止损不能因此悄悄停盯。
        if got.ledger_error and self._read_ok["ledger"]:
            got = replace(got, holdings=self.list.holdings, names=self.list.names | got.names)
        if got.pool_error and self._read_ok["pool"]:
            got = replace(got, pool=self.list.pool, rules=self.list.rules)
        self._say_trouble(now, "ledger", got.ledger_error, "交易记录", "止损", "盯")
        self._say_trouble(now, "pool", got.pool_error, "信号池", "尾盘预判", "算")
        self.list = got
        self.state.watching = {"holdings": len(self.list.holdings), "stops": len(self.list.stops),
                               "pool": len(self.list.pool)}

    def _say_trouble(self, now: datetime, part: str, error: str, what: str, job: str, verb: str) -> None:
        """只打在窗口里，不进日志；同一件事只说一次。"""
        was, self._trouble[part] = self._trouble[part], error
        self._read_ok[part] = self._read_ok[part] or not error
        if error == was or self._echo is None:
            return
        if not error:
            text = f"{what}读得出来了。"
        elif self._read_ok[part]:
            text = f"{what}读不出来（{error}），{job}先按上一次读到的{verb}。"
        else:
            text = f"{what}读不出来（{error}），{job}{verb}不了。"
        self._echo(f"{now:%H:%M:%S} {text}")

    def _usable(self, tick: Tick, now: datetime) -> tuple[str, ...]:
        """这一轮取到了、行情也还在走的来源。"""
        live = session.in_continuous_auction(now.time())
        out = []
        for source, got in tick.feeds.items():
            stamp = _stamp(got)
            if stamp is None:
                continue
            if self.trading and now.time() >= FIRST_PRICE and stamp.date() != self.day:
                continue
            if live and (now - stamp).total_seconds() > STALE_S:
                continue
            # 午休前后那几分钟不看行情新不新；中断时就停住没动的那一家，那几分钟里不算恢复。
            if self.state.lost_since and self._stuck is not None and stamp <= self._stuck:
                continue
            out.append(source)
        return tuple(out)

    def _count(self, usable: Sequence[str]) -> None:
        self.state.rounds += 1
        for source in feed.SOURCES:
            if source not in usable:
                self.state.misses[source] = self.state.misses.get(source, 0) + 1

    def _judge_day(self, tick: Tick, now: datetime) -> None:
        if self.trading is not None:
            return
        stamps = [stamp for got in tick.feeds.values() if (stamp := _stamp(got)) is not None]
        seen = max(stamps).date() if stamps else None
        verdict = session.trade_day(self.day, self.calendar, bool(stamps), seen, now.time())
        self.trading = {TradeDay.TRADING: True, TradeDay.NON_TRADING: False}.get(verdict)

    def _outage(self, now: datetime, tick: Tick, usable: Sequence[str], out: list[Alert]) -> None:
        if usable:
            if self.state.lost_since:
                since = day_state.moment(self.state.lost_since) or now
                lost = trading_seconds(since, now)
                self.state.lost_seconds += lost
                self.state.lost_since = ""
                out.append(Alert(alerts.BACK, f"断了 {words.span(lost)}。"))
            self._last_ok = now
            self.state.beat = _iso(now)
            return
        # 还认不出今天开不开市的时候不报：放假的日子行情本来就不动。
        if self.state.lost_since or not self.trading:
            return
        opened = FIRST_PRICE if now.time() < session.LUNCH_START else session.LUNCH_END
        since = max(self._last_ok, datetime.combine(self.day, opened))
        # 只数交易时间：收盘之后取不到行情不算中断，收盘确认那边自己会等、会放弃。
        if trading_seconds(since, now) > LOST_AFTER_S:
            self.state.lost_since = _iso(since)
            self._stuck = max((stamp for got in tick.feeds.values()
                               if (stamp := _stamp(got)) is not None and stamp.date() == self.day),
                              default=None)
            out.append(Alert(alerts.LOST, f"{since:%H:%M:%S} 起取不到行情：{self._why(tick)}。"))

    def _why(self, tick: Tick) -> str:
        parts = []
        for source in feed.SOURCES:
            label = feed.LABELS[source]
            got = tick.feeds.get(source)
            if got is None:
                parts.append(f"{label} {tick.errors.get(source, '没取到')}")
            elif (stamp := _stamp(got)) is not None and stamp.date() == self.day:
                parts.append(f"{label}的行情停在 {stamp:%H:%M:%S}")
            else:
                parts.append(f"{label}给的不是今天的行情")
        return "；".join(parts)

    def _quote(self, tick: Tick, symbol: str, usable: Sequence[str]) -> StockQuote | None:
        """今天的行情。哪一家给的还是前一天的那一行，不能拿来比止损、算信号。"""
        for source in usable:
            quote = tick.feeds[source].quotes.get(symbol)
            if quote is not None and quote.ts.date() == self.day:
                if quote.limit_up is None and (kept := self._limits.get(symbol)) is not None:
                    quote = replace(quote, limit_up=kept[0], limit_down=kept[1])
                return quote
        return None

    def _remember(self, tick: Tick) -> None:
        known = len(self.list.symbols)
        if len(self._quoted) >= known and len(self._limits) >= known:
            return
        for got in tick.feeds.values():
            for symbol, quote in got.quotes.items():
                # 行情里三个字的名字中间带空格。
                if name := "".join(quote.name.split()):
                    self._quoted.setdefault(symbol, name)
                # 涨跌停价只有腾讯给，一天里不变：记下来，哪一轮只取到新浪也有得用。
                if (quote.limit_up is not None and quote.limit_down is not None
                        and quote.ts.date() == self.day):
                    self._limits[symbol] = (quote.limit_up, quote.limit_down)

    def _name(self, symbol: str) -> str:
        return self.list.names.get(symbol) or self._quoted.get(symbol) or symbol

    def _named(self, symbols: Sequence[str]) -> str:
        return words.names([self._name(s) for s in symbols])

    def _opening(self, now: datetime, tick: Tick, usable: Sequence[str]) -> Alert:
        try:
            return self._open(now, tick, usable)
        except Exception as e:
            # 止损要等这一条记过才开始比，它写不成也不能把止损挡在外面。
            return Alert(alerts.OPEN, f"这一条没写全（{type(e).__name__}）。止损照盯。", key=OPENED)

    def _open(self, now: datetime, tick: Tick, usable: Sequence[str]) -> Alert:
        watched = self.list
        parts = []
        if watched.holdings:
            stops = f"{len(watched.stops)} 只设了止损价" if watched.stops else "都没设止损价"
            held = f"今天盯持仓 {len(watched.holdings)} 只（{stops}）"
        else:
            held = "交易记录读不出来，今天盯不了止损" if watched.ledger_error else "今天没有持仓"
        pool = f"信号池 {len(watched.pool)} 只" if watched.pool else "信号池读不出来，今天没有尾盘预判"
        parts.append(f"{held}{'、' if watched.holdings and watched.pool else '，'}{pool}。")

        if len(usable) == len(feed.SOURCES):
            parts.append("行情正常。")
        elif usable:
            missing = "、".join(feed.LABELS[s] for s in feed.SOURCES if s not in usable)
            parts.append(f"行情只有{feed.LABELS[usable[0]]}一家，{missing}取不到。")
        else:
            parts.append("行情取不到。")

        quotes = {s: self._quote(tick, s, usable) for s in watched.symbols} if usable else {}
        if usable:
            lost = [s for s, q in quotes.items() if q is None]
            halted = [s for s, q in quotes.items() if q is not None and q.halted]
            if lost:
                parts.append(f"取不到行情的 {len(lost)} 只：{self._named(lost)}。")
            if halted:
                parts.append(f"停牌 {len(halted)} 只：{self._named(halted)}。")

        prev = words.month_day(self.prev_day)
        if watched.rules is not None and watched.pool:
            why = {s: self.book.raw(s, watched.rules.start)[1] for s in watched.pool}
            stale = [s for s, reason in why.items() if reason == STALE]
            missing = [s for s, reason in why.items() if reason == MISSING]
            if not stale and not missing:
                parts.append(f"本地行情到 {prev}。")
            if stale:
                parts.append(f"{len(stale)} 只的本地行情没更新到 {prev}（{self._named(stale)}），"
                             "14:45 没法预判，先点“更新”。")
            if missing:
                parts.append(f"{len(missing)} 只还没有完整的本地行情（{self._named(missing)}），"
                             "14:45 没法预判，先点“更新”。")

        for holding in watched.stops:
            quote = quotes.get(holding.symbol)
            for at in () if quote is None else touch.levels(holding, quote, self.prev_day):
                if at.was is not None:
                    parts.append(f"{holding.name}今天除权，止损价从 {words.price(at.was)} "
                                 f"折算成 {words.price(at.stop)}。")
        if self._late:
            parts.append(f"{self._late} 才启动。")
        return Alert(alerts.OPEN, "".join(parts), key=OPENED)

    def _touches(self, now: datetime, tick: Tick, usable: Sequence[str]) -> list[Alert]:
        out = []
        for holding in self.list.stops:
            quotes = {s: q for s in usable
                      if (q := self._quote(tick, holding.symbol, (s,))) is not None}
            found = {s: touch.levels(holding, q, self.prev_day) for s, q in quotes.items()}
            for today in (False, True):
                key = touch.key(holding.symbol, today)
                if key in self.state.sent:
                    continue
                at = {s: level for s, levels in found.items() for level in levels if level.today == today}
                hits = [s for s, level in at.items() if touch.hit(quotes[s], level)]
                if not hits:
                    self._doubt.pop(key, None)
                    continue
                first = hits[0]
                other = None
                if len(hits) < len(at):
                    since = self._doubt.setdefault(key, now)
                    if (now - since).total_seconds() < DOUBT_S:
                        continue
                    other = next(quotes[s] for s in at if s not in hits)
                alone = feed.LABELS[first] if len(at) == 1 else ""
                out.append(Alert(alerts.TOUCH, touch.describe(holding, at[first], quotes[first],
                                                             other=other, alone=alone), key=key))
        return out

    def _collect(self, quotes: dict[str, StockQuote | None], ask) -> tuple[list[Call], dict[str, list[str]]]:
        """信号池里能算的都算一遍；算不了的按原因分开记。"""
        # 14:45 这一遍在另一个线程里算，清单和本地行情先各拿住一份，免得算到一半被换掉。
        watched, book = self.list, self.book
        rules = watched.rules
        skipped: dict[str, list[str]] = {}
        frames: dict[str, tail.Today] = {}
        live: dict[str, StockQuote] = {}
        if rules is None:
            return [], skipped
        for symbol in watched.pool:
            quote = quotes.get(symbol)
            if quote is None:
                skipped.setdefault(NO_QUOTE, []).append(symbol)
                continue
            if quote.halted or not quote.traded:
                skipped.setdefault(HALTED if quote.halted else IDLE, []).append(symbol)
                continue
            raw, why = book.raw(symbol, rules.start)
            today = None if raw is None else tail.with_today(raw, quote, self.day, rules.start)
            if today is None:
                skipped.setdefault(why or MISSING, []).append(symbol)
                continue
            frames[symbol], live[symbol] = today, quote
        calls = tail.sweep(frames, build_strategies(rules.strategies), rules, live, ask)
        return calls, skipped

    def _skipped(self, skipped: dict[str, list[str]], doing: str) -> str:
        prev = words.month_day(self.prev_day)
        notes = []
        for reason, text in ((STALE, f"本地行情没更新到 {prev}"), (MISSING, "还没有完整的本地行情"),
                             (NO_QUOTE, "取不到行情")):
            if symbols := skipped.get(reason):
                notes.append(f"{len(symbols)} 只{text}（{self._named(symbols)}），没法{doing}。")
        if halted := skipped.get(HALTED):
            notes.append(f"停牌 {len(halted)} 只。")
        return "".join(notes)

    def _who(self, call: Call) -> str:
        side = "买入" if call.action == tail.BUY else "卖出"
        return f"{side} {self._name(call.symbol)} {call.symbol} {strategy_label(call.strategy)}"

    def _call_text(self, call: Call) -> str:
        text = f"{self._who(call)}：现价 {words.price(call.price)}，"
        gap = "" if call.threshold is None else words.pct(abs(call.price / call.threshold - 1))
        if call.threshold is None:
            text += "今天收在哪个价都成立"
        elif call.far is None:
            text += f"{_edge(call)}成立（{'高' if call.above else '低'} {gap}）"
        else:
            text += f"{_edge(call)}成立（离 {words.price(call.threshold)} 差 {gap}）"
        if call.amount == tail.MET:
            text += "，成交额已达标"
        elif call.amount == tail.SHORT:
            text += f"，成交额还差 {words.money(call.short_by)}"
        text += "。"
        if call.at_limit:
            text += "已涨停，可能买不进。" if call.action == tail.BUY else "已跌停，可能卖不出。"
        return text

    def _start(self, work: Callable[[], object]) -> Future:
        if self._workers is not None:
            return self._workers.submit(work)
        done: Future = Future()
        try:
            done.set_result(work())
        except Exception as e:
            done.set_exception(e)
        return done

    def _tail(self, tick: Tick, usable: Sequence[str], out: list[Alert]) -> None:
        watched = self.list
        if watched.rules is None or not watched.pool:
            out.append(Alert(alerts.TAIL, "信号池读不出来，今天没有尾盘预判。", key=TAILED))
            self.state.done.append(TAILED)
            return
        if self._job is None:
            if usable:
                # 算的那一两秒放到另一个线程里：这边照常每 3 秒取一次行情，止损不能等。
                quotes = {s: self._quote(tick, s, usable) for s in watched.pool}
                self._job = self._start(lambda: self._collect(quotes, tail.judge))
            if self._job is None or not self._job.done():
                return
        elif not self._job.done():
            return
        job, self._job = self._job, None
        self.state.done.append(TAILED)
        try:
            calls, skipped = job.result()
            firm = [c for c in calls if c.firm]
            rest = [c for c in calls if not c.firm]
            head = (f"按现价收盘，信号池会出 {len(firm)} 个信号。" if firm
                    else "按现价收盘，信号池今天没有新信号。")
            if rest:
                head += f"另有 {len(rest)} 条还要看成交额。"
            lines = [Alert(alerts.TAIL, head + self._skipped(skipped, "预判"), key=TAILED),
                     *(Alert(alerts.TAIL, self._call_text(call)) for call in [*firm, *rest])]
            kept = [asdict(call) for call in calls]
        except Exception as e:
            # 算不成、写不成都只少这一条：抛出去的话，这一圈的止损也跟着不比了。
            out.append(Alert(alerts.TAIL, f"没算成（{type(e).__name__}），今天没有尾盘预判。", key=TAILED))
            return
        out.extend(lines)
        self.state.calls = kept
        self.state.predicted = True

    def _close(self, now: datetime, tick: Tick, usable: Sequence[str], out: list[Alert]) -> None:
        # 收盘价 15:00 过后几十秒才齐。一家的行情走过了 15:00，它给的才是收盘价。
        ready = tuple(s for s in usable if _stamp(tick.feeds[s]).time() >= session.CLOSE)
        if not ready:
            self._close_tries += 1
            if now.time() < GIVE_UP_AT or self._close_tries <= LAST_TRIES:
                return
            out.append(Alert(alerts.CLOSE, "收盘价取不到，今天没法确认。", key=CLOSED))
        else:
            quotes = {s: self._quote(tick, s, ready) for s in self.list.symbols}
            out.extend(self._safely("信号池", lambda: self._pool_result(quotes)))
            out.extend(self._safely("止损", lambda: self._stop_result(quotes)))
        out.append(Alert(alerts.CLOSE, self._feed_result(out, now)))
        self.state.done.append(CLOSED)
        self.state.phase = DONE
        self.finished = True

    def _safely(self, what: str, work: Callable[[], list[Alert]]) -> list[Alert]:
        """收盘确认的一段算不成，只少这一段：整条卡住的话，程序会每 3 秒重试到半夜。"""
        try:
            return work()
        except Exception as e:
            return [Alert(alerts.CLOSE, f"{what}：没算成（{type(e).__name__}）。")]

    def _pool_result(self, quotes: dict[str, StockQuote | None]) -> list[Alert]:
        watched = self.list
        if watched.rules is None or not watched.pool:
            return []
        actual, skipped = self._collect({s: quotes.get(s) for s in watched.pool}, tail.settled)
        guessed = [Call(**doc) for doc in self.state.calls]
        firm = {c.key: c for c in guessed if c.firm}
        short = {c.key for c in guessed if not c.firm}
        got = {c.key: c for c in actual}
        # 收盘时算不了的那几只（取不到行情、停牌），预判成没成立没法说，不能算成“没成立”。
        unknown = {symbol for symbols in skipped.values() for symbol in symbols}
        kept = [k for k in firm if k in got]
        unsure = [k for k in firm if k not in got and k[0] in unknown]
        failed = [k for k in firm if k not in got and k[0] not in unknown]
        fresh = [k for k in got if k not in firm]
        guessing = self.state.predicted
        if not guessing:
            head = (f"信号池：按收盘价出 {len(got)} 个信号" if got else "信号池：按收盘价没有新信号")
            head += "（今天没做 14:45 的预判）。"
        elif not firm and not got:
            head = "信号池：按收盘价没有新信号，和 14:45 的预判一样。"
        elif not firm:
            head = f"信号池：14:45 没有预判到信号，收盘新出 {len(fresh)} 条。"
        else:
            parts = [f"成立 {len(kept)} 条", f"没成立 {len(failed)} 条" if failed else "",
                     f"没法确认 {len(unsure)} 条" if unsure else ""]
            verdict = "、".join(p for p in parts if p) if failed or unsure else "都成立"
            head = f"信号池：14:45 预判 {len(firm)} 条，{verdict}"
            head += f"，另外新出 {len(fresh)} 条。" if fresh else "。"
        lines = [Alert(alerts.CLOSE, head + self._skipped(skipped, "确认"), key=CLOSED)]
        for key in kept:
            lines.append(Alert(alerts.CLOSE, f"成立：{self._who(got[key])}，收盘 {words.price(got[key].price)}。"))
        for key in failed:
            call = firm[key]
            quote = quotes.get(call.symbol)
            text = f"没成立：{self._who(call)}"
            if quote is not None:
                text += f"，收盘 {words.price(quote.price)}"
            if call.threshold is not None:
                text += f"，要{_edge(call)}"
            lines.append(Alert(alerts.CLOSE, text + "。"))
        for key in unsure:
            lines.append(Alert(alerts.CLOSE, f"没法确认：{self._who(firm[key])}。"))
        for key in fresh:
            text = f"{self._who(got[key])}，收盘 {words.price(got[key].price)}。"
            if guessing:
                text = f"新出：{text}" + ("14:45 时成交额还不够。" if key in short else "")
            lines.append(Alert(alerts.CLOSE, text))
        return lines

    def _stop_result(self, quotes: dict[str, StockQuote | None]) -> list[Alert]:
        lines, checked, lost, paused = [], 0, [], []
        for holding in self.list.stops:
            quote = quotes.get(holding.symbol)
            if quote is None:
                lost.append(holding.symbol)
                continue
            if not quote.traded:
                # 今天有过成交、后来停牌的：停牌时两家给什么没录过，不拿来确认，照实说。
                if quote.halted and quote.open > 0:
                    paused.append(holding.symbol)
                continue
            checked += 1
            for at in touch.levels(holding, quote, self.prev_day):
                sent = touch.key(holding.symbol, at.today) in self.state.sent
                if (text := touch.close_line(holding, at, quote, sent)) is not None:
                    lines.append(Alert(alerts.CLOSE, text))
        if checked and not lines:
            lines.append(Alert(alerts.CLOSE, f"止损：{checked} 只设了止损价的持仓都收在止损价上方。"))
        if paused:
            lines.append(Alert(alerts.CLOSE, f"止损：{self._named(paused)} 盘中停牌，收盘价没法确认。"))
        if lost:
            lines.append(Alert(alerts.CLOSE, f"止损：{self._named(lost)} 的收盘价取不到。"))
        return lines

    def _feed_result(self, pending: Sequence[Alert], now: datetime) -> str:
        state = self.state
        lost = state.lost_seconds
        if state.lost_since and (since := day_state.moment(state.lost_since)) is not None:
            # 到这会儿还没恢复的那一次，也要算进去。
            lost += trading_seconds(since, now)
        missed = [(feed.LABELS[s], state.misses.get(s, 0)) for s in feed.SOURCES]
        text = f"行情：今天取了 {state.rounds:,} 轮，"
        if any(n for _, n in missed):
            text += "、".join(f"{label} {n:,} 轮没取到" for label, n in missed)
        else:
            text += "两家都没有取不到的"
        # 这一圈里刚发现的中断还没记下去，次数里也要算上。
        times = state.counts.get(alerts.LOST, 0) + sum(a.kind == alerts.LOST for a in pending)
        if times:
            text += f"；中断 {times} 次，共 {words.span(lost)}"
        return text + "。"


def _edge(call: Call) -> str:
    if call.far is None:
        return f"收在 {words.price(call.threshold)} {'以上' if call.above else '以下'}"
    low, high = sorted((call.threshold, call.far))
    return f"收在 {words.price(low)} 到 {words.price(high)} 之间"


def load_calendar(root: Path) -> Calendar | None:
    try:
        return MarketStore(root / "data" / "market").load_calendar()
    except Exception:
        return None


def _calendar_stamp(root: Path) -> int:
    path = root / "data" / "market" / "calendar.parquet"
    return path.stat().st_mtime_ns if path.exists() else 0


def _nap(seconds: float, sleep: Callable[[float], None], stopped: Callable[[], bool]) -> bool:
    """睡够 seconds 秒，返回要不要停。午休和等开盘时一觉 30 秒，按了“停止”不能等那么久，所以分几段睡。"""
    while seconds > 0:
        if stopped():
            return True
        part = min(POLL_S, seconds)
        sleep(part)
        seconds -= part
    return stopped()


def run(root: Path, *, fetcher: feed.Fetcher | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = stopwatch.sleep,
        echo: Callable[[str], None] = print, by_panel: bool = False) -> int:
    # 钟不能写成参数的默认值：默认值在加载这个文件的那一刻就定死了，那一刻要是换着假钟，它就一直是假的。
    clock = clock or watch.now
    held = filelock.take(day_state.lock_path(root))
    if held is None:
        echo("已经有一个盯盘程序在跑，这一个不启动。")
        return 1
    fetcher = fetcher or feed.Fetcher()

    def stopped() -> bool:
        return hold.on(root, clock().date())

    try:
        if not by_panel:
            # 自己动手启动的就是要盯，之前按过的“停止”到此为止。面板启动的要认它：刚按完“停止”的那一下，面板可能正好在启动。
            hold.lift(root)
        while True:
            started = clock()
            if stopped():
                echo(f"{started:%H:%M:%S} 今天手动停过，不盯。")
                return 0
            watcher = Watcher(root, started.date(), fetcher=fetcher, clock=clock,
                              calendar=load_calendar(root), echo=echo)
            if watcher.trading is False:
                echo(f"{started:%H:%M:%S} 今天休市，不盯。")
                return 0
            if watcher.finished:
                echo(f"{started:%H:%M:%S} 今天已经盯完了，收盘确认记过了。")
                return 0
            echo(f"{started:%H:%M:%S} 开始盯盘，提醒记在 {alerts.log_path(root, started.date())}")
            trouble, said_at, failed = "", started, 0
            try:
                while True:
                    began = stopwatch.monotonic()
                    try:
                        wait = watcher.step()
                        trouble, failed = "", 0
                    except Exception as e:
                        # 一圈出错不能让整天都没人盯。同一个错隔一分钟再说一次：只说一次的话，窗口里看着像是好了。
                        failed += 1
                        at, said = clock(), f"{type(e).__name__}: {e}"
                        if said != trouble:
                            echo(f"{at:%H:%M:%S} 这一圈出错了，3 秒后接着转：{said}")
                            traceback.print_exc()
                            trouble, said_at = said, at
                        elif (at - said_at).total_seconds() >= REPEAT_S:
                            echo(f"{at:%H:%M:%S} 还在出错：{said}")
                            said_at = at
                        if failed > LAST_TRIES and at.time() >= GIVE_UP_AT:
                            # 收盘确认一直记不成：不停下来的话会转到半夜，接着去盯第二天。
                            echo(f"{at:%H:%M:%S} 一直出错，今天不再试了。")
                            return 1
                        wait = POLL_S
                    if wait is None:
                        break
                    if _nap(max(0.0, wait - (stopwatch.monotonic() - began)), sleep, stopped):
                        echo(f"{clock():%H:%M:%S} 面板上按了“停止”，今天不盯了。")
                        return 0
            finally:
                watcher.shutdown()
            if watcher.finished:
                echo(f"{clock():%H:%M:%S} 今天盯完了。" if watcher.trading else
                     f"{clock():%H:%M:%S} 今天休市，不盯。")
                return 0
    finally:
        fetcher.close()
        os.close(held)
