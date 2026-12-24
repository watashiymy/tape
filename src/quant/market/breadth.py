"""缺快照的日子当作一根值为 NaN 的 K 线参与滚动：窗口只要跨过缺口，结果就是 NaN，自然不计入分子分母。
窗口按实际交易的天数数，停牌日不算。
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

WINDOWS = (20, 60, 200)
HIGH_LOW_WINDOW = 250
REL_TOL = 1e-9


def _columns(windows: tuple[int, ...]) -> list[str]:
    return ["date"] + [c for n in windows for c in (f"above{n}", f"n{n}")] + ["new_high", "new_low", "n_hl"]


COLUMNS = _columns(WINDOWS)


def _wide(snaps: dict[date, pd.DataFrame], days: list[date], col: str) -> pd.DataFrame:
    return _wide_frames(snaps, days, (col,))[col]


def _wide_frames(snaps: dict[date, pd.DataFrame], days: list[date],
                  cols: tuple[str, ...]) -> dict[str, pd.DataFrame]:
    frames, present_days = [], []
    for d in days:
        df = snaps.get(d)
        if df is None:
            continue
        frames.append(df.set_index("code")[list(cols)])
        present_days.append(d)
    if not frames:
        empty = pd.DataFrame(index=days)
        return {c: empty.copy() for c in cols}
    combined = pd.concat(frames, axis=1, keys=present_days)
    return {c: combined.xs(c, axis=1, level=1).T.reindex(index=days) for c in cols}


def _listed_mask(close: pd.DataFrame) -> pd.DataFrame:
    """首次与最后一次出现之间的日子都算应该有行情，这中间的 NaN 才是缺口。"""
    present = close.notna()
    first = present.idxmax()
    last = present[::-1].idxmax()
    idx = np.fromiter((d.toordinal() for d in close.index), dtype=np.int64, count=len(close.index))
    first_ord = np.fromiter((d.toordinal() for d in first.to_numpy()), dtype=np.int64, count=len(first))
    last_ord = np.fromiter((d.toordinal() for d in last.to_numpy()), dtype=np.int64, count=len(last))
    mask_vals = (idx[:, None] >= first_ord[None, :]) & (idx[:, None] <= last_ord[None, :])
    return pd.DataFrame(mask_vals, index=close.index, columns=close.columns)


def _adjusted_close_from_frames(close: pd.DataFrame, pre: pd.DataFrame, tradestatus: pd.DataFrame) -> pd.DataFrame:
    close = close.astype(float)
    pre = pre.astype(float)
    trading = tradestatus.fillna(0).astype(int) == 1
    listed = _listed_mask(close)
    ratio = close / pre
    ratio = ratio.where(trading & (pre > 0), 1.0)  # 停牌或昨收无效：不涨不跌
    ratio = ratio.where(~(listed & close.isna()), np.nan)  # 缺行情：断开后面的复权链
    ratio = ratio.where(listed, 1.0)  # 未上市或已退市
    adj = ratio.cumprod()
    return adj.where(listed)


def adjusted_close(snaps: dict[date, pd.DataFrame], days: list[date]) -> pd.DataFrame:
    frames = _wide_frames(snaps, days, ("close", "preclose", "tradestatus"))
    return _adjusted_close_from_frames(frames["close"], frames["preclose"], frames["tradestatus"])


def bar_index(snaps: dict[date, pd.DataFrame], days: list[date]) -> pd.DataFrame:
    trading = (_wide(snaps, days, "tradestatus").fillna(0).astype(int) == 1)
    return trading.cumsum()


def _rolling_on_bars_reference(adj: pd.DataFrame, trading: pd.DataFrame, n: int, fn: str) -> pd.DataFrame:
    """逐列的慢实现，只给测试核对向量化版本用。"""
    out = pd.DataFrame(np.nan, index=adj.index, columns=adj.columns)
    for code in adj.columns:
        col = adj[code]
        on_bars = col[trading[code] | col.isna()]
        rolled = getattr(on_bars.rolling(n, min_periods=n), fn)()
        out[code] = rolled.reindex(adj.index)
    return out


def _compact_bars(adj: pd.DataFrame, trading: pd.DataFrame):
    """把每只股票的 K 线压紧成一列、左边补 NaN 对齐到同一长度，这样整张表可以一次滑窗算完。
    返回压紧后的矩阵、原表里算作一根的格子（行、列下标）、以及这些格子在矩阵里的行号。
    """
    use = (trading.to_numpy() | np.isnan(adj.to_numpy()))
    adj_vals = adj.to_numpy()
    n_codes = adj_vals.shape[1]
    cnt = use.sum(axis=0)
    max_len = int(cnt.max()) if cnt.size else 0
    ordinal = use.cumsum(axis=0)
    pad = max_len - cnt
    dest_row = ordinal - 1 + pad
    rows_idx, cols_idx = np.nonzero(use)
    vals = np.full((max_len, n_codes), np.nan)
    dest = dest_row[rows_idx, cols_idx]
    vals[dest, cols_idx] = adj_vals[rows_idx, cols_idx]
    return vals, rows_idx, cols_idx, dest


def _rolling_on_bars(adj: pd.DataFrame, trading: pd.DataFrame, n: int, fn: str) -> pd.DataFrame:
    vals, rows_idx, cols_idx, dest = _compact_bars(adj, trading)
    max_len, n_codes = vals.shape
    out = np.full(adj.shape, np.nan)
    if rows_idx.size and max_len >= n:
        windows = sliding_window_view(vals, n, axis=0)  # (max_len-n+1, n_codes, n)
        reduced = getattr(np, fn)(windows, axis=-1)
        rolled_full = np.full((max_len, n_codes), np.nan)
        rolled_full[n - 1:] = reduced
        out[rows_idx, cols_idx] = rolled_full[dest, cols_idx]
    return pd.DataFrame(out, index=adj.index, columns=adj.columns)


def compute(snaps: dict[date, pd.DataFrame], days: list[date],
            windows: tuple[int, ...] = WINDOWS, high_low_window: int = HIGH_LOW_WINDOW) -> pd.DataFrame:
    days = sorted(days)
    present = [d in snaps for d in days]
    if not any(present):
        return pd.DataFrame(columns=_columns(windows))
    frames = _wide_frames(snaps, days, ("close", "preclose", "tradestatus", "isST"))
    adj = _adjusted_close_from_frames(frames["close"], frames["preclose"], frames["tradestatus"])
    trading = (frames["tradestatus"].fillna(0).astype(int) == 1)
    st = (frames["isST"].fillna(0).astype(int) == 1)
    eligible = trading & ~st & adj.notna()
    rows = {"date": list(adj.index)}
    for n in windows:
        ma = _rolling_on_bars(adj, trading, n, "mean")
        ok = eligible & ma.notna()
        above = ok & (adj > ma * (1 + REL_TOL))
        rows[f"above{n}"] = above.sum(axis=1).astype(int).tolist()
        rows[f"n{n}"] = ok.sum(axis=1).astype(int).tolist()
    hi = _rolling_on_bars(adj, trading, high_low_window, "max")
    lo = _rolling_on_bars(adj, trading, high_low_window, "min")
    ok = eligible & hi.notna()
    rows["new_high"] = (ok & (adj >= hi * (1 - REL_TOL))).sum(axis=1).astype(int).tolist()
    rows["new_low"] = (ok & (adj <= lo * (1 + REL_TOL))).sum(axis=1).astype(int).tolist()
    rows["n_hl"] = ok.sum(axis=1).astype(int).tolist()
    # 缺快照的日子要丢掉：留着就是一行全 0，首页会把它当成最新一天。
    return pd.DataFrame(rows).loc[present].reset_index(drop=True)


def suspicious_suspended(snaps: dict[date, pd.DataFrame]) -> list[str]:
    out = []
    for d, df in sorted(snaps.items()):
        odd = df[(df["tradestatus"] == 0) & (df["preclose"] > 0) & (df["close"] != df["preclose"])]
        for code in odd["code"].head(5):
            out.append(f"{d} {code} 停牌但 close ≠ preclose")
    return out
