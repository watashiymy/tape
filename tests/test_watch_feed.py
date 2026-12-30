import threading
from datetime import datetime
from pathlib import Path

import pytest
import requests

from quant.market import sources
from quant.market.sources import FetchError
from quant.watch import feed

FIX = Path(__file__).resolve().parent / "fixtures" / "market"
BIG = ["600519", "000333", "600036", "601318", "600900", "600030", "600276", "601088", "600887",
       "601899", "000651", "000858"]
NOW = datetime(2026, 12, 30, 14, 19, 33)


def _fix(name: str) -> bytes:
    return (FIX / name).read_bytes()


def _recorded(seen: list | None = None) -> dict:
    def tencent(url, headers=None):
        if seen is not None:
            seen.append((feed.TENCENT, url, headers))
        return _fix("tencent_stocks.bin")

    def sina(url, headers=None):
        if seen is not None:
            seen.append((feed.SINA, url, headers))
        return _fix("sina_stocks.bin")
    return {feed.TENCENT: tencent, feed.SINA: sina}


def test_one_round_reads_both_sources_and_each_ones_own_clock():
    tick = feed.Fetcher(_recorded()).fetch(BIG, lambda: NOW)
    assert tick.at == NOW and list(tick.feeds) == [feed.TENCENT, feed.SINA] and not tick.errors
    assert all(set(got.quotes) == set(BIG) and not got.errors for got in tick.feeds.values())
    assert tick.feeds[feed.TENCENT].beat == datetime(2026, 12, 30, 14, 19, 30)
    assert tick.feeds[feed.SINA].beat == datetime(2026, 12, 30, 14, 19, 29)


def test_a_quote_comes_from_the_first_usable_source_that_has_it():
    tick = feed.Fetcher(_recorded()).fetch(BIG, lambda: NOW)
    assert tick.quote("600519").source == feed.TENCENT
    assert tick.quote("600519", (feed.SINA,)).source == feed.SINA
    assert tick.quote("600519", ()) is None and tick.quote("300750") is None


def test_each_request_asks_for_the_stocks_plus_the_index_and_sina_gets_its_referer():
    seen = []
    feed.Fetcher(_recorded(seen)).fetch(["600519", "000333"], lambda: NOW)
    asked = {source: (url, headers) for source, url, headers in seen}
    assert asked[feed.TENCENT] == ("https://qt.gtimg.cn/q=sh600519,sz000333,sh000001", None)
    assert asked[feed.SINA] == ("https://hq.sinajs.cn/list=sh600519,sz000333,sh000001",
                                sources.SINA_HEADERS)


def test_one_source_failing_leaves_the_other_and_says_why():
    def broken(url, headers=None):
        raise FetchError("HTTP 403")
    tick = feed.Fetcher(_recorded() | {feed.SINA: broken}).fetch(BIG, lambda: NOW)
    assert list(tick.feeds) == [feed.TENCENT] and tick.errors == {feed.SINA: "HTTP 403"}
    assert tick.quote("600519").source == feed.TENCENT


def test_an_answer_nothing_can_be_read_from_is_a_failure_too():
    tick = feed.Fetcher(_recorded() | {feed.TENCENT: lambda url, headers=None: b"<html>"}).fetch(
        BIG, lambda: NOW)
    assert list(tick.feeds) == [feed.SINA] and tick.errors[feed.TENCENT] == "返回的内容读不出来"


def test_codes_a_source_does_not_know_do_not_make_the_source_look_dead():
    tick = feed.Fetcher(_recorded()).fetch(["690001"], lambda: NOW)
    assert list(tick.feeds) == [feed.TENCENT, feed.SINA] and not tick.errors
    assert tick.feeds[feed.TENCENT].quotes == {} and "690001" in tick.feeds[feed.TENCENT].errors


def test_an_unexpected_error_in_one_source_does_not_stop_the_round():
    def odd(url, headers=None):
        raise RuntimeError("意外")
    tick = feed.Fetcher(_recorded() | {feed.TENCENT: odd}).fetch(BIG, lambda: NOW)
    assert list(tick.feeds) == [feed.SINA] and tick.errors[feed.TENCENT] == "RuntimeError: 意外"


