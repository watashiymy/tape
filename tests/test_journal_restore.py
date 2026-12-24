import errno
import multiprocessing as mp
import os
import tempfile
from pathlib import Path

import pandas as pd
import pytest

from quant.journal import store


def _row(trade_id: str, shares: int) -> dict:
    return {"trade_id": trade_id, "date": "2026-08-25", "time": "", "symbol": "600519",
            "name": "贵州茅台", "kind": "buy", "shares": shares, "price": 1500.0,
            "amount": shares * 1500.0, "fee": 5.0, "tax": 0.0, "source": "discretionary",
            "stop_plan": "", "reason": "", "note": ""}


def _save(path: Path, *rows: dict) -> bytes:
    store.save_trades(pd.DataFrame(list(rows), columns=store.schema.COLUMNS), path)
    return path.read_bytes()


def test_restore_swaps_the_journal_and_its_backup(tmp_path):
    path = tmp_path / "trades.csv"
    v1 = _save(path, _row("T1", 100))
    v2 = _save(path, _row("T1", 100), _row("T2", 200))
    assert store.backup_path(path).read_bytes() == v1

    n = store.restore_backup(path)

    assert n == 1
    assert path.read_bytes() == v1, "正式文件该变成上一版"
    assert store.backup_path(path).read_bytes() == v2, "刚才那版该成为备份（可以再换回）"


def test_restoring_twice_is_a_no_op(tmp_path):
    path = tmp_path / "trades.csv"
    _save(path, _row("T1", 100))
    v2 = _save(path, _row("T1", 100), _row("T2", 200))
    store.restore_backup(path)
    n = store.restore_backup(path)
    assert n == 2 and path.read_bytes() == v2


def test_restore_without_a_backup_raises_and_touches_nothing(tmp_path):
    path = tmp_path / "trades.csv"
    v1 = _save(path, _row("T1", 100))
    assert not store.backup_path(path).exists()
    with pytest.raises(FileNotFoundError, match="第一次保存"):
        store.restore_backup(path)
    assert path.read_bytes() == v1


def test_a_corrupt_backup_is_rejected_before_any_file_moves(tmp_path):
    path = tmp_path / "trades.csv"
    v1 = _save(path, _row("T1", 100))
    bak = store.backup_path(path)
    bak.write_text("symbol,kind\n600519,buy\n", encoding="utf-8")
    broken = bak.read_bytes()
    with pytest.raises(RuntimeError):
        store.restore_backup(path)
    assert path.read_bytes() == v1 and bak.read_bytes() == broken


def test_restore_leaves_no_temp_files_behind(tmp_path):
    path = tmp_path / "journal" / "trades.csv"
    _save(path, _row("T1", 100))
    _save(path, _row("T1", 100), _row("T2", 200))
    store.restore_backup(path)
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_restore_uses_the_same_lock_as_saving(tmp_path, monkeypatch):
    path = tmp_path / "trades.csv"
    _save(path, _row("T1", 100))
    _save(path, _row("T1", 100), _row("T2", 200))
    seen = []
    real = store.locked

    def spy(p=store.TRADES_PATH):
        seen.append(Path(p))
        return real(p)
    monkeypatch.setattr(store, "locked", spy)
    store.restore_backup(path)
    assert seen == [path]


def _two_versions(tmp_path) -> tuple[Path, bytes, bytes]:
    path = tmp_path / "trades.csv"
    v1 = _save(path, _row("T1", 100))
    v2 = _save(path, _row("T1", 100), _row("T2", 200))
    return path, v2, v1


def _names(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.iterdir())


# 单位是字节：两条记录的表比它小，_MANY 条的比它大。
_FILE_SIZE_LIMIT = 4096
_MANY = 60


def _restore_under_a_file_size_limit(path: str) -> None:
    """压低单个文件的大小上限，让系统真的在写到一半时拒绝（EFBIG），和磁盘写满是同一类失败。
    在子进程里做，上限就不会影响跑测试的进程；spawn 要求入口是模块级函数。退出码 0 表示如期被拒绝。
    """
    import resource
    import signal

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # 超限时内核先发这个信号，默认动作是杀掉进程
    _, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (_FILE_SIZE_LIMIT, hard))
    try:
        store.restore_backup(path)
    except OSError as e:
        raise SystemExit(0 if e.errno == errno.EFBIG else 3) from e
    raise SystemExit(4)


@pytest.mark.parametrize("big", ["当前这版", "上一版"])
def test_a_copy_the_system_refuses_halfway_leaves_nothing_behind(tmp_path, big):
    pytest.importorskip("resource")
    path = tmp_path / "trades.csv"
    few = [_row("T1", 100), _row("T2", 200)]
    many = [_row(f"T{i:03d}", 100) for i in range(_MANY)]
    first, second = (few, many) if big == "当前这版" else (many, few)
    previous, journal = _save(path, *first), _save(path, *second)
    assert min(len(journal), len(previous)) < _FILE_SIZE_LIMIT < max(len(journal), len(previous)), \
        "前提：一份抄得进去、另一份抄不进去"

    proc = mp.get_context("spawn").Process(target=_restore_under_a_file_size_limit, args=(str(path),))
    proc.start()
    proc.join(120)
    if proc.is_alive():
        proc.kill()
        proc.join()

    assert proc.exitcode == 0, f"前提没成立（退出码 {proc.exitcode}）：没有在抄的时候被系统拒绝"
    assert path.read_bytes() == journal and store.backup_path(path).read_bytes() == previous
    assert _names(path) == ["trades.csv", "trades.csv.bak", "trades.csv.lock"]


