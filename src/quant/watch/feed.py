from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime

from quant.market import sources
from quant.market.sources import FetchError, HttpGet, ParseError, StockQuote

TENCENT, SINA = "tencent", "sina"
SOURCES = (TENCENT, SINA)
LABELS = {TENCENT: "腾讯", SINA: "新浪"}
HEARTBEAT = "sh000001"
ROUND_DEADLINE_S = 2.5


@dataclass(frozen=True)
class Feed:
    quotes: dict[str, StockQuote]
    errors: dict[str, str]
    beat: datetime | None  # 上证指数那一行自带的时刻：这家的行情还在不在走，看它


@dataclass(frozen=True)
class Tick:
    at: datetime
    feeds: dict[str, Feed] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)  # 没取到的来源各自的原因

    def quote(self, symbol: str, usable: Sequence[str] = SOURCES) -> StockQuote | None:
        for source in usable:
            feed = self.feeds.get(source)
            if feed is not None and symbol in feed.quotes:
                return feed.quotes[symbol]
        return None


class Session:
    """每个来源一条连接反复用：每 3 秒取一次，次次重新握手又慢，又容易被网站限制。"""

    def __init__(self) -> None:
        import requests
        self._session = requests.Session()

    def __call__(self, url: str, headers: dict[str, str] | None = None) -> bytes:
        import requests
        try:
            r = self._session.get(url, headers=headers or {},
                                  timeout=(sources.CONNECT_TIMEOUT_S, sources.READ_TIMEOUT_S))
        except requests.RequestException as e:
            raise FetchError(f"{type(e).__name__}") from e
        if r.status_code != 200:
            raise FetchError(f"HTTP {r.status_code}")
        return r.content


def _chunks(symbols: Sequence[str]) -> list[list[str]]:
    size = sources.STOCK_BATCH - 1
    return [list(symbols[i:i + size]) for i in range(0, len(symbols), size)] or [[]]


def _read(source: str, http_get: HttpGet, symbols: Sequence[str]) -> Feed:
    quotes: dict[str, StockQuote] = {}
    errors: dict[str, str] = {}
    beat = None
    for part in _chunks(symbols):
        if source == TENCENT:
            raw = http_get(sources.tencent_stock_url(part, (HEARTBEAT,)), None)
            got = sources.parse_tencent_stocks(raw, part)
            ticked = sources.tencent_time(raw, HEARTBEAT)
        else:
            raw = http_get(sources.sina_stock_url(part, (HEARTBEAT,)), sources.SINA_HEADERS)
            got = sources.parse_sina_stocks(raw, part)
            ticked = sources.sina_time(raw, HEARTBEAT)
        # 指数那一行读得出来，这份返回就是好的：个股一只都没有，只说明这几个代码它不认。
        if ticked is None and not got.quotes:
            raise ParseError("返回的内容读不出来")
        quotes |= got.quotes
        errors |= got.errors
        beat = beat or ticked
    return Feed(quotes, errors, beat)


class Fetcher:
    def __init__(self, gets: Mapping[str, HttpGet] | None = None,
                 deadline_s: float = ROUND_DEADLINE_S) -> None:
        self._gets = dict(gets) if gets is not None else {source: Session() for source in SOURCES}
        self._deadline_s = deadline_s
        self._pool = ThreadPoolExecutor(max_workers=2 * len(self._gets))
        self._flying: dict[str, Future] = {}

    def fetch(self, symbols: Sequence[str], clock: Callable[[], datetime]) -> Tick:
        feeds: dict[str, Feed] = {}
        errors: dict[str, str] = {}
        started: dict[Future, str] = {}
        late: dict[str, Feed] = {}
        for source, http_get in self._gets.items():
            if (old := self._flying.get(source)) is not None:
                # 上一轮的请求还没回来就不再发：一条连接同时只走一个请求，也免得越堆越多。
                if not old.done():
                    errors[source] = "上一次请求还没回来"
                    continue
                # 过了时限才回来的那一份留着：这一轮要是又没赶上，就用它。行情自带时刻，旧不旧看得出来。
                with contextlib.suppress(Exception):
                    late[source] = old.result()
            future = self._pool.submit(_read, source, http_get, symbols)
            self._flying[source] = future
            started[future] = source
        done, slow = wait(started, timeout=self._deadline_s)
        for future in slow:
            if (source := started[future]) in late:
                feeds[source] = late[source]
            else:
                errors[source] = f"{self._deadline_s:g} 秒内没回来"
        for future in done:
            source = started[future]
            del self._flying[source]
            try:
                feeds[source] = future.result()
            except (FetchError, ParseError) as e:
                errors[source] = str(e)
            except Exception as e:
                errors[source] = f"{type(e).__name__}: {e}"
        ordered = {source: feeds[source] for source in self._gets if source in feeds}
        return Tick(clock(), ordered, errors)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
