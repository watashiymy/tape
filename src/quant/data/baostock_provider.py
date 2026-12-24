from __future__ import annotations

import socket
import time
from collections.abc import Callable
from datetime import date

import baostock as bs
import pandas as pd
from baostock.common import contants as bs_constants
from baostock.common import context as bs_context
from baostock.util import socketutil

from quant.data.provider import DataProvider

_K_FIELDS = "date,open,high,low,close,volume,amount,tradestatus,isST"
_NUM_COLS = ["open", "high", "low", "close", "volume", "amount"]
_EMPTY_COLS = _NUM_COLS + ["adj_factor", "trade_status", "is_st"]
_MAINBOARD_PREFIXES = ("sh.60", "sz.00")
_MIN_LISTED_NATURAL_DAYS = 400  # 约合 270 根 K 线，新股暖机用

# 多少秒收不到任何数据就算断了，不是整个请求的时限：一直在来数据的慢请求不受影响。
LOGIN_QUIET_S = 20.0
QUERY_QUIET_S = 45.0
# 清单与快照要等数据源先算完才开始回；实测清单分几次请求、合计最长 133 秒，快照单次最长 37 秒。
BULK_QUIET_S = 120.0
RECONNECT_WAITS_S = (5.0, 30.0)
_NETWORK_ERROR = "10002007"


def to_bs_code(symbol: str) -> str:
    return ("sh." if symbol.startswith("6") else "sz.") + symbol


class BaostockError(RuntimeError):
    SESSION_CODES = frozenset({"10001001", "10001003", "10001007", "10002001", "10002002",
                               "10002003", "10002004", "10002005", "10002006", "10002007", "10002008"})

    def __init__(self, code: str, msg: str):
        super().__init__(f"baostock 错误 {code}: {msg}")
        self.code = code
        self.msg = msg

    @property
    def is_session_error(self) -> bool:
        return self.code in self.SESSION_CODES


class SourceUnavailable(BaostockError):
    """重新登录若干次之后仍然取不到，调用方不用再重试。"""


class SnapshotInvalid(ValueError):
    pass


class _Socket(socket.socket):
    def recv(self, *args):
        data = super().recv(*args)
        # 对方断开后 recv 一直返回空串，baostock 的读取循环不认这个，会空转下去。
        if not data:
            raise ConnectionError("数据源断开了连接")
        return data


def _connect(_self, api_key: str) -> None:
    bs_context.default_socket = None
    host = (bs_constants.BAOSTOCK_VIP_SERVER_IP if api_key.startswith("bs-")
            else bs_constants.BAOSTOCK_SERVER_IP)
    sock = _Socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(LOGIN_QUIET_S)
    try:
        sock.connect((host, bs_constants.BAOSTOCK_SERVER_PORT))
    except OSError as e:
        sock.close()
        raise BaostockError(_NETWORK_ERROR, f"连接失败（{e}）") from e
    bs_context.default_socket = sock


_library_send = socketutil.send_msg


def _send(msg: str) -> str:
    """baostock 收发失败时只返回 None，翻页时会被当成「已经读完」，半截数据就混过去了。"""
    reply = _library_send(msg)
    if reply is None or not reply.strip():
        _close_socket()
        raise BaostockError(_NETWORK_ERROR, "网络接收错误")
    return reply


# baostock 没有设超时的入口，只能换掉它建连接和收发的两个函数。
socketutil.SocketUtil.connect = _connect
socketutil.send_msg = _send


def _close_socket() -> None:
    sock = getattr(bs_context, "default_socket", None)
    if sock is not None:
        sock.close()
        bs_context.default_socket = None


