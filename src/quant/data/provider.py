from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date

import pandas as pd


class DataProvider(ABC):
    """日线 DataFrame：索引是 DatetimeIndex，列为 open/high/low/close/volume/amount（不复权）、
    adj_factor（后复权因子）、trade_status（1 正常 / 0 停牌）、is_st（0/1）。
    """

    @abstractmethod
    def get_daily_bars(self, symbol: str, start: date, end: date) -> pd.DataFrame: ...

    @abstractmethod
    def get_index_daily(self, index_code: str, start: date, end: date) -> pd.DataFrame: ...

    @abstractmethod
    def get_trade_calendar(self, start: date, end: date) -> list[date]: ...

    @abstractmethod
    def get_all_symbols(self, as_of: date) -> pd.DataFrame:
        """as_of 必须是交易日；返回 symbol（6 位字符串）与 name 两列。"""
        ...
