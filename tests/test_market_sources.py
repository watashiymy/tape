import json
from datetime import date as _date, datetime, time
from pathlib import Path

import pytest

from quant import market
from quant.market import sources
from quant.market.sources import FetchError, ParseError


def test_package_constants():
    assert market.BREADTH_READY == time(17, 30)
    assert [c for c, _ in market.INDEXES] == [
        "sh000001", "sz399001", "sz399006", "sh000688", "sh000300", "sh000852"]
    assert isinstance(market.now(), datetime)


FIX = Path(__file__).resolve().parent / "fixtures" / "market"
CODES = [c for c, _ in market.INDEXES]


def _fix(name: str) -> bytes:
    return (FIX / name).read_bytes()


def test_tencent_quote_url_batches_all_codes_and_breadth():
    url = sources.tencent_quote_url(CODES)
    assert url.startswith("https://qt.gtimg.cn/q=")
    assert all(c in url for c in CODES) and "bkqtRank_A_sh,bkqtRank_A_sz" in url


def test_parse_tencent_quotes_from_recording():
    quotes = sources.parse_tencent_quotes(_fix("tencent_quotes.bin"), CODES)
    assert set(quotes) == set(CODES)
    q = quotes["sh000001"]
    assert q.name == "上证指数" and q.price > 0 and q.prev_close > 0
    assert abs(q.change - (q.price - q.prev_close)) <= 0.011
    assert q.ts.year == 2026 and q.amount_wan > 0 and q.source == "tencent"


def test_parse_tencent_breadth_from_recording():
    b = sources.parse_tencent_breadth(_fix("tencent_quotes.bin"))
    assert b.up + b.flat + b.down == b.total and 4000 <= b.total <= 7000
    assert b.scope == sources.SCOPE_TENCENT


def _mutate(raw: bytes, code: str, idx: int, value: str) -> bytes:
    text = raw.decode("gbk")
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"v_{code}="):
            head, body = line.split('="', 1)
            fields = body.rstrip('";').split("~")
            fields[idx] = value
            lines[i] = head + '="' + "~".join(fields) + '";'
    return "\n".join(lines).encode("gbk")


def test_tencent_change_must_match_price_minus_prev_close():
    raw = _mutate(_fix("tencent_quotes.bin"), "sh000001", 31, "9.99")
    with pytest.raises(ParseError, match="涨跌额"):
        sources.parse_tencent_quotes(raw, CODES)


def test_tencent_pct_must_match_change_over_prev_close():
    raw = _mutate(_fix("tencent_quotes.bin"), "sz399001", 32, "7.77")
    with pytest.raises(ParseError, match="涨跌幅"):
        sources.parse_tencent_quotes(raw, CODES)


def test_tencent_missing_segment_is_an_error():
    text = _fix("tencent_quotes.bin").decode("gbk")
    # 批量请求里有写错的代码时，腾讯整段不返回，也不给 v_pv_none_match 标记。
    text = "\n".join(l for l in text.splitlines() if not l.startswith("v_sh000688="))
    with pytest.raises(ParseError, match="sh000688"):
        sources.parse_tencent_quotes(text.encode("gbk"), CODES)


def test_tencent_none_match_marker_is_an_error():
    raw = b'v_pv_none_match="1";\n'
    with pytest.raises(ParseError):
        sources.parse_tencent_quotes(raw, ["sh000001"])


def test_tencent_too_few_fields_is_an_error():
    raw = b'v_sh000001="1~x~000001~3.0";\n'
    with pytest.raises(ParseError, match="段"):
        sources.parse_tencent_quotes(raw, ["sh000001"])


def test_tencent_field_shift_by_one_is_caught():
    text = _fix("tencent_quotes.bin").decode("gbk")
    shifted = "\n".join(
        (lambda h, b: h + '="' + "~".join(["0"] + b.rstrip('";').split("~")) + '";')(*l.split('="', 1))
        if l.startswith("v_s") else l for l in text.splitlines())
    with pytest.raises(ParseError, match="涨跌额|涨跌幅|高低价|段"):
        sources.parse_tencent_quotes(shifted.encode("gbk"), CODES)


