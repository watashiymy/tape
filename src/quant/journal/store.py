from __future__ import annotations

import itertools
import os
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from quant import filelock
from quant.journal import schema

# 不可再生的用户数据。不放 data/：那里都是能重拉的缓存，可以随手清掉。
TRADES_PATH = Path("journal") / "trades.csv"

BACKUP_SUFFIX = ".bak"

LOCK_SUFFIX = filelock.LOCK_SUFFIX

# 要带 BOM：没有的话 Excel 按 GBK 解，中文全是乱码。读的时候有没有 BOM 都行。
ENCODING = "utf-8-sig"

# 附在异常上，页面接在「…未被修改。」后面显示给使用者（journal_ui.spent_note）。
PREVIOUS_VERSION_SPENT = "不过留着的那份上一版已经被换成了和现在的记录一样的内容，点「恢复上一版」换不回更早的记录了。"


def backup_path(path: str | Path = TRADES_PATH) -> Path:
    path = Path(path)
    return path.with_name(path.name + BACKUP_SUFFIX)


def empty_trades() -> pd.DataFrame:
    # 必须过一遍 _coerce：列是 object 的空表拼进来，会把整列变成 object，后面的算术照样不报错。
    return _coerce(pd.DataFrame({c: pd.Series([], dtype="object") for c in schema.COLUMNS}))


def load_trades(path: str | Path = TRADES_PATH) -> pd.DataFrame:
    path = Path(path)
    if not path.exists():
        return empty_trades()
    try:
        raw = pd.read_csv(
            path,
            dtype={c: str for c in schema.STR_COLUMNS},  # 不能省：先读成数字再转回来，代码的前导零就没了
            keep_default_na=False, na_values=[""],  # 备注里写的 NA、nan 是文字，不是缺失
            encoding=ENCODING,
        )
        missing = [c for c in schema.COLUMNS if c not in raw.columns]
        extra = [c for c in raw.columns if c not in schema.COLUMNS]
        if missing or extra:
            # 多出的列也要拒绝：保存是整表重写，放过去等于把用户自己加的那列删掉。
            raise ValueError(f"列不匹配：缺少 {missing}，多出 {extra}")
        return _coerce(raw)
    except Exception as e:
        raise RuntimeError(
            f"交易日志文件损坏: {path}（{type(e).__name__}: {e}）。"
            f"这份文件不可再生，**不要删**——上一版在 {backup_path(path)}"
            f"（每次写盘前自动另存的备份），确认里面是你要的内容后改名回来即可；"
            f"也可以用面板导出过的 CSV 放回来（格式与日志完全相同），"
            f"或用文本编辑器按表头（{','.join(schema.COLUMNS)}）修好后重试。"
        ) from e


def lock_path(path: str | Path = TRADES_PATH) -> Path:
    return filelock.lock_path(path)


@contextmanager
def locked(path: str | Path = TRADES_PATH) -> Iterator[None]:
    """调用方要把「读 → 改 → 写」整段包进来。只锁写的话，两边读到同一份旧表，后写的会冲掉先写的，不报错。"""
    with filelock.locked(path):
        yield


def save_trades(df: pd.DataFrame, path: str | Path = TRADES_PATH) -> None:
    """自己不加锁：这把锁不可重入，在这里再加会一直卡住。调用方要先拿着 locked(path)。"""
    missing = [c for c in schema.COLUMNS if c not in df.columns]
    extra = [c for c in df.columns if c not in schema.COLUMNS]
    if missing or extra:
        raise ValueError(f"交易日志列不匹配，拒绝落盘：缺少 {missing}，多出 {extra}")

    out = serialize(df)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    os.close(fd)
    try:
        out.to_csv(tmp, index=False, encoding=ENCODING, lineterminator="\n")
        had_previous = path.exists() and backup_path(path).exists()
        # 必须排在这里：早于写临时文件，没写成时上一版已经被换掉；晚于换正式文件，中途出事时被换掉的那版就没了。
        _backup(path)
        try:
            os.replace(tmp, path)
        except OSError as e:
            if had_previous:
                e.add_note(PREVIOUS_VERSION_SPENT)
            raise
    finally:
        Path(tmp).unlink(missing_ok=True)


