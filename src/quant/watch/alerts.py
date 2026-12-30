"""提醒中心：同一件事一天只记一次，刷屏的那几类有上限，每一条都记进当天的提醒日志。"""
from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

from quant.watch import ALERTS_DIR
from quant.watch.state import DayState

OPEN, TOUCH, LOST, BACK, TAIL, CLOSE = "open", "touch", "lost", "back", "tail", "close"
LABELS = {OPEN: "开盘前", TOUCH: "触及止损", LOST: "盯盘中断", BACK: "盯盘恢复",
          TAIL: "尾盘预判", CLOSE: "收盘确认"}
# 网络时好时坏的日子，中断和恢复会一对一对地来。
LIMITS = {LOST: 5, BACK: 5}
OVER_LIMIT = "今天已经断了 {n} 次，之后的中断和恢复不再一条条记，收盘确认里报总数。"


@dataclass(frozen=True)
class Alert:
    kind: str
    text: str
    key: str = ""  # 同一天里 key 相同的只记一次；空的不去重


@dataclass(frozen=True)
class Entry:
    at: time
    label: str
    text: str


def log_path(root: Path, day: date) -> Path:
    return root / ALERTS_DIR / f"{day.isoformat()}.log"


def line(alert: Alert, at: datetime) -> str:
    return f"{at:%H:%M:%S} {LABELS[alert.kind]} {' '.join(alert.text.split())}"


def read(root: Path, day: date) -> list[Entry]:
    try:
        text = log_path(root, day).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    entries = []
    # 最后一行还没有换行，是盯盘程序正写到一半：先不算，下次再读就全了。
    for row in text.split("\n")[:-1]:
        parts = row.split(" ", 2)
        try:
            entries.append(Entry(time.fromisoformat(parts[0]), parts[1], parts[2]))
        except (IndexError, ValueError):
            continue
    return entries


class Center:
    def __init__(self, root: Path, state: DayState,
                 echo: Callable[[str], None] | None = None) -> None:
        self._root, self._state, self._echo = root, state, echo

    def send(self, alerts: Sequence[Alert], at: datetime) -> list[Alert]:
        """返回真正记下来的那几条。调用方接着要把 state 存盘，不然重启后会再记一遍。"""
        kept: list[Alert] = []
        state = self._state
        for alert in alerts:
            if alert.key and alert.key in state.sent:
                continue
            seen = state.counts.get(alert.kind, 0)
            state.counts[alert.kind] = seen + 1
            limit = LIMITS.get(alert.kind)
            if limit is not None and seen >= limit:
                if alert.kind == LOST and seen == limit:
                    kept.append(Alert(LOST, OVER_LIMIT.format(n=limit)))
                continue
            if alert.key:
                state.sent.append(alert.key)
            kept.append(alert)
        if kept:
            rows = [line(alert, at) for alert in kept]
            target = log_path(self._root, date.fromisoformat(state.day))
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a", encoding="utf-8") as f:
                f.write("".join(row + "\n" for row in rows))
            if self._echo is not None:
                # 日志已经写下了，窗口里打不出来不算出错：抛出去的话，这几条下一圈会再记一遍。
                with contextlib.suppress(OSError, ValueError):
                    for row in rows:
                        self._echo(row)
        return kept