def test_default_http_get_wraps_requests_errors(monkeypatch):
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError("x")
    monkeypatch.setattr(requests, "get", boom)
    with pytest.raises(FetchError):
        sources.default_http_get("https://example.invalid/")


def test_sina_headers_carry_the_referer():
    assert sources.SINA_HEADERS["Referer"].startswith("https://finance.sina.com.cn")


def test_parse_sina_quotes_from_recording():
    expected_day = sources.parse_tencent_quotes(_fix("tencent_quotes.bin"), CODES)["sh000001"].ts.date()
    quotes = sources.parse_sina_quotes(_fix("sina_quotes.bin"), CODES, expected_day)
    assert set(quotes) == set(CODES)
    q = quotes["sh000001"]
    assert q.source == "sina" and q.price > 0
    assert abs(q.change - (q.price - q.prev_close)) < 1e-6
    assert q.ts is not None and q.ts.date() == expected_day
    t = sources.parse_tencent_quotes(_fix("tencent_quotes.bin"), CODES)["sh000001"]
    assert abs(q.price - t.price) < 0.02


def test_sina_wrong_date_is_rejected():
    from datetime import date
    with pytest.raises(ParseError, match="日期"):
        sources.parse_sina_quotes(_fix("sina_quotes.bin"), CODES, date(2000, 1, 1))


def test_sina_empty_segment_is_rejected():
    raw = b'var hq_str_sh000001="";\n'
    with pytest.raises(ParseError, match="sh000001"):
        sources.parse_sina_quotes(raw, ["sh000001"], None)


def test_sina_bad_status_code_is_rejected():
    text = _fix("sina_quotes.bin").decode("gb18030")
    text = text.replace(",00,", ",01,")
    with pytest.raises(ParseError, match="状态"):
        sources.parse_sina_quotes(text.encode("gb18030"), CODES, None)


def test_parse_tencent_minute_from_recording():
    m = sources.parse_tencent_minute(_fix("tencent_minute_sh000001.bin"), "sh000001")
    assert m.code == "sh000001" and isinstance(m.trade_date, _date)
    assert 2 <= len(m.points) <= 242
    times = [t for t, _ in m.points]
    assert times == sorted(times), "分时点时间必须单调"
    assert all(p > 0 for _, p in m.points)
    assert m.sh_status in {"open", "close", None}


def test_minute_status_string_is_parsed_from_the_sh_segment():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260923","data":'
           b'["0930 1.0 1 1","0931 1.1 2 2"]},"qt":{"market":["2026-09-23 10:00:00|HK_open_x|SH_open_\xe4\xba\xa4\xe6\x98\x93\xe4\xb8\xad|SZ_open_y"]}}}}')
    m = sources.parse_tencent_minute(raw, "sh000001")
    assert m.sh_status == "open" and m.trade_date == _date(2026, 9, 23)
    assert m.points[-1] == (time(9, 31), 1.1)


def test_minute_unknown_status_falls_back_to_none():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260923","data":'
           b'["0930 1.0 1 1"]},"qt":{"market":["2026-09-23 10:00:00|SH_lunch_x"]}}}}')
    assert sources.parse_tencent_minute(raw, "sh000001").sh_status is None


def test_minute_non_monotonic_time_is_rejected():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260923","data":'
           b'["0931 1.0 1 1","0930 1.1 2 2"]},"qt":{"market":[]}}}}')
    with pytest.raises(ParseError, match="单调"):
        sources.parse_tencent_minute(raw, "sh000001")


def test_parse_tencent_kline_from_recording():
    bars = sources.parse_tencent_kline(_fix("tencent_kline_sh000001.bin"), "sh000001")
    assert len(bars) >= 2 and bars[-1].day > bars[-2].day
    assert all(b.amount_wan > 0 for b in bars)


