from datetime import date

import pandas as pd
import pytest

from quant.data import baostock_provider as bp
from quant.data.baostock_provider import (_factors_to_series, _fetch,
                                          _filter_scan_universe, to_bs_code)


class FakeResultSet:
    fields = ["date", "close"]

    def __init__(self, rows, fail_after=None):
        self._rows = rows
        self._i = 0
        self._fail_after = fail_after
        self.error_code = "0"
        self.error_msg = ""

    def next(self):
        # 照 baostock 的行为：翻页失败时不抛异常，只写 error_code 再返回 False，看起来和读完了一样。
        if self._fail_after is not None and self._i == self._fail_after:
            self.error_code = "10002"
            self.error_msg = "网络接收错误"
            return False
        return self._i < len(self._rows)

    def get_row_data(self):
        row = self._rows[self._i]
        self._i += 1
        return row


def test_to_bs_code():
    assert to_bs_code("600519") == "sh.600519"
    assert to_bs_code("000333") == "sz.000333"
    assert to_bs_code("300750") == "sz.300750"


def test_fetch_reads_all_rows():
    df = _fetch(FakeResultSet([["2024-01-02", "10"], ["2024-01-03", "11"]]))
    assert list(df["close"]) == ["10", "11"]


def test_fetch_raises_when_first_page_failed():
    rs = FakeResultSet([])
    rs.error_code, rs.error_msg = "10001", "登录失效"
    with pytest.raises(RuntimeError, match="10001"):
        _fetch(rs)


def test_fetch_raises_when_pagination_fails_midway():
    rows = [["2024-01-02", "10"], ["2024-01-03", "11"], ["2024-01-04", "12"]]
    with pytest.raises(RuntimeError, match="10002"):
        _fetch(FakeResultSet(rows, fail_after=2))


def test_factors_to_series_empty_table_supports_ffill_reindex():
    s = _factors_to_series(pd.DataFrame(columns=["dividOperateDate", "backAdjustFactor"]))
    idx = pd.DatetimeIndex(["2024-01-02", "2024-01-03"])
    out = s.reindex(idx, method="ffill")
    assert out.isna().all()
    assert out.fillna(1.0).tolist() == [1.0, 1.0]


def test_factors_to_series_converts_types_and_sorts():
    fac = pd.DataFrame({"dividOperateDate": ["2024-06-14", "2023-06-30"],
                        "backAdjustFactor": ["1.30", "1.20"]})
    s = _factors_to_series(fac)
    assert list(s.index) == [pd.Timestamp("2023-06-30"), pd.Timestamp("2024-06-14")]
    assert s.tolist() == [1.20, 1.30]
    assert s.dtype == "float64"


AS_OF = date(2026, 8, 21)
OLD_IPO = "2001-08-27"


def _all_df(*rows):
    return pd.DataFrame(
        [{"code": c, "tradeStatus": (r[2] if len(r) > 2 else "1"), "code_name": n}
         for r in rows for c, n in [(r[0], r[1])]],
        columns=["code", "tradeStatus", "code_name"])


def _basic_df(*rows):
    return pd.DataFrame(
        [{"code": r[0], "code_name": r[1],
          "ipoDate": (r[2] if len(r) > 2 else OLD_IPO), "outDate": "",
          "type": (r[3] if len(r) > 3 else "1"),
          "status": (r[4] if len(r) > 4 else "1")}
         for r in rows],
        columns=["code", "code_name", "ipoDate", "outDate", "type", "status"])


def test_scan_universe_keeps_mainboard_and_strips_prefix():
    out = _filter_scan_universe(
        _all_df(("sh.600519", "贵州茅台"), ("sh.601318", "中国平安"),
                ("sh.603259", "药明康德"), ("sz.000333", "美的集团"),
                ("sz.002594", "比亚迪")),
        _basic_df(("sh.600519", "贵州茅台"), ("sh.601318", "中国平安"),
                  ("sh.603259", "药明康德"), ("sz.000333", "美的集团"),
                  ("sz.002594", "比亚迪")),
        AS_OF)
    assert list(out.columns) == ["symbol", "name"]
    assert sorted(out["symbol"]) == ["000333", "002594", "600519", "601318", "603259"]
    assert set(out["name"]) == {"贵州茅台", "中国平安", "药明康德", "美的集团", "比亚迪"}
    assert (out["symbol"].str.len() == 6).all()


