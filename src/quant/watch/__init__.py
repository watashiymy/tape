from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

BEIJING = timezone(timedelta(hours=8))
STATE_DIR = Path("output") / "watch"
ALERTS_DIR = Path("output") / "alerts"


def now() -> datetime:
    """盯盘程序取当前时刻的唯一入口，一律是北京时间，不看机器的时区。测试靠替换它冻结时钟。"""
    return datetime.now(BEIJING).replace(tzinfo=None)