def test_kline_param_error_has_code_zero_but_is_an_error():
    raw = b'{"code":0,"msg":"param error","data":[]}'
    with pytest.raises(ParseError, match="param error"):
        sources.parse_tencent_kline(raw, "sh000001")


def test_parse_em_fenbu_from_recording():
    dist = sources.parse_em_fenbu(_fix("em_fenbu.bin"))
    assert sorted(dist.buckets) == list(range(-11, 12))
    assert dist.total == sum(dist.buckets.values()) and 4000 <= dist.total <= 7000
    assert dist.up == sum(v for k, v in dist.buckets.items() if k > 0)
    assert dist.flat == dist.buckets[0] and dist.down + dist.up + dist.flat == dist.total
    assert dist.scope == sources.SCOPE_EM


def test_fenbu_missing_bucket_is_rejected():
    doc = json.loads(_fix("em_fenbu.bin"))
    doc["data"]["fenbu"] = [d for d in doc["data"]["fenbu"] if "7" not in d]
    with pytest.raises(ParseError, match="档"):
        sources.parse_em_fenbu(json.dumps(doc).encode())


def test_fenbu_negative_count_is_rejected():
    doc = json.loads(_fix("em_fenbu.bin"))
    doc["data"]["fenbu"] = [({"3": -1} if "3" in d else d) for d in doc["data"]["fenbu"]]
    with pytest.raises(ParseError, match="为负"):
        sources.parse_em_fenbu(json.dumps(doc).encode())


def test_em_pool_url_carries_ut_date_and_a_large_pagesize():
    url = sources.em_pool_url("zt", _date(2026, 9, 24))
    assert "getTopicZTPool" in url and "date=20260924" in url and "ut=" in url
    assert "pagesize=10000" in url


def test_parse_em_pools_from_recording():
    zt = sources.parse_em_pool(_fix("em_ztpool.bin"), "zt", _date(2026, 9, 24))
    zb = sources.parse_em_pool(_fix("em_zbpool.bin"), "zb", _date(2026, 9, 24))
    assert zt.tc == zt.rows and zt.max_lbc >= 1 and zb.tc == zb.rows
    assert zt.trade_date == _date(2026, 9, 24)


def test_pool_tc_must_equal_row_count():
    doc = json.loads(_fix("em_ztpool.bin"))
    doc["data"]["tc"] += 1
    with pytest.raises(ParseError, match="家数"):
        sources.parse_em_pool(json.dumps(doc).encode(), "zt", _date(2026, 9, 24))


def test_pool_rc_102_is_an_error():
    with pytest.raises(ParseError, match="102"):
        sources.parse_em_pool(b'{"rc":102,"data":null}', "zt", _date(2026, 9, 24))


def test_empty_pool_parses_but_max_lbc_is_none():
    p = sources.parse_em_pool(b'{"rc":0,"data":{"tc":0,"pool":[],"qdate":"20260924"}}',
                              "zt", _date(2026, 9, 24))
    assert p.tc == 0 and p.max_lbc is None


def test_fetch_returns_ok_result():
    def fake(url, headers=None):
        assert "qt.gtimg.cn" in url
        return _fix("tencent_quotes.bin")
    r = sources.fetch(fake, sources.tencent_quote_url(CODES),
                      lambda raw: sources.parse_tencent_quotes(raw, CODES))
    assert r.ok and r.value["sh000001"].price > 0 and r.error is None


def test_fetch_turns_fetch_and_parse_errors_into_failed_results():
    def dead(url, headers=None):
        raise FetchError("timeout")
    r = sources.fetch(dead, "x", lambda raw: raw)
    assert not r.ok and "timeout" in r.error
    r2 = sources.fetch(lambda u, h=None: b"garbage", sources.em_fenbu_url(), sources.parse_em_fenbu)
    assert not r2.ok and r2.value is None


