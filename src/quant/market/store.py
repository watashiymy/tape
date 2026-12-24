from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterable
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from quant.market.breadth import COLUMNS as BREADTH_COLUMNS
from quant.market.session import Calendar

_DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})\.parquet$")
SNAPSHOT_COLUMNS = ["code", "close", "preclose", "tradestatus", "isST"]
CALENDAR_BACK_DAYS, CALENDAR_AHEAD_DAYS = 500, 60


def _is_gaps_shape(doc: object) -> bool:
    if not isinstance(doc, dict):
        return False
    return all(isinstance(v, dict) and isinstance(v.get("failed_on"), list) for v in doc.values())


def _atomic_write(path: Path, write) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    os.close(fd)
    try:
        write(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class MarketStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.daily_dir = self.root / "daily"
        self.breadth_path = self.root / "breadth.parquet"
        self.calendar_path = self.root / "calendar.parquet"
        self.gaps_path = self.root / "gaps.json"

    def snapshot_path(self, day: date) -> Path:
        return self.daily_dir / f"{day.isoformat()}.parquet"

    def snapshot_dates(self) -> list[date]:
        if not self.daily_dir.is_dir():
            return []
        out = []
        for p in self.daily_dir.iterdir():
            m = _DATED.match(p.name)
            if m:
                try:
                    out.append(date.fromisoformat(m.group(1)))
                except ValueError:
                    continue
        return sorted(out)

    def save_snapshot(self, day: date, df: pd.DataFrame) -> None:
        _atomic_write(self.snapshot_path(day), lambda tmp: df[SNAPSHOT_COLUMNS].to_parquet(tmp, index=False))

    def load_snapshot(self, day: date) -> pd.DataFrame:
        return pd.read_parquet(self.snapshot_path(day))

    def snapshot_rows(self, day: date) -> int:
        import pyarrow.parquet as pq
        return pq.ParquetFile(self.snapshot_path(day)).metadata.num_rows

    def neighbour_rows(self, day: date) -> int | None:
        dates = self.snapshot_dates()
        before = [d for d in dates if d < day]
        after = [d for d in dates if d > day]
        rows = [self.snapshot_rows(d) for d in ([before[-1]] if before else []) + ([after[0]] if after else [])]
        return min(rows) if rows else None

    def clean_tmp(self) -> int:
        n = 0
        for d in (self.root, self.daily_dir):
            if d.is_dir():
                for p in d.glob("*.tmp"):
                    p.unlink()
                    n += 1
        return n

    def save_calendar(self, days: Iterable[date], trading: Iterable[date]) -> None:
        trading = set(trading)
        df = pd.DataFrame({"date": list(days)})
        df["is_trading"] = df["date"].isin(trading)
        _atomic_write(self.calendar_path, lambda tmp: df.to_parquet(tmp, index=False))

    def load_calendar(self) -> Calendar | None:
        if not self.calendar_path.is_file():
            return None
        try:
            df = pd.read_parquet(self.calendar_path)
        except (OSError, ValueError):
            return None
        if df.empty:
            return None
        days = [pd.Timestamp(d).date() for d in df["date"]]
        trading = frozenset(d for d, t in zip(days, df["is_trading"]) if bool(t))
        if not trading:
            return None
        # 不能取文件里的最后一天：数据源年底才公布下一年的日历，没公布的日子在文件里也写着非交易日，
        # 当成已知的话，一月会天天显示休市，「更新收盘数据」的按钮也不出现。
        return Calendar(first=min(days), last=max(trading), trading=trading)

    def _gaps(self) -> dict:
        if not self.gaps_path.is_file():
            return {}
        # 读不出来或形状不对都不能当成空的：那会抹掉已经登记的永久缺口，任务又去重抓注定失败的日子。
        try:
            doc = json.loads(self.gaps_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise RuntimeError(f"{self.gaps_path} 读不出来（{type(e).__name__}: {e}）；"
                               f"如果确实已经损坏，删掉它再跑一次会重新登记") from e
        if not _is_gaps_shape(doc):
            raise RuntimeError(f"{self.gaps_path} 不是预期的缺口登记格式（日期 -> failed_on 列表）")
        return doc

    def record_failure(self, day: date, failed_on: date) -> None:
        doc = self._gaps()
        entry = doc.setdefault(day.isoformat(), {"failed_on": [], "permanent": False})
        if failed_on.isoformat() not in entry["failed_on"]:
            entry["failed_on"].append(failed_on.isoformat())
        entry["permanent"] = len(entry["failed_on"]) >= 2
        _atomic_write(self.gaps_path, lambda tmp: Path(tmp).write_text(
            json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8"))

    def permanent_gaps(self) -> set[date]:
        """给页面显示用，登记文件损坏时当作没有缺口；写入那边（record_failure）不能这样兜底。"""
        try:
            doc = self._gaps()
        except RuntimeError:
            return set()
        return {date.fromisoformat(k) for k, v in doc.items() if v.get("permanent")}

    def save_breadth(self, df: pd.DataFrame) -> None:
        _atomic_write(self.breadth_path, lambda tmp: df.to_parquet(tmp, index=False))

    def load_breadth(self) -> pd.DataFrame | None:
        if not self.breadth_path.is_file():
            return None
        try:
            df = pd.read_parquet(self.breadth_path)
        except (OSError, ValueError):
            return None
        if not set(BREADTH_COLUMNS) <= set(df.columns):
            return None
        return df

    def apply_retention(self, window_first: date) -> list[date]:
        removed = []
        for day in self.snapshot_dates():
            if day < window_first:
                self.snapshot_path(day).unlink()
                removed.append(day)
        return removed


def fetch_calendar(provider, today: date) -> tuple[list[date], frozenset[date]]:
    start = today - timedelta(days=CALENDAR_BACK_DAYS)
    end = today + timedelta(days=CALENDAR_AHEAD_DAYS)
    trading = frozenset(provider.get_trade_calendar(start, end))
    return [start + timedelta(days=i) for i in range((end - start).days + 1)], trading


def calendar_complete(days: list[date], trading: frozenset[date], today: date,
                      last_done: date, need: int) -> str | None:
    """完整返回 None，否则返回原因。"""
    if not days:
        return "日历为空"
    days = sorted(days)
    for a, b in zip(days, days[1:]):
        if (b - a).days != 1:
            return f"日历缺日：{a} 与 {b} 之间"
    if days[-1] < today:
        return f"日历末日 {days[-1]} 早于今天 {today}"
    n = sum(1 for d in trading if days[0] <= d <= last_done)
    if n < need:
        return f"截至 {last_done} 只有 {n} 个交易日，不足 {need}"
    return None
