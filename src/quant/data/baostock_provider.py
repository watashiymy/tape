from __future__ import annotations

from datetime import date

import baostock as bs
import pandas as pd

from quant.data.provider import DataProvider

_K_FIELDS = "date,open,high,low,close,volume,amount,tradestatus,isST"
_NUM_COLS = ["open", "high", "low", "close", "volume", "amount"]
_EMPTY_COLS = _NUM_COLS + ["adj_factor", "trade_status", "is_st"]
_MAINBOARD_PREFIXES = ("sh.60", "sz.00")
_MIN_LISTED_NATURAL_DAYS = 400  # 约合 270 根 K 线，新股暖机用


def to_bs_code(symbol: str) -> str:
    return ("sh." if symbol.startswith("6") else "sz.") + symbol


class BaostockError(RuntimeError):
    SESSION_CODES = frozenset({"10001001", "10001003", "10001007", "10002001", "10002002",
                               "10002003", "10002004", "10002005", "10002006", "10002007", "10002008"})

    def __init__(self, code: str, msg: str):
        super().__init__(f"baostock 错误 {code}: {msg}")
        self.code = code

    @property
    def is_session_error(self) -> bool:
        return self.code in self.SESSION_CODES


class SnapshotInvalid(ValueError):
    pass


def _check(rs) -> None:
    if rs.error_code != "0":
        raise BaostockError(rs.error_code, rs.error_msg)


SNAPSHOT_MIN_ROWS = 4000
SNAPSHOT_COLUMNS = ["code", "close", "preclose", "tradestatus", "isST"]


def _fetch(rs) -> pd.DataFrame:
    """不能改用 rs.get_data()：baostock 0.9.3 翻页时调用了 pandas 已删除的 DataFrame.append，结果恰好满 2000 行就会崩。"""
    _check(rs)
    rows = []
    while rs.error_code == "0" and rs.next():
        rows.append(rs.get_row_data())
    # 翻页失败时 next() 只是返回 False，和读完了分不出来；这里不查，半截历史会被当成完整数据。
    _check(rs)
    return pd.DataFrame(rows, columns=rs.fields)


def _factors_to_series(fac: pd.DataFrame) -> pd.Series:
    if fac.empty:
        # 空表也要给 DatetimeIndex，否则 reindex(method="ffill") 会报 dtype 不可比。
        return pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    idx = pd.to_datetime(fac["dividOperateDate"])
    return pd.Series(fac["backAdjustFactor"].astype(float).values, index=idx).sort_index()


def _filter_scan_universe(all_df: pd.DataFrame, basic_df: pd.DataFrame,
                          as_of: date) -> pd.DataFrame:
    df = all_df[["code", "code_name"]].merge(
        basic_df[["code", "ipoDate", "type", "status"]], on="code", how="inner")
    mainboard = df["code"].str.startswith(_MAINBOARD_PREFIXES)
    not_st = ~df["code_name"].str.contains("ST")
    listed_stock = (df["type"] == "1") & (df["status"] == "1")
    ipo = pd.to_datetime(df["ipoDate"], errors="coerce")
    seasoned = ipo <= pd.Timestamp(as_of) - pd.Timedelta(days=_MIN_LISTED_NATURAL_DAYS)
    df = df[mainboard & not_st & listed_stock & seasoned]
    out = pd.DataFrame({"symbol": df["code"].str[3:], "name": df["code_name"]})
    return out.sort_values("symbol").reset_index(drop=True)


