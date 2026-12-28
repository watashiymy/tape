from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from quant.runner import autorun
from quant.signal import latest, scan_meta

# 收盘数据每个交易日实测 17–37 秒；全市场扫描在行情已在本地时 18 分钟，第一次 0.5–2 小时。
CLOSE_DAY_S, SCAN_S, SIGNAL_S = 22, 18 * 60, 15
FIRST_SCAN_S = (30 * 60, 120 * 60)


@dataclass(frozen=True)
class StepStatus:
    text: str
    ready: bool
    day: date | None = None  # 结果是哪个交易日的


UNKNOWN = "还没有结果"


def scan_status(scan_dir: Path | str) -> StepStatus:
    path = scan_meta.latest_scan(Path(scan_dir))
    if path is None:
        return StepStatus(f"{UNKNOWN}——信号池之外的机会要扫完一次才看得到", ready=False)
    day = scan_meta.scan_day(path)
    meta = scan_meta.load_meta(path)
    scope, _ = scan_meta.scope_badge(meta)
    found = "" if meta is None else f"，报出 {meta.signals:,} 条信号"
    return StepStatus(f"最近一次 {day}，{scope}{found}", ready=True, day=date.fromisoformat(day))


def pool_status(symbols: tuple[str, ...] | None) -> StepStatus:
    if symbols is None:
        return StepStatus("读不到信号池配置——去「信号池」页看具体原因", ready=False)
    if not symbols:
        return StepStatus("信号池是空的——没有任何标的会被跟踪", ready=False)
    return StepStatus(f"正在跟踪 {len(symbols)} 只", ready=True)


def signal_status(signal_dir: Path | str) -> StepStatus:
    path = latest.signal_file(signal_dir)
    if path is None:
        return StepStatus(f"{UNKNOWN}——信号池里的买卖信号要跑完一次才有", ready=False)
    return StepStatus(f"最新一份是 {path.stem}", ready=True, day=date.fromisoformat(path.stem))


def closes_status(found: autorun.Closes) -> StepStatus:
    left = rough_time(found.missing * CLOSE_DAY_S)
    if found.last is None:
        return StepStatus(f"还没有数据，第一次要补一年多的，{left}", ready=False)
    text = f"截至 {found.last}"
    if found.missing:
        text += f"，还差 {found.missing} 个交易日，{left}"
    return StepStatus(text, ready=True)


def backtest_status(runs: Sequence[str]) -> StepStatus:
    """runs 要从新到旧排好。"""
    if not runs:
        return StepStatus(f"{UNKNOWN}——历史检验的结论要跑完一次才有", ready=False)
    return StepStatus(f"最近一次：{runs[0]}，共 {len(runs):,} 次", ready=True)


def rough_time(seconds: float) -> str:
    minutes = seconds / 60
    if minutes < 1:
        return "不到 1 分钟"
    step = 1 if minutes < 10 else 5 if minutes < 60 else 10
    return f"约 {step * max(1, round(minutes / step))} 分钟"


def update_time(at: autorun.Standing) -> str:
    """把没到的都补齐大约要多久。"""
    known = {"daily_signal": SIGNAL_S, "market_scan": SCAN_S, "market_breadth": at.missing * CLOSE_DAY_S}
    if "market_scan" in at.todo and at.days["market_scan"] is None:
        rest = sum(known[name] for name in at.todo if name != "market_scan")
        # 第一次扫描快慢差得远，只能给个范围，按半小时取整。
        low, high = (round((s + rest) / 1800) / 2 for s in FIRST_SCAN_S)
        return f"约 {low:g}–{high:g} 小时"
    return rough_time(sum(known[name] for name in at.todo))