def test_fetch_logs_a_warning_on_unexpected_exception(caplog):
    def boom_parse(raw):
        raise TypeError("boom")
    with caplog.at_level("WARNING"):
        r = sources.fetch(lambda u, h=None: b"x", "http://x", boom_parse)
    assert not r.ok and "TypeError" in r.error
    assert any("boom" in rec.message or "TypeError" in rec.message for rec in caplog.records)


def test_em_pool_missing_tc_is_rejected():
    with pytest.raises(ParseError, match="tc"):
        sources.parse_em_pool(b'{"rc":0,"data":{}}', "zt", _date(2026, 9, 24))


def test_em_pool_renamed_keys_are_rejected():
    with pytest.raises(ParseError, match="tc"):
        sources.parse_em_pool(b'{"rc":0,"data":{"total":52,"list":[]}}', "zt", _date(2026, 9, 24))


def test_em_pool_tc_zero_without_pool_key_is_still_empty():
    p = sources.parse_em_pool(b'{"rc":0,"data":{"tc":0}}', "zt", _date(2026, 9, 24))
    assert p.tc == 0 and p.rows == 0 and p.max_lbc is None


def test_sina_name_matches_when_names_given():
    quotes = sources.parse_sina_quotes(_fix("sina_quotes.bin"), CODES, None,
                                       names=dict(market.INDEXES))
    assert set(quotes) == set(CODES)


def test_sina_name_mismatch_is_rejected():
    text = _fix("sina_quotes.bin").decode("gb18030")
    assert text.count("上证指数") == 1
    text = text.replace('"上证指数,', '"深证成指,', 1)
    with pytest.raises(ParseError, match="名称"):
        sources.parse_sina_quotes(text.encode("gb18030"), CODES, None, names=dict(market.INDEXES))


def test_sina_name_check_is_skipped_when_names_is_none():
    quotes = sources.parse_sina_quotes(_fix("sina_quotes.bin"), CODES, None)
    assert set(quotes) == set(CODES)


def test_minute_row_with_colon_time_is_rejected():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260923","data":'
           b'["09:30 1.0"]},"qt":{"market":[]}}}}')
    with pytest.raises(ParseError):
        sources.parse_tencent_minute(raw, "sh000001")


def test_minute_row_with_non_numeric_price_is_rejected():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260923","data":'
           b'["0930 abc"]},"qt":{"market":[]}}}}')
    with pytest.raises(ParseError):
        sources.parse_tencent_minute(raw, "sh000001")


def test_minute_row_with_invalid_hour_is_rejected():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260923","data":'
           b'["2530 1.0"]},"qt":{"market":[]}}}}')
    with pytest.raises(ParseError):
        sources.parse_tencent_minute(raw, "sh000001")


def test_minute_rows_not_a_list_is_rejected():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260923","data":5},'
           b'"qt":{"market":[]}}}}')
    with pytest.raises(ParseError):
        sources.parse_tencent_minute(raw, "sh000001")


def test_json_top_level_non_dict_is_rejected():
    with pytest.raises(ParseError):
        sources._json(b"[]", "test")


def test_fenbu_that_is_a_dict_instead_of_a_list_is_rejected():
    doc = json.loads(_fix("em_fenbu.bin"))
    doc["data"]["fenbu"] = {"oops": 1}
    with pytest.raises(ParseError):
        sources.parse_em_fenbu(json.dumps(doc).encode())


def test_fenbu_element_that_is_a_list_is_rejected():
    doc = json.loads(_fix("em_fenbu.bin"))
    doc["data"]["fenbu"] = [[1, 2, 3]]
    with pytest.raises(ParseError):
        sources.parse_em_fenbu(json.dumps(doc).encode())


def test_pool_tc_non_integer_is_rejected():
    doc = json.loads(_fix("em_ztpool.bin"))
    doc["data"]["tc"] = "abc"
    with pytest.raises(ParseError):
        sources.parse_em_pool(json.dumps(doc).encode(), "zt", _date(2026, 9, 24))


