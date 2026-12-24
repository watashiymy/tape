from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from quant.data.cache import BarCache
from quant.data.pipeline import prepare_bars
from quant.data.provider import DataProvider

OVERLAP_DAYS = 5  # 增量取数时多拉几天，把盘中运行留下的未收盘 K 线覆盖掉


class DataService:
    def __init__(self, provider: DataProvider, cache: BarCache):
        self.provider = provider
        self.cache = cache

    def get_bars(self, symbol: str, start: date, end: date | None = None,
                 refresh: bool = False) -> tuple[pd.DataFrame, list[str]]:
        end = end or date.today()
        cached = None if refresh else self.cache.load(symbol)
        covered_raw = None if refresh else self.cache.load_meta(symbol).get("covered_start")
        covered_start = date.fromisoformat(covered_raw) if covered_raw else None
        if cached is None or cached.empty:
            fetch_start = start
        elif covered_start is None or covered_start > start:
            # 用「请求过的起始日」判断，不用缓存里第一根 K 线的日期：起始日是节假日时后者永远更晚，每次都会全量重拉。
            fetch_start = start
        else:
            fetch_start = max(start, cached.index.max().date() - timedelta(days=OVERLAP_DAYS))
        if fetch_start <= end:
            new = self.provider.get_daily_bars(symbol, fetch_start, end)
            merged = self.cache.merge(cached, new)
            if merged.empty:
                # 先检查再落盘：refresh 时数据源返回空表，先存就会毁掉磁盘上的好数据。
                raise ValueError(f"{symbol}: 无可用数据（{start}~{end}）")
            self.cache.save(symbol, merged)
            self.cache.save_meta(symbol, {"covered_start":
                                          min(fetch_start, covered_start or fetch_start).isoformat()})
        else:
            merged = cached
        if merged is None or merged.empty:
            raise ValueError(f"{symbol}: 无可用数据（{start}~{end}）")
        df, warns = prepare_bars(merged)
        in_range = (df.index.date >= start) & (df.index.date <= end)
        return df[in_range], warns
