from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from quant.signal import scan_meta


@dataclass(frozen=True)
class StepStatus:
    text: str
    ready: bool


UNKNOWN = "还没有结果"


def scan_status(scan_dir: Path | str, today: date | None = None) -> StepStatus:
    latest = scan_meta.latest_scan(Path(scan_dir))
    if latest is None:
        return StepStatus(f"{UNKNOWN}——信号池之外的机会要扫完一次才看得到", ready=False)
    day = scan_meta.scan_day(latest)
    meta = scan_meta.load_meta(latest)
    scope, _ = scan_meta.scope_badge(meta)
    if meta is None:
        return StepStatus(f"最近一次 {day}，{scope}", ready=True)
    fresh = today is not None and day == today.isoformat()
    tail = "" if fresh else "——不是今天的"
    return StepStatus(f"最近一次 {day}，{scope}，报出 {meta.signals} 条信号{tail}", ready=True)


def pool_status(symbols: tuple[str, ...] | None) -> StepStatus:
    if symbols is None:
        return StepStatus("读不到信号池配置——去「信号池」页看具体原因", ready=False)
    if not symbols:
        return StepStatus("信号池是空的——没有任何标的会被跟踪", ready=False)
    return StepStatus(f"正在跟踪 {len(symbols)} 只", ready=True)


def signal_status(signal_dir: Path | str, today: date | None = None) -> StepStatus:
    d = Path(signal_dir)
    files = sorted((p for p in d.glob("*.csv") if scan_meta.is_day(p)),
                   key=lambda p: p.stem, reverse=True) if d.is_dir() else []
    if not files:
        return StepStatus(f"{UNKNOWN}——信号池里的买卖信号要跑完一次才有", ready=False)
    day = files[0].stem
    fresh = today is not None and day == today.isoformat()
    return StepStatus(f"最新一份是 {day}" + ("" if fresh else "——不是今天的"), ready=True)


def backtest_status(runs: Sequence[str]) -> StepStatus:
    """runs 要从新到旧排好。"""
    if not runs:
        return StepStatus(f"{UNKNOWN}——历史检验的结论要跑完一次才有", ready=False)
    return StepStatus(f"最近一次：{runs[0]}，共 {len(runs)} 次", ready=True)