def test_pool_row_that_is_not_a_dict_is_rejected():
    doc = json.loads(_fix("em_ztpool.bin"))
    doc["data"]["pool"] = doc["data"]["pool"] + ["oops"]
    doc["data"]["tc"] = len(doc["data"]["pool"])
    with pytest.raises(ParseError):
        sources.parse_em_pool(json.dumps(doc).encode(), "zt", _date(2026, 9, 24))


def test_breadth_exact_counts_from_recording():
    b = sources.parse_tencent_breadth(_fix("tencent_quotes.bin"))
    assert (b.up, b.flat, b.down, b.total) == (1084, 137, 4001, 5222)


def test_tencent_amount_exact_value_from_recording():
    q = sources.parse_tencent_quotes(_fix("tencent_quotes.bin"), CODES)
    assert q["sh000001"].amount_wan == pytest.approx(78361300.0)


def test_sina_amount_matches_tencent_amount_within_tolerance():
    tencent = sources.parse_tencent_quotes(_fix("tencent_quotes.bin"), CODES)["sh000001"]
    sina = sources.parse_sina_quotes(_fix("sina_quotes.bin"), CODES, None)["sh000001"]
    assert abs(sina.amount_wan - tencent.amount_wan) < 1


def test_kline_last_bar_amount_pins_the_tencent_quote_field_37():
    bars = sources.parse_tencent_kline(_fix("tencent_kline_sh000001.bin"), "sh000001")
    tencent = sources.parse_tencent_quotes(_fix("tencent_quotes.bin"), CODES)["sh000001"]
    assert bars[-1].amount_wan == pytest.approx(78361300.14)
    assert abs(bars[-1].amount_wan - tencent.amount_wan) < 1


def test_pool_trade_date_is_the_requested_date_not_qdate():
    # 夹具里的 qdate 是 20260924，这里故意传前一天。
    zt = sources.parse_em_pool(_fix("em_ztpool.bin"), "zt", _date(2026, 9, 23))
    assert zt.trade_date == _date(2026, 9, 23)


def test_minute_trade_date_comes_only_from_data_date_not_qt_market():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260926","data":'
           b'["0930 1.0"]},"qt":{"market":["2026-09-27 10:00:00|SH_open_x"]}}}}')
    m = sources.parse_tencent_minute(raw, "sh000001")
    assert m.trade_date == _date(2026, 9, 26)


def test_minute_from_recording_exact_trade_date_and_status():
    m = sources.parse_tencent_minute(_fix("tencent_minute_sh000001.bin"), "sh000001")
    assert m.trade_date == _date(2026, 9, 24) and m.sh_status == "close"


def test_breadth_sum_mismatch_is_rejected():
    raw = _mutate(_fix("tencent_quotes.bin"), "bkqtRank_A_sh", 5, "999999")
    with pytest.raises(ParseError, match="≠"):
        sources.parse_tencent_breadth(raw)


def test_breadth_total_out_of_range_is_rejected():
    raw = _fix("tencent_quotes.bin")
    for key in ("bkqtRank_A_sh", "bkqtRank_A_sz"):
        raw = _mutate(raw, key, 2, "1")
        raw = _mutate(raw, key, 3, "0")
        raw = _mutate(raw, key, 4, "0")
        raw = _mutate(raw, key, 5, "1")
    with pytest.raises(ParseError, match="合理范围"):
        sources.parse_tencent_breadth(raw)


