from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pandas as pd


class BarCache:
    def __init__(self, cache_dir: str | Path):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, symbol: str) -> Path:
        return self.cache_dir / f"{symbol}.parquet"

    def _meta_path(self, symbol: str) -> Path:
        return self.cache_dir / f"{symbol}.meta.json"

    def stamp(self, symbol: str) -> tuple[int, ...]:
        """给缓存当键：这只票的本地行情一变，它就变。"""
        # 两个文件都要看：save() 之后才 save_meta()，只看行情文件的话，夹在中间算出的旧结果会一直留着。
        paths = (self._path(symbol), self._meta_path(symbol))
        return tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in paths)

    def load_meta(self, symbol: str) -> dict:
        p = self._meta_path(symbol)
        if not p.exists():
            return {}
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            raise RuntimeError(f"{symbol} 缓存文件损坏: {p}，删除该文件后重跑即可自动重拉") from e

    def save_meta(self, symbol: str, meta: dict) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.cache_dir, prefix=f"{symbol}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(meta))
        os.replace(tmp, self._meta_path(symbol))

    def load(self, symbol: str) -> pd.DataFrame | None:
        p = self._path(symbol)
        if not p.exists():
            return None
        try:
            return pd.read_parquet(p)
        except Exception as e:
            raise RuntimeError(f"{symbol} 缓存文件损坏: {p}，删除该文件后重跑即可自动重拉") from e

    def save(self, symbol: str, df: pd.DataFrame) -> None:
        # 临时文件名不能固定：回测和面板会同时写这个目录。
        fd, tmp = tempfile.mkstemp(dir=self.cache_dir, prefix=f"{symbol}.", suffix=".tmp")
        os.close(fd)
        df.to_parquet(tmp)
        os.replace(tmp, self._path(symbol))

    @staticmethod
    def merge(old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
        if old is None or old.empty:
            return new.sort_index()
        if new is None or new.empty:
            # pandas 3 的 concat 会把空表的 dtype 也算进来，拼一张空表会让所有列变成 object。
            return old.sort_index()
        if set(old.columns) != set(new.columns):
            raise ValueError(
                f"缓存列与新数据列不一致，请删除缓存目录或用 refresh=True 重拉；"
                f"缓存独有={set(old.columns) - set(new.columns)}，"
                f"新数据独有={set(new.columns) - set(old.columns)}")
        merged = pd.concat([old, new])
        merged = merged[~merged.index.duplicated(keep="last")]  # 重叠的日期以新数据为准
        return merged.sort_index()