@pytest.mark.parametrize("failure", [OSError(errno.ENOSPC, "No space left on device"), KeyboardInterrupt()],
                         ids=["没有空间", "被打断"])
def test_when_the_second_temp_file_cannot_be_made_the_first_is_cleaned_up(tmp_path, monkeypatch, failure):
    path, journal, previous = _two_versions(tmp_path)
    real_mkstemp, made = tempfile.mkstemp, []

    def no_second_one(*args, **kwargs):
        made.append(1)
        if len(made) == 2:
            raise failure
        return real_mkstemp(*args, **kwargs)
    monkeypatch.setattr(store.tempfile, "mkstemp", no_second_one)

    with pytest.raises(type(failure)):
        store.restore_backup(path)

    assert len(made) == 2, "前提：失败的是第二个"
    assert path.read_bytes() == journal and store.backup_path(path).read_bytes() == previous
    assert _names(path) == ["trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_when_the_journal_cannot_be_replaced_nothing_changes(tmp_path, monkeypatch):
    path, journal, previous = _two_versions(tmp_path)
    real_replace = os.replace

    def the_journal_is_locked(src, dst, *args, **kwargs):
        if Path(dst) == path:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", the_journal_is_locked)

    with pytest.raises(PermissionError):
        store.restore_backup(path)

    assert path.read_bytes() == journal and store.backup_path(path).read_bytes() == previous
    assert _names(path) == ["trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_an_interrupt_right_after_the_journal_is_swapped_does_not_throw_that_version_away(
        tmp_path, monkeypatch):
    path, journal, previous = _two_versions(tmp_path)
    real_replace = os.replace

    def interrupted_just_after(src, dst, *args, **kwargs):
        real_replace(src, dst, *args, **kwargs)
        if Path(dst) == path:
            raise KeyboardInterrupt
    monkeypatch.setattr(store.os, "replace", interrupted_just_after)

    with pytest.raises(KeyboardInterrupt):
        store.restore_backup(path)

    assert path.read_bytes() == previous, "前提：日志确实已经换成了上一版"
    kept = [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]
    assert len(kept) == 1 and kept[0].read_bytes() == journal, "点恢复之前的那一版被当成垃圾收走了"


def test_an_interrupt_right_after_the_backup_is_swapped_is_not_mistaken_for_a_failure(
        tmp_path, monkeypatch):
    path, journal, previous = _two_versions(tmp_path)
    bak = store.backup_path(path)
    real_replace = os.replace

    def interrupted_just_after(src, dst, *args, **kwargs):
        real_replace(src, dst, *args, **kwargs)
        if Path(dst) == bak:
            raise KeyboardInterrupt
    monkeypatch.setattr(store.os, "replace", interrupted_just_after)

    with pytest.raises(KeyboardInterrupt):
        store.restore_backup(path)

    assert path.read_bytes() == previous and bak.read_bytes() == journal, "其实已经换完了"
    assert _names(path) == ["trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_restore_brings_the_journal_back_when_only_the_backup_is_left(tmp_path):
    path, _, previous = _two_versions(tmp_path)
    path.unlink()

    assert store.restore_backup(path) == 1

    assert path.read_bytes() == previous and store.backup_path(path).read_bytes() == previous
    assert _names(path) == ["trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_when_the_backup_cannot_be_replaced_the_journal_is_put_back(tmp_path, monkeypatch):
    path, journal, previous = _two_versions(tmp_path)
    bak = store.backup_path(path)
    real_replace = os.replace

    def the_backup_is_locked(src, dst, *args, **kwargs):
        if Path(dst) == bak:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", the_backup_is_locked)

    with pytest.raises(PermissionError):
        store.restore_backup(path)

    assert path.read_bytes() == journal, "恢复没做成，日志却停在了上一版"
    assert bak.read_bytes() == previous
    assert _names(path) == ["trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_when_even_putting_it_back_fails_the_error_says_where_that_version_is(tmp_path, monkeypatch):
    path, journal, previous = _two_versions(tmp_path)
    bak = store.backup_path(path)
    real_replace, renames = os.replace, []

    def only_the_first_rename_works(src, dst, *args, **kwargs):
        renames.append(Path(dst).name)
        if len(renames) > 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", only_the_first_rename_works)

    with pytest.raises(store.RestoreHalfDone) as caught:
        store.restore_backup(path)

    assert renames == ["trades.csv", "trades.csv.bak", "trades.csv"], \
        "前提：换日志成了 → 换备份没成 → 把日志换回去也没成"
    kept = caught.value.kept
    assert kept.parent == path.parent and kept.read_bytes() == journal, "点恢复之前的那一版得原样留着"
    assert path.read_bytes() == previous and bak.read_bytes() == previous
    assert _names(path) == sorted(["trades.csv", "trades.csv.bak", "trades.csv.lock", kept.name])
    assert str(kept) in str(caught.value), "错里要写明那一版在哪个文件里"
    assert isinstance(caught.value.__cause__, OSError) and "No space left" in str(caught.value.__cause__)


def test_an_unreadable_backup_is_reported_as_the_backup(tmp_path):
    path = tmp_path / "trades.csv"
    _save(path, _row("T1", 100))
    bak = store.backup_path(path)
    bak.write_text("symbol,kind\n600519,buy\n", encoding="utf-8")

    with pytest.raises(RuntimeError) as caught:
        store.restore_backup(path)

    said = str(caught.value)
    assert "上一版" in said and str(bak) in said, said
    assert ".bak.bak" not in said, f"让人去找一个不存在的文件: {said}"
    assert "不要删" not in said and "交易日志文件损坏" not in said, f"坏的是备份，不是日志: {said}"
    assert "列不匹配" in said, f"读不出来的原因要带上: {said}"