def _allow_quiet(seconds: float) -> None:
    sock = getattr(bs_context, "default_socket", None)
    if sock is not None:
        sock.settimeout(seconds)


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
    def __init__(self):
        self._online = False
        self._gave_up = False

    def __enter__(self):
        # 这一行与下面重连那一行，面板靠它们显示阶段（runner/progress.py），改字要两边一起改。
        print("正在连接数据源…", flush=True)
        self._ask(lambda: None)
        return self

    def __exit__(self, *exc):
        if self._online:
            _allow_quiet(LOGIN_QUIET_S)
            try:
                bs.logout()
            except BaostockError:
                pass
        self._drop()
        return False

    def _login(self) -> None:
        _check(bs.login())
        self._online = True

    def _drop(self) -> None:
        # 不能用 bs.logout()：它会在这条已经不回应的连接上再等一次。
        _close_socket()
        self._online = False

    def _ask[T](self, query: Callable[[], T], quiet_s: float | None = None) -> T:
        """连接断了就重新登录再问一遍：超时的那条连接里可能还有没读完的旧回应，接着用会张冠李戴。"""
        # 已经放弃过一次就只试一遍，免得后面每个请求都再等满全部重试。
        waits = () if self._gave_up else RECONNECT_WAITS_S
        for attempt in range(len(waits) + 1):
            try:
                if not self._online:
                    self._login()
                _allow_quiet(QUERY_QUIET_S if quiet_s is None else quiet_s)
                answer = query()
            except BaostockError as e:
                if not e.is_session_error:
                    raise
                self._drop()
                if attempt == len(waits):
                    self._gave_up = True
                    raise SourceUnavailable(e.code, e.msg) from e
                print(f"与数据源的连接中断（{e.msg}），{waits[attempt]:.0f} 秒后重连"
                      f"（第 {attempt + 1}/{len(waits)} 次）", flush=True)
                time.sleep(waits[attempt])
            else:
                self._gave_up = False
                return answer

    def get_daily_bars(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        code = to_bs_code(symbol)
        df = self._ask(lambda: _fetch(bs.query_history_k_data_plus(
            code, _K_FIELDS, start_date=str(start), end_date=str(end),
            frequency="d", adjustflag="3")))  # 3 = 不复权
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

    def _adj_factor_series(self, code: str, end: date) -> pd.Series:
        # 因子只在除权日有记录，必须从上市起取再 ffill；从查询区间起取会漏掉之前的累积值。
        # backAdjustFactor 本身就是累积值，不用再累乘。
        return _factors_to_series(self._ask(lambda: _fetch(
            bs.query_adjust_factor(code=code, start_date="1990-01-01", end_date=str(end)))))

    def get_index_daily(self, index_code: str, start: date, end: date) -> pd.DataFrame:
        code = "sh." + index_code if index_code.startswith("0") else index_code
        df = self._ask(lambda: _fetch(bs.query_history_k_data_plus(
            code, "date,close", start_date=str(start), end_date=str(end),
            frequency="d", adjustflag="3")))
        if df.empty:
            raise ValueError(f"指数 {index_code} 在 {start}~{end} 无数据（检查代码前缀是否为 sh./sz.）")
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()
        df["close"] = pd.to_numeric(df["close"], errors="coerce")
        return df

    def get_all_symbols(self, as_of: date) -> pd.DataFrame:
        all_df = self._ask(lambda: _fetch(bs.query_all_stock(day=str(as_of))), BULK_QUIET_S)
        if all_df.empty:
            raise ValueError(f"query_all_stock({as_of}) 返回空：{as_of} 非交易日，"
                             "或当日清单尚未更新（约 17:30 后可用）")
        basic_df = self._ask(lambda: _fetch(bs.query_stock_basic()), BULK_QUIET_S)
        return _filter_scan_universe(all_df, basic_df, as_of)

    def get_trade_calendar(self, start: date, end: date) -> list[date]:
        df = self._ask(lambda: _fetch(
            bs.query_trade_dates(start_date=str(start), end_date=str(end))))
        trading = df[df["is_trading_day"] == "1"]
        return [d.date() for d in pd.to_datetime(trading["calendar_date"])]

    def get_market_snapshot(self, day: date) -> pd.DataFrame:
        # 这里只超时、不重连：run_market_breadth.py 自己会重新登录，两层都重试会乘起来。
        _allow_quiet(BULK_QUIET_S)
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
