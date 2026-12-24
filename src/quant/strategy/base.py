from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd


class Strategy(ABC):
    # name 已经写进用户的扫描结果、回测目录名和交易日志，不能改；要改显示名就改 label。
    name: str = "base"
    label: str = ""
    param_labels: dict[str, str] = {}

    @abstractmethod
    def generate_positions(self, df: pd.DataFrame) -> pd.Series:
        """返回与 df.index 对齐的 0/1 序列；T 日的值只能用 T 日及以前的数据算。"""