def test_scan_universe_drops_non_mainboard_prefixes():
    out = _filter_scan_universe(
        _all_df(("sh.688111", "金山办公"), ("sz.300750", "宁德时代"),
                ("bj.832566", "梓橦宫"), ("sh.600519", "贵州茅台")),
        _basic_df(("sh.688111", "金山办公"), ("sz.300750", "宁德时代"),
                  ("bj.832566", "梓橦宫"), ("sh.600519", "贵州茅台")),
        AS_OF)
    assert list(out["symbol"]) == ["600519"]


def test_scan_universe_drops_indexes():
    out = _filter_scan_universe(
        _all_df(("sh.000001", "上证综合指数"), ("sz.399001", "深证成指"),
                ("sz.000998", "假想指数"), ("sz.000333", "美的集团")),
        _basic_df(("sh.000001", "上证综合指数", "1991-07-15", "2"),
                  ("sz.399001", "深证成指", "1994-01-03", "2"),
                  # 前缀和主板股票一样的指数，只有 type 能区分。
                  ("sz.000998", "假想指数", OLD_IPO, "2"),
                  ("sz.000333", "美的集团")),
        AS_OF)
    assert list(out["symbol"]) == ["000333"]


def test_scan_universe_drops_st_names():
    out = _filter_scan_universe(
        _all_df(("sh.600876", "ST凯盛"), ("sz.000004", "*ST国华"),
                ("sh.600606", "S*ST绿庭"), ("sh.600519", "贵州茅台")),
        _basic_df(("sh.600876", "ST凯盛"), ("sz.000004", "*ST国华"),
                  ("sh.600606", "S*ST绿庭"), ("sh.600519", "贵州茅台")),
        AS_OF)
    assert list(out["symbol"]) == ["600519"]


def test_scan_universe_drops_young_ipo_with_400d_boundary():
    out = _filter_scan_universe(
        _all_df(("sh.605599", "恰好四百"), ("sz.001999", "新股次新"),
                ("sh.600519", "贵州茅台")),
        # 距 2026-08-21：2025-07-17 正好 400 天，2025-07-18 是 399 天。
        _basic_df(("sh.605599", "恰好四百", "2025-07-17"),
                  ("sz.001999", "新股次新", "2025-07-18"),
                  ("sh.600519", "贵州茅台")),
        AS_OF)
    assert sorted(out["symbol"]) == ["600519", "605599"]


def test_scan_universe_drops_delisted_and_missing_basic():
    out = _filter_scan_universe(
        _all_df(("sh.600001", "邯郸钢铁"), ("sh.600002", "齐鲁石化"),
                ("sh.600519", "贵州茅台")),
        _basic_df(("sh.600001", "邯郸钢铁", OLD_IPO, "1", "0"),
                  ("sh.600519", "贵州茅台")),
        AS_OF)
    assert list(out["symbol"]) == ["600519"]


def test_scan_universe_output_sorted_and_reindexed():
    out = _filter_scan_universe(
        _all_df(("sh.600519", "贵州茅台"), ("sz.000333", "美的集团"),
                ("sh.600036", "招商银行")),
        _basic_df(("sh.600519", "贵州茅台"), ("sz.000333", "美的集团"),
                  ("sh.600036", "招商银行")),
        AS_OF)
    assert list(out["symbol"]) == ["000333", "600036", "600519"]
    assert list(out.index) == [0, 1, 2]


