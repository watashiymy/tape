"""在面板上按了“停止”：今天不盯了，面板也不再自动启动它。只管当天，第二天自己失效。"""
from __future__ import annotations

import contextlib
import json
from datetime import date, datetime
from pathlib import Path

from quant.watch import STATE_DIR
from quant.watch import state as day_state

FILE = "hold.json"


def path(root: Path) -> Path:
    return root / STATE_DIR / FILE


def on(root: Path, day: date) -> bool:
    try:
        doc = json.loads(path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get("day") == day.isoformat()


def put(root: Path, now: datetime) -> None:
    day_state.write_json(path(root), {"day": now.date().isoformat(),
                                      "at": now.isoformat(timespec="seconds")})


def lift(root: Path) -> None:
    with contextlib.suppress(OSError):
        path(root).unlink()