def _backup(path: Path) -> None:
    if not path.exists():
        return
    bak = backup_path(path)
    fd, tmp = tempfile.mkstemp(dir=bak.parent, prefix=bak.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(path.read_bytes())
        os.replace(tmp, bak)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def restore_backup(path: str | Path = TRADES_PATH) -> int:
    """是互换，不是单向覆盖：备份会变成刚才那一版，再调一次就换回来。
    除了 RestoreHalfDone，报错时两个文件都还是原样，页面据此说「记录未被修改」。
    """
    path = Path(path)
    bak = backup_path(path)
    with locked(path):
        if not bak.exists():
            raise FileNotFoundError("还没有上一版备份：第一次保存之后才会有。")
        try:
            # 必须先读一遍备份：坏的备份不能换成正式文件。
            restored = load_trades(bak)
        except RuntimeError as e:
            why = e.__cause__ or e
            raise RuntimeError(
                f"上一版备份读不出来：{bak}（{type(why).__name__}: {why}）") from e
        current = path.read_bytes() if path.exists() else None
        tmp_current = tmp_restored = None

        def discard_copies() -> None:
            for tmp in (tmp_restored, tmp_current):
                if tmp is not None:
                    Path(tmp).unlink(missing_ok=True)

        try:
            if current is not None:
                tmp_current = _write_beside(bak, current)
            tmp_restored = _write_beside(path, bak.read_bytes())
        except BaseException:
            discard_copies()
            raise
        try:
            os.replace(tmp_restored, path)
        except OSError:
            # 只接 OSError：别的异常（如 Ctrl-C）说不清换没换成，换成了的话刚才那版只剩 tmp_current，不能删。
            discard_copies()
            raise
        if tmp_current is not None:
            try:
                os.replace(tmp_current, bak)
            except OSError as e:
                try:
                    os.replace(tmp_current, path)
                except OSError:
                    raise RestoreHalfDone(tmp_current, path) from e
                raise
    return len(restored)


class RestoreHalfDone(RuntimeError):
    """kept 是点恢复之前那一版唯一的下落，不能清掉；没换成的原因在 __cause__。"""

    def __init__(self, kept: str | Path, journal: Path):
        self.kept = Path(kept)
        super().__init__(f"只恢复了一半：{journal} 已经换成了上一版，但换之前的那一版没能存成"
                         f"新的上一版——它在 {self.kept} 里，没有删")


def _write_beside(target: Path, content: bytes) -> str:
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return tmp


def append_trade(row: Mapping, path: str | Path = TRADES_PATH, *,
                 now: datetime | None = None) -> str:
    unknown = [k for k in row if k not in schema.COLUMNS]
    if unknown:
        raise ValueError(f"未知字段 {unknown}，可用字段：{list(schema.COLUMNS)}")
    if str(row.get("trade_id") or "").strip():
        raise ValueError("trade_id 由 store 生成，不要自带")

    with locked(path):
        df = load_trades(path)
        trade_id = next_trade_id(df["trade_id"], now or datetime.now())
        record = {c: row.get(c) for c in schema.COLUMNS} | {"trade_id": trade_id}
        merged = pd.concat([df, pd.DataFrame([record])], ignore_index=True)
        save_trades(merged, path)
    return trade_id


def apply_edits(trades: pd.DataFrame, edited: pd.DataFrame, *,
                delete_ids: Iterable[str] = ()) -> pd.DataFrame:
    """行序要原样保留：页面拿合并前后的两张表逐行比较，数出改了几行（journal_ui._changed_rows）。"""
    out = _coerce(trades)
    ids = list(out["trade_id"])

    if not edited.empty:
        unknown_cols = [c for c in edited.columns if c not in schema.COLUMNS]
        if unknown_cols:
            raise ValueError(f"未知字段 {unknown_cols}，可用字段：{list(schema.COLUMNS)}")
        if "trade_id" not in edited.columns:
            raise ValueError("编辑的表必须带 trade_id 列：改动只能按主键定位，不能按行号")

        keys = [str(v or "").strip() for v in edited["trade_id"]]
        if "" in keys:
            raise ValueError("编辑的表里有空 trade_id：定位不到任何一行，拒绝写盘")
        if len(set(keys)) != len(keys):
            raise ValueError(f"编辑的表里 trade_id 重复：{sorted(_dups(keys))}"
                             "——同一笔给了两套值，取哪个都是猜的")
        missing = [k for k in keys if k not in ids]
        if missing:
            raise ValueError(f"日志里没有这些 trade_id：{missing}，拒绝写盘"
                             "（凭空多出一笔交易，以后没人能判断真假）")

        position = {tid: i for i, tid in enumerate(ids)}
        for column in (c for c in edited.columns if c != "trade_id"):
            # 先转成 object 再逐格写：往 float64 列里写手打的 "1200"，pandas 3 会抛 TypeError。
            values = out[column].astype(object)
            for key, value in zip(keys, edited[column]):
                values.iat[position[key]] = value
            out[column] = values

    wanted = [str(v or "").strip() for v in delete_ids]
    if wanted:
        missing = [k for k in wanted if k not in ids]
        if missing:
            raise ValueError(f"日志里没有这些 trade_id：{missing}，拒绝删除"
                             "（删掉了但其实没删，会让盈亏继续算那一笔）")
        out = out[~out["trade_id"].isin(wanted)]

    # 这一遍 _coerce 不能省：上面写过的列还是 object，后续算术照样不报错。
    return _coerce(out.reset_index(drop=True))


def serialize(df: pd.DataFrame) -> pd.DataFrame:
    """落盘与导出共用这一份：导出的 CSV 要和日志文件逐字节相同，使用者才能直接拿它放回去。"""
    out = _coerce(df)
    out[schema.DATE_COLUMN] = out[schema.DATE_COLUMN].dt.strftime("%Y-%m-%d")
    return out


def _dups(keys: list[str]) -> set[str]:
    seen: set[str] = set()
    return {k for k in keys if k in seen or seen.add(k)}


def next_trade_id(existing, now: datetime) -> str:
    return next(new_trade_ids(existing, now))


def new_trade_ids(existing, now: datetime) -> Iterator[str]:
    used = {str(t) for t in existing}
    prefix = now.strftime("%Y%m%d-%H%M%S")
    for seq in itertools.count(1):
        trade_id = f"{prefix}-{seq:03d}"
        if trade_id not in used:
            yield trade_id


def _coerce(df: pd.DataFrame) -> pd.DataFrame:
    out = df.loc[:, list(schema.COLUMNS)].copy()
    for col in schema.STR_COLUMNS:
        out[col] = out[col].fillna("").astype(str)
    for col in schema.NUM_COLUMNS:
        out[col] = pd.to_numeric(out[col], errors="raise").astype("float64")
    out[schema.DATE_COLUMN] = _to_datetime(out[schema.DATE_COLUMN])
    return out.reset_index(drop=True)


def _to_datetime(s: pd.Series) -> pd.Series:
    def one(v):
        if v is None or v is pd.NaT:
            return None
        if isinstance(v, str):
            return v.strip() or None
        if isinstance(v, datetime):
            return v.strftime("%Y-%m-%d")
        if isinstance(v, date):
            return v.isoformat()
        if pd.isna(v):
            return None
        raise TypeError(f"{schema.DATE_COLUMN} 列不认识的值 {v!r}")

    # 格式写死、解析不了就抛错：让 pandas 猜格式会认错手改的日期，变成 NaT 则这笔会从按日期的筛选里消失。
    return pd.to_datetime(s.map(one), format="%Y-%m-%d").astype("datetime64[ns]")