class BaostockProvider(DataProvider):
    def __enter__(self):
        _check(bs.login())
        return self

    def __exit__(self, *exc):
        bs.logout()
        return False

    def get_daily_bars(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        code = to_bs_code(symbol)
        rs = bs.query_history_k_data_plus(
            code, _K_FIELDS, start_date=str(start), end_date=str(end),
            frequency="d", adjustflag="3")  # 3 = 不复权
        df = _fetch(rs)
        if df.empty:
            return pd.DataFrame(columns=_EMPTY_COLS,
                                index=pd.DatetimeIndex([], name="date"))
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()
        for c in _NUM_COLS:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df["trade_status"] = pd.to_numeric(df.pop("tradestatus"), errors="coerce").fillna(0).astype(int)
        df["is_st"] = pd.to_numeric(df.pop("isST"), errors="coerce").fillna(0).astype(int)
        df["adj_factor"] = self._adj_factor_series(code, end).reindex(df.index, method="ffill").fillna(1.0)
        return df[_EMPTY_COLS]

    @staticmethod
    def _adj_factor_series(code: str, end: date) -> pd.Series:
        # 因子只在除权日有记录，必须从上市起取再 ffill；从查询区间起取会漏掉之前的累积值。
        # backAdjustFactor 本身就是累积值，不用再累乘。
        rs = bs.query_adjust_factor(code=code, start_date="1990-01-01", end_date=str(end))
        return _factors_to_series(_fetch(rs))

    def get_index_daily(self, index_code: str, start: date, end: date) -> pd.DataFrame:
        code = "sh." + index_code if index_code.startswith("0") else index_code
        rs = bs.query_history_k_data_plus(
            code, "date,close", start_date=str(start), end_date=str(end),
            frequency="d", adjustflag="3")
        df = _fetch(rs)
        if df.empty:
            raise ValueError(f"指数 {index_code} 在 {start}~{end} 无数据（检查代码前缀是否为 sh./sz.）")
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()
        df["close"] = pd.to_numeric(df["close"], errors="coerce")
        return df

    def get_all_symbols(self, as_of: date) -> pd.DataFrame:
        all_df = _fetch(bs.query_all_stock(day=str(as_of)))
        if all_df.empty:
            raise ValueError(f"query_all_stock({as_of}) 返回空：{as_of} 非交易日，"
                             "或当日清单尚未更新（约 17:30 后可用）")
        basic_df = _fetch(bs.query_stock_basic())
        return _filter_scan_universe(all_df, basic_df, as_of)

    def get_trade_calendar(self, start: date, end: date) -> list[date]:
        rs = bs.query_trade_dates(start_date=str(start), end_date=str(end))
        df = _fetch(rs)
        trading = df[df["is_trading_day"] == "1"]
        return [d.date() for d in pd.to_datetime(trading["calendar_date"])]

    def get_market_snapshot(self, day: date) -> pd.DataFrame:
        df = _fetch(bs.query_daily_history_k_AStock(date=str(day)))
        if df.empty:
            return pd.DataFrame(columns=SNAPSHOT_COLUMNS)
        if (df["date"] != str(day)).any():
            raise SnapshotInvalid(f"{day} 的快照里混有别的日期：{sorted(set(df['date']) - {str(day)})}")
        if len(df) < SNAPSHOT_MIN_ROWS:
            raise SnapshotInvalid(f"{day} 的快照只有 {len(df)} 行，少于 {SNAPSHOT_MIN_ROWS}（可能入库中途）")
        if df["code"].duplicated().any():
            raise SnapshotInvalid(f"{day} 的快照代码重复")
        if not df["code"].str.match(r"^(sh|sz)\.").all():
            raise SnapshotInvalid(f"{day} 的快照有非 sh./sz. 前缀的代码")
        out = pd.DataFrame({
            "code": df["code"].astype(str),
            "close": pd.to_numeric(df["close"], errors="coerce"),
            "preclose": pd.to_numeric(df["preclose"], errors="coerce"),
            "tradestatus": pd.to_numeric(df["tradestatus"], errors="coerce").fillna(0).astype(int),
            "isST": pd.to_numeric(df["isST"], errors="coerce").fillna(0).astype(int),
        })
        trading = out["tradestatus"] == 1
        if (out.loc[trading, "preclose"] <= 0).any() or out.loc[trading, "close"].isna().any():
            raise SnapshotInvalid(f"{day} 的快照里交易中的行有无效价格")
        pct = pd.to_numeric(df["pctChg"], errors="coerce")
        calc = (out["close"] / out["preclose"] - 1) * 100
        bad = trading & pct.notna() & ((pct - calc).abs() > 1e-3)
        if bad.any():
            raise SnapshotInvalid(f"{day} 的快照 pctChg 与 close/preclose 对不上：{out.loc[bad, 'code'].head(3).tolist()}")
        return out