def test_fenbu_total_out_of_range_is_rejected():
    doc = json.loads(_fix("em_fenbu.bin"))
    doc["data"]["fenbu"] = [{k: max(0, v // 100) for k, v in d.items()}
                            for d in doc["data"]["fenbu"]]
    with pytest.raises(ParseError, match="合理范围"):
        sources.parse_em_fenbu(json.dumps(doc).encode())


def test_pool_lbc_less_than_one_is_rejected():
    doc = json.loads(_fix("em_ztpool.bin"))
    doc["data"]["pool"][0]["lbc"] = 0
    with pytest.raises(ParseError, match="lbc"):
        sources.parse_em_pool(json.dumps(doc).encode(), "zt", _date(2026, 9, 24))


def test_kline_non_monotonic_dates_is_rejected():
    doc = json.loads(_fix("tencent_kline_sh000001.bin"))
    rows = doc["data"]["sh000001"]["day"]
    rows[0], rows[1] = rows[1], rows[0]
    with pytest.raises(ParseError, match="单调"):
        sources.parse_tencent_kline(json.dumps(doc).encode(), "sh000001")


def test_minute_non_positive_price_is_rejected():
    raw = (b'{"code":0,"msg":"","data":{"sh000001":{"data":{"date":"20260923","data":'
           b'["0930 0"]},"qt":{"market":[]}}}}')
    with pytest.raises(ParseError, match="非正"):
        sources.parse_tencent_minute(raw, "sh000001")


def test_pool_unknown_kind_raises_value_error_not_parse_error():
    with pytest.raises(ValueError) as exc:
        sources.parse_em_pool(b"{}", "xx", _date(2026, 9, 24))
    assert not isinstance(exc.value, ParseError)


def test_fenbu_duplicate_bucket_key_is_rejected():
    doc = json.loads(_fix("em_fenbu.bin"))
    fenbu = doc["data"]["fenbu"]
    dup_entry = next(d for d in fenbu if "3" in d)
    doc["data"]["fenbu"] = fenbu + [dict(dup_entry)]
    with pytest.raises(ParseError):
        sources.parse_em_fenbu(json.dumps(doc).encode())


def test_result_forbids_both_value_and_error_being_none():
    with pytest.raises(ValueError):
        sources.Result(value=None, error=None)


def test_result_ok_true_only_when_value_present_and_no_error():
    assert sources.Result(value=1).ok
    assert not sources.Result(value=None, error="x").ok
    assert not sources.Result(value=1, error="x").ok


SUN = "_sun1700"
SUN_DAY = _date(2026, 9, 24)  # 夹具录于 9 月 27 日（周日），25 日中秋休市


def test_non_trading_day_minute_keeps_last_trade_date_and_says_close():
    m = sources.parse_tencent_minute(_fix(f"tencent_minute_sh000001{SUN}.bin"), "sh000001")
    assert m.trade_date == SUN_DAY and m.sh_status == "close"
    assert len(m.points) == 242 and m.points[-1][0] == time(15, 0)


def test_non_trading_day_sina_date_is_the_last_trade_day():
    raw = _fix(f"sina_quotes{SUN}.bin")
    quotes = sources.parse_sina_quotes(raw, CODES, SUN_DAY, names=dict(market.INDEXES))
    assert set(quotes) == set(CODES)
    with pytest.raises(ParseError):
        sources.parse_sina_quotes(raw, CODES, _date(2026, 9, 27), names=dict(market.INDEXES))


def test_non_trading_day_tencent_quote_timestamp_stays_on_the_trade_day():
    q = sources.parse_tencent_quotes(_fix(f"tencent_quotes{SUN}.bin"), CODES)["sh000001"]
    assert q.ts.date() == SUN_DAY


def test_non_trading_day_limit_up_pool_matches_the_plus_eleven_bucket():
    dist = sources.parse_em_fenbu(_fix(f"em_fenbu{SUN}.bin"))
    zt = sources.parse_em_pool(_fix(f"em_ztpool{SUN}.bin"), "zt", SUN_DAY)
    assert zt.tc == dist.buckets[11] == 52 and dist.buckets[-11] == 13


def test_kline_shenzhen_turnover_equals_baostock_whole_market():
    bars = sources.parse_tencent_kline(_fix(f"tencent_kline_sz399001{SUN}.bin"), "sz399001")
    amount = {b.day: b.amount_wan for b in bars}[_date(2026, 9, 22)] * 1e4
    # baostock 给的深证综指（sz.399106）当天成交额，单位元。
    assert abs(amount - 1127554799048.82) < 1e4


BIG = ["600519", "000333", "600036", "601318", "600900", "600030", "600276", "601088", "600887",
       "601899", "000651", "000858"]
HALTED = ["000656", "000679", "603213"]
MIXED = [*HALTED, "600909", "603100", "600519", "000333"]


def _mutate_sina(raw: bytes, code: str, idx: int, value: str) -> bytes:
    lines = raw.decode("gb18030").splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"var hq_str_{code}="):
            head, body = line.split('="', 1)
            fields = body.rstrip('";').split(",")
            fields[idx] = value
            lines[i] = head + '="' + ",".join(fields) + '";'
    return "\n".join(lines).encode("gb18030")


def test_stock_codes_get_the_exchange_prefix_and_urls_carry_the_extras():
    assert sources.stock_code("600519") == "sh600519" and sources.stock_code("000333") == "sz000333"
    assert sources.tencent_stock_url(["600519", "000333"], ("sh000001",)) == \
        "https://qt.gtimg.cn/q=sh600519,sz000333,sh000001"
    assert sources.sina_stock_url(["600519"], ("sh000001",)) == \
        "https://hq.sinajs.cn/list=sh600519,sh000001"


def test_parse_tencent_stocks_from_recording():
    got = sources.parse_tencent_stocks(_fix("tencent_stocks.bin"), BIG)
    assert set(got.quotes) == set(BIG) and not got.errors
    q = got.quotes["600519"]
    assert q.name == "贵州茅台" and q.source == "tencent" and q.traded and not q.halted
    assert q.low <= q.price <= q.high and q.limit_down < q.prev_close < q.limit_up
    assert q.ts == datetime(2026, 12, 30, 14, 19, 30)
    assert (q.limit_up, q.limit_down) == (1685.2, 1378.8)


def test_parse_sina_stocks_from_recording():
    got = sources.parse_sina_stocks(_fix("sina_stocks.bin"), BIG)
    assert set(got.quotes) == set(BIG) and not got.errors
    q = got.quotes["000333"]
    assert q.name == "美的集团" and q.source == "sina" and q.traded
    assert q.limit_up is None and q.limit_down is None
    assert q.ts.date() == _date(2026, 12, 30)


def test_the_two_sources_agree_once_units_are_converted():
    tencent = sources.parse_tencent_stocks(_fix("tencent_stocks.bin"), BIG).quotes
    sina = sources.parse_sina_stocks(_fix("sina_stocks.bin"), BIG).quotes
    for symbol in BIG:
        a, b = tencent[symbol], sina[symbol]
        assert (a.prev_close, a.open) == (b.prev_close, b.open), symbol
        # 两次请求隔了不到一秒，成交量和成交额只会差一点；单位弄错的话会差一百倍、一万倍。
        assert abs(a.volume / b.volume - 1) < 0.02 and abs(a.amount / b.amount - 1) < 0.02, symbol


def test_suspended_stocks_are_flagged_by_both_sources_and_never_count_as_traded():
    for got in (sources.parse_tencent_stocks(_fix("tencent_stocks_mixed.bin"), MIXED),
                sources.parse_sina_stocks(_fix("sina_stocks_mixed.bin"), MIXED)):
        assert not got.errors
        assert {s for s, q in got.quotes.items() if q.halted} == set(HALTED)
        assert all(not got.quotes[s].traded and got.quotes[s].price == got.quotes[s].prev_close
                   for s in HALTED)
        assert got.quotes["600519"].traded


def test_a_suspended_stock_priced_at_zero_by_sina_falls_back_to_the_previous_close():
    raw = _mutate_sina(_fix("sina_stocks_mixed.bin"), "sz000656", 3, "0.000")
    q = sources.parse_sina_stocks(raw, MIXED).quotes["000656"]
    assert q.halted and q.price == q.prev_close == 0.41


def test_a_trading_stock_priced_at_zero_is_unreadable_not_free():
    raw = _mutate_sina(_fix("sina_stocks.bin"), "sh600519", 3, "0.000")
    got = sources.parse_sina_stocks(raw, BIG)
    assert "600519" in got.errors and "600519" not in got.quotes and len(got.quotes) == len(BIG) - 1


def test_one_unreadable_stock_does_not_spoil_the_rest():
    raw = _mutate(_fix("tencent_stocks.bin"), "sz000333", 3, "abc")
    got = sources.parse_tencent_stocks(raw, [*BIG, "600000"])
    assert set(got.errors) == {"000333", "600000"} and set(got.quotes) == set(BIG) - {"000333"}
    assert "没有这一只" in got.errors["600000"]


def test_a_tencent_stock_line_shifted_by_one_field_is_caught():
    text = _fix("tencent_stocks.bin").decode("gbk")
    shifted = text.replace('v_sh600519="1~', 'v_sh600519="1~X~', 1).encode("gbk")
    got = sources.parse_tencent_stocks(shifted, BIG)
    assert "600519" in got.errors and "600519" not in got.quotes


def test_high_and_low_must_bracket_the_price():
    raw = _mutate(_fix("tencent_stocks.bin"), "sh600519", 34, "1600.00")
    assert "高低价" in sources.parse_tencent_stocks(raw, BIG).errors["600519"]
    raw = _mutate_sina(_fix("sina_stocks.bin"), "sh600519", 4, "1.000")
    assert "高低价" in sources.parse_sina_stocks(raw, BIG).errors["600519"]


@pytest.mark.parametrize("junk", ["nan", "inf", "-inf"])
def test_a_number_that_is_not_finite_is_unreadable(junk):
    raw = _mutate(_fix("tencent_stocks.bin"), "sh600519", 4, junk)
    assert "不是数字" in sources.parse_tencent_stocks(raw, BIG).errors["600519"]
    raw = _mutate_sina(_fix("sina_stocks.bin"), "sh600519", 2, junk)
    assert "不是数字" in sources.parse_sina_stocks(raw, BIG).errors["600519"]
    exact = sources.parse_tencent_stocks(_fix("tencent_stocks.bin"), BIG).quotes["600519"].amount
    raw = _mutate(_fix("tencent_stocks.bin"), "sh600519", 57, junk)
    rounded = sources.parse_tencent_stocks(raw, BIG).quotes["600519"].amount
    assert rounded > 0 and abs(rounded / exact - 1) < 1e-4


def test_missing_limit_prices_keep_the_quote():
    raw = _mutate(_fix("tencent_stocks.bin"), "sh600519", 47, "")
    q = sources.parse_tencent_stocks(raw, BIG).quotes["600519"]
    assert q.limit_up is None and q.limit_down is None and q.price > 0


def test_codes_the_source_does_not_know_are_errors_of_their_own_not_a_failed_parse():
    got = sources.parse_tencent_stocks(b'v_pv_none_match="1";', ["600519"])
    assert got.quotes == {} and got.errors == {"600519": "腾讯返回里没有这一只"}
    got = sources.parse_sina_stocks(b'var hq_str_sh600519="";', ["600519"])
    assert got.quotes == {} and got.errors == {"600519": "新浪返回里没有这一只"}
    assert sources.parse_tencent_stocks(b"", []) == sources.StockQuotes({}, {})


def test_the_index_line_gives_each_source_its_own_clock():
    assert sources.tencent_time(_fix("tencent_stocks.bin"), "sh000001") == datetime(2026, 12, 30, 14, 19, 30)
    assert sources.sina_time(_fix("sina_stocks.bin"), "sh000001") == datetime(2026, 12, 30, 14, 19, 29)
    assert sources.tencent_time(_fix("tencent_stocks.bin"), "sh999999") is None
    assert sources.sina_time(b"garbage", "sh000001") is None
