from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

JUMP_THRESHOLD = 0.11  # 主板涨跌停 ±10%，单日超过 11% 又不是除权日，多半是数据有误


@dataclass(frozen=True)
class LastClose:
    price: float = float("nan")
    day: date | None = None  # price 是哪个交易日的收盘价
    updated: date | None = None  # 行情更新到哪天。停牌期间它照常往后走，day 停在停牌前


def traded(df: pd.DataFrame) -> pd.DataFrame:
    # 停牌的日子也有一行，收盘价沿用停牌前的。
    return df[(df["trade_status"] == 1) & (df["volume"] > 0)]


def last_close(raw: pd.DataFrame | None) -> LastClose:
    if raw is None or raw.empty or not {"close", "trade_status", "volume"} <= set(raw.columns):
        return LastClose()
    df = raw.sort_index()
    closes = traded(df)["close"].dropna()
    updated = df.index[-1].date()
    if closes.empty:
        return LastClose(updated=updated)
    return LastClose(float(closes.iloc[-1]), closes.index[-1].date(), updated)


def prepare_bars(raw: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    warns: list[str] = []
    df = raw.sort_index().copy()

    dup = df.index.duplicated(keep="last")
    if dup.any():
        warns.append(f"重复日期 {int(dup.sum())} 行，保留最后一行")
        df = df[~df.index.duplicated(keep="last")]

    df = traded(df).copy()

    # NaN 和任何数比较都是 False，躲得过下面的 OHLC 检查，要先单独剔除。
    na_price = df[["open", "high", "low", "close", "amount", "adj_factor"]].isna().any(axis=1)
    if na_price.any():
        warns.append(f"价格/成交额缺失 {int(na_price.sum())} 行，已剔除: "
                     f"{[d.strftime('%Y-%m-%d') for d in df.index[na_price]]}")
        df = df[~na_price].copy()

    bad_ohlc = (df["high"] < df["low"]) | (df["high"] < df[["open", "close"]].max(axis=1)) \
        | (df["low"] > df[["open", "close"]].min(axis=1))
    if bad_ohlc.any():
        warns.append(f"OHLC 逻辑异常 {int(bad_ohlc.sum())} 行，已剔除: "
                     f"{[d.strftime('%Y-%m-%d') for d in df.index[bad_ohlc]]}")
        df = df[~bad_ohlc].copy()

    for c in ("open", "high", "low", "close"):
        df["adj_" + c] = df[c] * df["adj_factor"]

    pct = df["close"].pct_change().abs()
    factor_changed = df["adj_factor"].diff().fillna(0.0) != 0.0
    jump = (pct > JUMP_THRESHOLD) & (~factor_changed)
    if jump.any():
        warns.append(f"异常跳变（|涨跌|>{JUMP_THRESHOLD:.0%} 且非除权日）: "
                     f"{[d.strftime('%Y-%m-%d') for d in df.index[jump]]}")

    st_rows = df["is_st"] == 1
    if st_rows.any():
        warns.append(f"该标的在 {df.index[st_rows].min():%Y-%m-%d} ~ "
                     f"{df.index[st_rows].max():%Y-%m-%d} 期间为 ST（共 {int(st_rows.sum())} 天），"
                     f"涨跌停建模与实际不符，建议从股票池剔除")
    return df, warns
