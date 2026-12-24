from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from quant.signal import scan_meta


class Unreadable(Exception):
    pass


@dataclass(frozen=True)
class Signals:
    day: date
    buys: tuple[str, ...]
    sells: tuple[str, ...]


@dataclass(frozen=True)
class Scan:
    day: date
    symbols: tuple[str, ...]
    scope: str


def signal_file(signal_dir: str | Path) -> Path | None:
    signal_dir = Path(signal_dir)
    files = [p for p in signal_dir.glob("*.csv") if scan_meta.is_day(p)] if signal_dir.is_dir() else []
    return max(files, key=lambda p: p.stem) if files else None


def read_signals(path: Path) -> Signals:
    df = _read(path, "symbol", "action")
    action = df["action"].astype(str).str.upper()
    return Signals(date.fromisoformat(path.stem), _symbols(df[action == "BUY"]),
                   _symbols(df[action == "SELL"]))


def read_scan(path: Path) -> Scan:
    try:
        scope, _ = scan_meta.scope_badge(scan_meta.load_meta(path))
    except RuntimeError:
        scope = scan_meta.UNKNOWN_SCOPE
    return Scan(date.fromisoformat(scan_meta.scan_day(path)), _symbols(_read(path, "symbol")), scope)


def _read(path: Path, *needed: str) -> pd.DataFrame:
    try:
        df = pd.read_csv(path, dtype={"symbol": str})
    except (ValueError, OSError) as e:
        raise Unreadable(path.name) from e
    if not set(needed) <= set(df.columns):
        raise Unreadable(path.name)
    return df


def _symbols(df: pd.DataFrame) -> tuple[str, ...]:
    # 同一只会被几个策略同时报出来，按只数算只算一次。
    return tuple(dict.fromkeys(df["symbol"].dropna()))