class _RS:
    def __init__(self, code="0", msg="", rows=(), fields=()):
        self.error_code, self.error_msg, self.fields = code, msg, list(fields)
        self._rows, self._i = list(rows), 0

    def next(self):
        if self._i < len(self._rows):
            self._i += 1
            return True
        return False

    def get_row_data(self):
        return self._rows[self._i - 1]


def test_check_raises_an_error_that_carries_the_code():
    with pytest.raises(bp.BaostockError) as ei:
        bp._check(_RS(code="10001001", msg="用户未登录"))
    assert ei.value.code == "10001001" and isinstance(ei.value, RuntimeError)
    assert bp.BaostockError("10001001", "x").is_session_error
    assert not bp.BaostockError("10004011", "x").is_session_error


def test_market_snapshot_converts_types_and_validates(monkeypatch):
    rows = [["2026-09-23", "sh.600000", "9.03", "9.07", "8.97", "8.98", "9.04", "1", "1", "3", "0.16",
             "1", "-0.6637", "5.8", "0.4", "1", "1", "0"],
            ["2026-09-23", "sz.000001", "1", "1", "1", "1", "1", "", "", "3", "", "0", "", "", "", "", "", "0"]]
    fields = "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST".split(",")
    monkeypatch.setattr(bp.bs, "query_daily_history_k_AStock", lambda date: _RS(rows=rows, fields=fields))
    monkeypatch.setattr(bp, "SNAPSHOT_MIN_ROWS", 1)
    df = bp.BaostockProvider().get_market_snapshot(pd.Timestamp("2026-09-23").date())
    assert list(df.columns) == ["code", "close", "preclose", "tradestatus", "isST"]
    assert df["tradestatus"].tolist() == [1, 0] and df["isST"].dtype.kind == "i"
    assert df["close"].dtype.kind == "f"


def test_market_snapshot_rejects_rows_of_another_day(monkeypatch):
    rows = [["2026-09-22", "sh.600000", "9", "9", "9", "9", "9", "1", "1", "3", "0", "1", "0", "", "", "", "", "0"]]
    fields = "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST".split(",")
    monkeypatch.setattr(bp.bs, "query_daily_history_k_AStock", lambda date: _RS(rows=rows, fields=fields))
    monkeypatch.setattr(bp, "SNAPSHOT_MIN_ROWS", 1)
    with pytest.raises(bp.SnapshotInvalid, match="日期"):
        bp.BaostockProvider().get_market_snapshot(pd.Timestamp("2026-09-23").date())


def test_market_snapshot_rejects_pctchg_mismatch_and_bad_prefix(monkeypatch):
    fields = "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST".split(",")
    bad_pct = [["2026-09-23", "sh.600000", "9", "9", "9", "9.9", "9.0", "1", "1", "3", "0", "1", "5.0", "", "", "", "", "0"]]
    monkeypatch.setattr(bp.bs, "query_daily_history_k_AStock", lambda date: _RS(rows=bad_pct, fields=fields))
    monkeypatch.setattr(bp, "SNAPSHOT_MIN_ROWS", 1)
    with pytest.raises(bp.SnapshotInvalid, match="pctChg"):
        bp.BaostockProvider().get_market_snapshot(pd.Timestamp("2026-09-23").date())
    bj = [["2026-09-23", "bj.920001", "9", "9", "9", "9", "9", "1", "1", "3", "0", "1", "0", "", "", "", "", "0"]]
    monkeypatch.setattr(bp.bs, "query_daily_history_k_AStock", lambda date: _RS(rows=bj, fields=fields))
    with pytest.raises(bp.SnapshotInvalid, match="前缀"):
        bp.BaostockProvider().get_market_snapshot(pd.Timestamp("2026-09-23").date())


def test_empty_snapshot_returns_empty_frame_not_error(monkeypatch):
    monkeypatch.setattr(bp.bs, "query_daily_history_k_AStock", lambda date: _RS(rows=[], fields=[]))
    df = bp.BaostockProvider().get_market_snapshot(pd.Timestamp("2026-09-23").date())
    assert df.empty
