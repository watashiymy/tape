from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

LOCK_SUFFIX = ".lock"


def lock_path(path: str | Path) -> Path:
    path = Path(path)
    return path.with_name(path.name + LOCK_SUFFIX)


@contextmanager
def locked(path: str | Path) -> Iterator[None]:
    """临界区要从「读」开始：只锁写的那一步，后写的仍会盖掉先写的。"""
    if fcntl is None:  # pragma: no cover
        yield
        return
    # 锁旁边的 .lock 而不是数据文件本身：数据文件每次写盘都被 os.replace 换成新的，锁在旧文件上等于没锁。
    lock = lock_path(path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
