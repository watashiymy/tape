from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

SCAN_DIR = Path("output") / "scan"
META_SUFFIX = ".meta.json"
_LIMIT_TAG = "_limit"

# 没有 is_full：文件里那个值只给人看，读回来时重新算。
_REQUIRED_KEYS = ("date", "scanned", "pool_total", "limit", "signals", "skipped",
                  "failed", "elapsed_s", "started_at")


def scan_csv_path(day: date, limit: int | None = None,
                  scan_dir: str | Path = SCAN_DIR) -> Path:
    """试跑要单独一个文件名，否则会盖掉同一天的全量结果。"""
    tag = f"{_LIMIT_TAG}{limit}" if limit else ""
    return Path(scan_dir) / f"{day}{tag}.csv"


def meta_path(csv_path: str | Path) -> Path:
    csv_path = Path(csv_path)
    return csv_path.with_name(csv_path.stem + META_SUFFIX)


@dataclass(frozen=True)
class ScanMeta:
    date: date
    scanned: int  # 尝试过的只数，含取数失败的
    pool_total: int
    limit: int | None
    signals: int
    skipped: dict[str, int]
    failed: int
    elapsed_s: float
    started_at: datetime

    @property
    def is_full(self) -> bool:
        """只看这一趟的目标是不是整个池子，有票取数失败也算全量；走完判定的只数看 judged。"""
        return self.scanned == self.pool_total

    @property
    def judged(self) -> int:
        return self.scanned - self.failed

    def to_json(self) -> dict:
        return {"date": self.date.isoformat(), "scanned": self.scanned,
                "pool_total": self.pool_total, "limit": self.limit,
                "is_full": self.is_full, "signals": self.signals,
                "skipped": dict(self.skipped), "failed": self.failed,
                "elapsed_s": round(float(self.elapsed_s), 1),
                "started_at": self.started_at.isoformat(timespec="seconds")}

    @classmethod
    def from_json(cls, data: dict) -> ScanMeta:
        missing = [k for k in _REQUIRED_KEYS if k not in data]
        if missing:
            raise ValueError(f"缺字段 {missing}")
        if not isinstance(data["skipped"], dict):
            raise ValueError(f"skipped 不是对象: {data['skipped']!r}")
        return cls(date=date.fromisoformat(data["date"]), scanned=int(data["scanned"]),
                   pool_total=int(data["pool_total"]),
                   limit=None if data["limit"] is None else int(data["limit"]),
                   signals=int(data["signals"]),
                   skipped={str(k): int(v) for k, v in data["skipped"].items()},
                   failed=int(data["failed"]), elapsed_s=float(data["elapsed_s"]),
                   started_at=datetime.fromisoformat(data["started_at"]))


def save_meta(meta: ScanMeta, csv_path: str | Path) -> Path:
    path = meta_path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(meta.to_json(), f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return path


def load_meta(csv_path: str | Path) -> ScanMeta | None:
    path = meta_path(csv_path)
    if not path.exists():
        return None
    try:
        return ScanMeta.from_json(json.loads(path.read_text(encoding="utf-8")))
    except Exception as e:
        raise RuntimeError(
            f"扫描范围文件损坏: {path}（{type(e).__name__}: {e}），"
            f"删除该文件后该次扫描会退回显示「范围未知」；重跑扫描可重新生成") from e


def is_day(csv_path: str | Path) -> bool:
    """目录里可能有使用者自己放的文件：不先筛掉，按名字排序时 zzz.csv 会排到真正的日期前面。"""
    try:
        date.fromisoformat(Path(csv_path).stem)
    except ValueError:
        return False
    return True


def _sort_key(csv_path: Path) -> tuple[str, bool, str]:
    """同一天里全量优先。不能直接按文件名取最大：2026-08-27_limit3 比 2026-08-27 大，会一直显示试跑。"""
    stem = csv_path.stem
    day = stem[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        return (stem, False, stem)
    return (day, stem == day, stem)


def latest_scan(scan_dir: str | Path = SCAN_DIR) -> Path | None:
    scan_dir = Path(scan_dir)
    files = list(scan_dir.glob("*.csv")) if scan_dir.is_dir() else []
    return max(files, key=_sort_key) if files else None


def scan_day(csv_path: str | Path) -> str:
    return Path(csv_path).stem.split(_LIMIT_TAG)[0]


UNKNOWN_SCOPE = "范围未知"
UNKNOWN_TIP = ("这份结果产生于记录扫描范围之前，无法判断是全量还是试跑；"
               "重跑一次扫描即可得到确切范围")


def scope_badge(meta: ScanMeta | None) -> tuple[str, str]:
    if meta is None:
        return UNKNOWN_SCOPE, UNKNOWN_TIP
    if meta.is_full:
        text = f"全量 {meta.scanned} 只"
        tip = f"这一趟扫完了全部 {meta.pool_total} 只标的"
    else:
        text = f"试跑 {meta.scanned} 只"
        tip = (f"这是一次只扫前 {meta.scanned} 只的试跑（全部共 {meta.pool_total} 只）；"
               f"结论不代表全市场。全量结果另存一份，不会被它覆盖")
    if meta.failed:
        text += f"（{meta.failed} 只未取到数据）"
        tip += (f"；其中 {meta.failed} 只没取到数据，没有走到判定。"
                f"走完判定的是 {meta.judged} 只（含因流动性、ST、历史不足被筛掉的）"
                f"——没取到数据不等于没信号，重跑一次可以补上，而且不会覆盖"
                f"比它更完整的那份结果")
    return text, tip