def test_a_source_that_does_not_answer_in_time_is_dropped_and_not_asked_again_until_it_returns():
    release = threading.Event()
    calls = []

    def slow(url, headers=None):
        calls.append(url)
        release.wait(5)
        return _fix("sina_stocks.bin")

    fetcher = feed.Fetcher(_recorded() | {feed.SINA: slow}, deadline_s=0.05)
    try:
        first = fetcher.fetch(BIG, lambda: NOW)
        assert list(first.feeds) == [feed.TENCENT] and first.errors == {feed.SINA: "0.05 秒内没回来"}
        second = fetcher.fetch(BIG, lambda: NOW)
        assert second.errors == {feed.SINA: "上一次请求还没回来"} and len(calls) == 1
        release.set()
        fetcher._flying[feed.SINA].result(timeout=5)
        third = fetcher.fetch(BIG, lambda: NOW)
        assert list(third.feeds) == [feed.TENCENT, feed.SINA] and len(calls) == 2
    finally:
        release.set()
        fetcher.close()


def test_an_answer_that_came_back_too_late_is_used_if_the_next_one_is_late_as_well():
    gates = [threading.Event(), threading.Event()]
    calls = []

    def slow(url, headers=None):
        gate = gates[len(calls)]
        calls.append(url)
        gate.wait(5)
        return _fix("sina_stocks.bin")

    fetcher = feed.Fetcher(_recorded() | {feed.SINA: slow}, deadline_s=0.05)
    try:
        first = fetcher.fetch(BIG, lambda: NOW)
        assert first.errors == {feed.SINA: "0.05 秒内没回来"}
        gates[0].set()
        fetcher._flying[feed.SINA].result(timeout=5)
        second = fetcher.fetch(BIG, lambda: NOW)
        assert list(second.feeds) == [feed.TENCENT, feed.SINA] and not second.errors
        assert set(second.feeds[feed.SINA].quotes) == set(BIG)
        third = fetcher.fetch(BIG, lambda: NOW)
        assert third.errors == {feed.SINA: "上一次请求还没回来"} and len(calls) == 2
    finally:
        for gate in gates:
            gate.set()
        fetcher.close()


def test_more_stocks_than_one_request_takes_are_split():
    seen = []
    many = [*BIG, *(f"69{i:04d}" for i in range(1, 990))]
    tick = feed.Fetcher(_recorded(seen)).fetch(many, lambda: NOW)
    urls = [url for source, url, _ in seen if source == feed.TENCENT]
    assert len(urls) == 2 and all(url.count(",") + 1 <= sources.STOCK_BATCH for url in urls)
    assert all(url.endswith(",sh000001") for url in urls)
    assert set(tick.feeds[feed.TENCENT].quotes) == set(BIG)
    assert len(tick.feeds[feed.TENCENT].errors) == 989


def test_the_sources_own_clock_is_read_from_whichever_request_carries_it():
    whole = _fix("tencent_stocks.bin")
    bare = b"\n".join(row for row in whole.split(b"\n") if b"sh000001" not in row)
    assert bare != whole
    answers = [whole, bare]
    many = [*BIG[:6], *(f"69{i:04d}" for i in range(1, 990)), *BIG[6:]]
    tick = feed.Fetcher(_recorded() | {feed.TENCENT: lambda url, headers=None: answers.pop(0)}).fetch(
        many, lambda: NOW)
    assert not answers and set(tick.feeds[feed.TENCENT].quotes) == set(BIG)
    assert tick.feeds[feed.TENCENT].beat == datetime(2026, 12, 30, 14, 19, 30)


def test_with_nothing_to_watch_the_index_alone_still_tells_whether_quotes_are_flowing():
    seen = []
    tick = feed.Fetcher(_recorded(seen)).fetch([], lambda: NOW)
    assert {url for _, url, _ in seen} == {"https://qt.gtimg.cn/q=sh000001",
                                           "https://hq.sinajs.cn/list=sh000001"}
    assert tick.feeds[feed.TENCENT].quotes == {} and tick.feeds[feed.TENCENT].beat is not None


def test_connection_errors_are_reported_without_the_address(monkeypatch):
    def refuse(self, url, **kwargs):
        raise requests.ConnectionError(f"连不上 {url}")
    monkeypatch.setattr(requests.Session, "get", refuse)
    with pytest.raises(FetchError) as caught:
        feed.Session()("https://qt.gtimg.cn/q=sh600519")
    assert str(caught.value) == "ConnectionError"


def test_a_page_that_is_not_ok_is_an_error(monkeypatch):
    class Reply:
        status_code, content = 403, b""
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **kwargs: Reply())
    with pytest.raises(FetchError, match="HTTP 403"):
        feed.Session()("https://hq.sinajs.cn/list=sh600519")
