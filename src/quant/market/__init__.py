from __future__ import annotations

from datetime import datetime, time

# baostock 全市场快照的发布时刻，按官方文档取 17:30（实测 15:44 还是空的，19:16 已有）。
BREADTH_READY = time(17, 30)

INDEXES: tuple[tuple[str, str], ...] = (
    ("sh000001", "上证指数"), ("sz399001", "深证成指"), ("sz399006", "创业板指"),
    ("sh000688", "科创50"), ("sh000300", "沪深300"), ("sh000852", "中证1000"),
)

WINDOW_TRADING_DAYS = 310  # 52 周新高新低要回看 250 天，再加图表默认的 60 天


def now() -> datetime:
    """取当前时刻的唯一入口，测试靠替换它冻结时钟。全项目假定本机时钟就是北京时间。"""
    return datetime.now()


def breadth_ready(now: datetime) -> bool:
    return now.time() >= BREADTH_READY
