"""「知道了」：哪些跌破提醒已经看过。存的是 stops.situation，每只票只留最近一次。"""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from quant import filelock

SEEN_PATH = Path("journal") / "stop_seen.json"


def load(path: str | Path = SEEN_PATH) -> dict[str, dict]:
    """读不出来就当都没看过：多提醒一次，好过漏掉一次。"""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def remember(symbol: str, situation: Mapping, path: str | Path = SEEN_PATH) -> None:
    path = Path(path)
    with filelock.locked(path):
        doc = load(path) | {symbol: situation}
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
