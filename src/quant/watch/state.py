"""盯盘程序当天记到哪了。重启后靠它不重复提醒，面板也从这里看程序还在不在走。"""
from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from quant.watch import STATE_DIR

FILE = "today.json"
LOCK = "watch.lock"


@dataclass
class DayState:
    day: str
    sent: list[str] = field(default_factory=list)  # 今天已经记过的提醒，同一件事不记第二次
    counts: dict[str, int] = field(default_factory=dict)
    done: list[str] = field(default_factory=list)  # 定时的三条里已经做过的
    calls: list[dict] = field(default_factory=list)  # 14:45 的预判，15:05 拿来对照
    predicted: bool = False  # 14:45 的预判做成了没有；没做成的日子，15:05 不能说“和预判一样”
    lost_since: str = ""  # 正在中断的话，从哪一刻起
    lost_seconds: float = 0.0
    rounds: int = 0
    misses: dict[str, int] = field(default_factory=dict)  # 各来源没取到的轮数
    started: str = ""
    alive: str = ""  # 程序最后一次转到这里的时刻
    beat: str = ""  # 最后一次取到行情的时刻
    phase: str = ""
    watching: dict[str, int] = field(default_factory=dict)
    pid: int = 0


def path(root: Path) -> Path:
    return root / STATE_DIR / FILE


def lock_path(root: Path) -> Path:
    return root / STATE_DIR / LOCK


def _sound(state: DayState) -> bool:
    """文件里的东西是不是这个程序写的样子。样子不对的拿来用，每一圈都会出错。"""
    texts = (state.day, state.lost_since, state.started, state.alive, state.beat, state.phase)
    tallies = (state.counts, state.misses, state.watching)
    return (all(isinstance(text, str) for text in texts)
            and all(isinstance(keys, list) and all(isinstance(key, str) for key in keys)
                    for keys in (state.sent, state.done))
            and isinstance(state.calls, list) and all(isinstance(call, dict) for call in state.calls)
            and all(isinstance(tally, dict) and all(isinstance(n, int) for n in tally.values())
                    for tally in tallies)
            and isinstance(state.lost_seconds, (int, float)) and math.isfinite(state.lost_seconds)
            and isinstance(state.predicted, bool)
            and isinstance(state.rounds, int) and isinstance(state.pid, int))


def peek(root: Path) -> DayState | None:
    try:
        state = DayState(**json.loads(path(root).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None
    return state if _sound(state) else None


def load(root: Path, day: date) -> DayState:
    """别的日子留下的、读不出来的，都当今天还没开始。"""
    state = peek(root)
    return state if state is not None and state.day == day.isoformat() else DayState(day=day.isoformat())


def write_json(target: Path, doc: dict) -> None:
    """先写到旁边再换过去：面板随时在读，不能让它读到写了一半的。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def save(root: Path, state: DayState) -> None:
    write_json(path(root), asdict(state))


def moment(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None
