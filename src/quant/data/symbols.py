from __future__ import annotations

import os
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

SYMBOLS_PATH = Path("data") / "symbols.parquet"

COLUMNS = ("symbol", "name")
_AS_OF_KEY = b"as_of"
MAX_AGE_DAYS = 7


def save_symbols(df: pd.DataFrame, as_of: date, path: str | Path = SYMBOLS_PATH) -> None:
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"清单缺列 {missing}（需要 {list(COLUMNS)}），拒绝落盘")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pandas(df.loc[:, list(COLUMNS)], preserve_index=False)
    table = table.replace_schema_metadata({**(table.schema.metadata or {}),
                                           _AS_OF_KEY: as_of.isoformat().encode()})
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    os.close(fd)
    try:
        pq.write_table(table, tmp)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def load_symbols(path: str | Path = SYMBOLS_PATH) -> tuple[pd.DataFrame, date] | None:
    path = Path(path)
    if not path.exists():
        return None
    try:
        table = pq.read_table(path)
        raw = (table.schema.metadata or {}).get(_AS_OF_KEY)
        if raw is None:
            raise ValueError(f"缺少 {_AS_OF_KEY.decode()} 元信息")
        as_of = date.fromisoformat(raw.decode())
        df = table.to_pandas()
        missing = [c for c in COLUMNS if c not in df.columns]
        if missing:
            raise ValueError(f"缺列 {missing}")
    except Exception as e:
        raise RuntimeError(
            f"全市场清单文件损坏: {path}（{type(e).__name__}: {e}），"
            f"删除该文件后重跑即可自动重拉") from e
    return df, as_of


def is_fresh(as_of: date, today: date, max_age_days: int = MAX_AGE_DAYS) -> bool:
    age = (today - as_of).days
    # 下界不能省：as_of 在未来时（时钟改过、文件是拷来的）差值为负，会被一直当成新鲜的。
    return 0 <= age <= max_age_days
