import errno
import multiprocessing as mp
import os
import subprocess
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from quant.journal import schema, store

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 8, 28, 15, 30, 12)


def _row(**over) -> dict:
    row = dict(date=date(2026, 8, 27), time="14:35", symbol="000333", name="美的集团",
               kind="buy", shares=100.0, price=71.5, amount=7150.0, fee=5.0, tax=0.0,
               source="ma_cross", stop_plan=68.0, reason="20日线金叉", note="")
    row.update(over)
    return row


def _hammer_store(path: str, n: int) -> None:
    """子进程入口：spawn 要求它是模块级函数。"""
    for i in range(n):
        assert store.append_trade(_row(reason=f"第{i}次"), path)
        loaded = store.load_trades(path)
        assert list(loaded.columns) == list(schema.COLUMNS)
        assert len(loaded) >= 1
        assert loaded["symbol"].tolist() == ["000333"] * len(loaded)


def test_missing_file_returns_a_typed_empty_frame(tmp_path):
    df = store.load_trades(tmp_path / "journal" / "trades.csv")

    assert df.empty
    assert list(df.columns) == list(schema.COLUMNS)
    assert df["shares"].dtype == "float64"
    assert pd.api.types.is_datetime64_any_dtype(df["date"])


def test_empty_frame_has_the_same_dtypes_as_a_loaded_one(tmp_path):
    path = tmp_path / "trades.csv"
    empty = store.empty_trades()
    store.save_trades(pd.concat([empty, pd.DataFrame([_row(trade_id="x")])],
                                ignore_index=True), path)

    loaded = store.load_trades(path)

    assert dict(empty.dtypes.astype(str)) == dict(loaded.dtypes.astype(str))


def test_roundtrip_keeps_every_field(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(), path, now=NOW)

    df = store.load_trades(path)

    assert len(df) == 1
    got = df.iloc[0]
    assert got["date"] == pd.Timestamp("2026-08-27")
    assert got["time"] == "14:35"
    assert got["symbol"] == "000333"
    assert got["name"] == "美的集团"
    assert got["kind"] == "buy"
    assert got["shares"] == pytest.approx(100.0)
    assert got["price"] == pytest.approx(71.5)
    assert got["amount"] == pytest.approx(7150.0)
    assert got["fee"] == pytest.approx(5.0)
    assert got["tax"] == pytest.approx(0.0)
    assert got["source"] == "ma_cross"
    assert got["stop_plan"] == pytest.approx(68.0)
    assert got["reason"] == "20日线金叉"


def test_leading_zero_symbol_survives_the_roundtrip(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(symbol="000333"), path, now=NOW)

    df = store.load_trades(path)

    assert df["symbol"].tolist() == ["000333"]
    assert isinstance(df["symbol"].iloc[0], str)


def test_leading_zero_survives_a_second_append(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(symbol="000333"), path, now=NOW)
    store.append_trade(_row(symbol="600519", name="贵州茅台"), path, now=NOW)

    assert store.load_trades(path)["symbol"].tolist() == ["000333", "600519"]


def test_chinese_text_roundtrips(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="跌破止损，认输", note="手滑多下了一档"), path, now=NOW)

    df = store.load_trades(path)
    assert df["reason"].iloc[0] == "跌破止损，认输"
    assert df["note"].iloc[0] == "手滑多下了一档"


def test_file_has_a_utf8_bom_so_excel_opens_it_directly(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(), path, now=NOW)

    assert path.read_bytes().startswith(b"\xef\xbb\xbf")


def test_plain_utf8_without_bom_still_loads(tmp_path):
    path = tmp_path / "trades.csv"
    header = ",".join(schema.COLUMNS)
    body = "t1,2026-08-27,,000333,美的集团,buy,100.0,71.5,7150.0,5.0,0.0,ma_cross,,手改,"
    path.write_text(f"{header}\n{body}\n", encoding="utf-8")

    df = store.load_trades(path)

    assert df["symbol"].tolist() == ["000333"] and df["reason"].tolist() == ["手改"]


def test_note_reading_NA_is_text_not_a_missing_value(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(note="NA", reason="nan"), path, now=NOW)

    df = store.load_trades(path)

    assert df["note"].iloc[0] == "NA" and df["reason"].iloc[0] == "nan"


def test_blank_optional_fields_come_back_as_empty_string_and_nan(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(dict(date=date(2026, 8, 27), symbol="000333", kind="dividend",
                            amount=328.0), path, now=NOW)

    got = store.load_trades(path).iloc[0]

    assert got["time"] == "" and got["note"] == ""
    assert pd.isna(got["shares"]) and pd.isna(got["stop_plan"])


def test_append_returns_a_trade_id_that_is_written_to_the_file(tmp_path):
    path = tmp_path / "trades.csv"
    tid = store.append_trade(_row(), path, now=NOW)

    assert tid == "20260828-153012-001"
    assert store.load_trades(path)["trade_id"].tolist() == [tid]


def test_existing_trade_ids_never_change_when_appending(tmp_path):
    path = tmp_path / "trades.csv"
    first = store.append_trade(_row(), path, now=NOW)
    store.append_trade(_row(symbol="600519"), path, now=datetime(2026, 8, 29, 9, 31, 0))

    assert store.load_trades(path)["trade_id"].tolist()[0] == first


def test_two_appends_in_the_same_second_get_different_ids(tmp_path):
    path = tmp_path / "trades.csv"
    a = store.append_trade(_row(), path, now=NOW)
    b = store.append_trade(_row(symbol="600519"), path, now=NOW)

    assert a != b
    assert store.load_trades(path)["trade_id"].tolist() == [a, b]


def test_trade_id_is_based_on_entry_time_not_the_trade_date(tmp_path):
    path = tmp_path / "trades.csv"
    tid = store.append_trade(_row(date=date(2020, 1, 2)), path, now=NOW)

    assert tid.startswith("20260828")


def test_append_refuses_a_caller_supplied_trade_id(tmp_path):
    with pytest.raises(ValueError, match="trade_id"):
        store.append_trade(_row(trade_id="我自己编的"), tmp_path / "trades.csv")


def test_append_rejects_unknown_fields(tmp_path):
    with pytest.raises(ValueError, match="symbol_code"):
        store.append_trade(_row(symbol_code="000333"), tmp_path / "trades.csv")


def test_append_creates_the_directory(tmp_path):
    path = tmp_path / "journal" / "trades.csv"
    store.append_trade(_row(), path, now=NOW)

    assert path.exists()


def test_a_failed_write_leaves_the_old_file_intact(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    before = path.read_bytes()

    def boom(*a, **kw):
        raise OSError("disk full")

    original = pd.DataFrame.to_csv
    pd.DataFrame.to_csv = boom
    try:
        with pytest.raises(OSError):
            store.append_trade(_row(reason="第二笔"), path, now=NOW)
    finally:
        pd.DataFrame.to_csv = original

    assert path.read_bytes() == before
    assert list(tmp_path.glob("*.tmp")) == []


def test_concurrent_writers_never_see_a_half_written_file(tmp_path):
    path = str(tmp_path / "trades.csv")
    ctx = mp.get_context("spawn")
    procs = [ctx.Process(target=_hammer_store, args=(path, 60)) for _ in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(300)

    assert [p.exitcode for p in procs] == [0, 0]
    assert list(tmp_path.glob("*.tmp")) == []


def test_missing_columns_raise_loudly_with_the_path(tmp_path):
    path = tmp_path / "trades.csv"
    path.write_text("symbol,price\n000333,71.5\n", encoding="utf-8")

    with pytest.raises(RuntimeError) as ei:
        store.load_trades(path)

    assert str(path) in str(ei.value)
    assert "fee" in str(ei.value)


def test_unknown_extra_columns_raise_loudly(tmp_path):
    path = tmp_path / "trades.csv"
    path.write_text(",".join(schema.COLUMNS) + ",我的批注\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="我的批注"):
        store.load_trades(path)


def test_undecodable_file_raises_loudly(tmp_path):
    path = tmp_path / "trades.csv"
    path.write_bytes((",".join(schema.COLUMNS) + "\n").encode("utf-8")
                     + "t1,2026-08-27,,000333,美的集团,buy,100,71.5,7150,5,0,ma_cross,,理由,\n"
                     .encode("gbk"))

    with pytest.raises(RuntimeError) as ei:
        store.load_trades(path)
    assert str(path) in str(ei.value)


def test_unparsable_date_column_raises_loudly(tmp_path):
    path = tmp_path / "trades.csv"
    header = ",".join(schema.COLUMNS)
    path.write_text(f"{header}\nt1,八月二十七,,000333,美的,buy,100,71.5,7150,5,0,ma_cross,,x,\n",
                    encoding="utf-8")

    with pytest.raises(RuntimeError, match="date"):
        store.load_trades(path)


def test_corruption_message_points_at_the_backup_not_at_deleting_the_file(tmp_path):
    path = tmp_path / "trades.csv"
    path.write_text("symbol,price\n000333,71.5\n", encoding="utf-8")

    with pytest.raises(RuntimeError) as ei:
        store.load_trades(path)

    msg = str(ei.value)
    assert str(store.backup_path(path)) in msg, msg
    assert "git checkout" not in msg, f"日志已不在版本控制里，这是假出路：{msg}"
    assert "删除该文件" not in msg


def test_save_rejects_a_frame_with_wrong_columns(tmp_path):
    with pytest.raises(ValueError):
        store.save_trades(pd.DataFrame([{"symbol": "000333"}]), tmp_path / "trades.csv")


def test_save_writes_columns_in_the_declared_order(tmp_path):
    path = tmp_path / "trades.csv"
    shuffled = store.empty_trades().loc[:, list(reversed(schema.COLUMNS))]

    store.save_trades(shuffled, path)

    assert path.read_text(encoding="utf-8-sig").splitlines()[0] == ",".join(schema.COLUMNS)


def test_the_first_save_creates_no_backup_and_does_not_complain(tmp_path):
    path = tmp_path / "trades.csv"

    store.append_trade(_row(reason="第一笔"), path, now=NOW)

    assert path.exists()
    assert not store.backup_path(path).exists(), "无中生有造了一份备份"


def test_the_second_save_keeps_the_previous_version_byte_for_byte(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    first = path.read_bytes()

    store.append_trade(_row(reason="第二笔"), path, now=NOW)

    bak = store.backup_path(path)
    assert bak.read_bytes() == first
    assert bak.read_bytes() != path.read_bytes()
    assert len(store.load_trades(path)) == 2
    assert len(store.load_trades(bak)) == 1, "备份必须还是一份能直接读回的日志"


def test_the_backup_sits_next_to_the_journal(tmp_path):
    path = tmp_path / "journal" / "trades.csv"
    assert store.backup_path(path) == tmp_path / "journal" / "trades.csv.bak"
    assert store.backup_path(str(path)) == tmp_path / "journal" / "trades.csv.bak"


def test_a_third_save_overwrites_the_backup_with_the_second_version(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    store.append_trade(_row(reason="第二笔"), path, now=NOW)
    second = path.read_bytes()

    store.append_trade(_row(reason="第三笔"), path, now=NOW)

    assert store.backup_path(path).read_bytes() == second
    # 连目录一起比：只比 .bak 的内容，看不出多留了一层备份。
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_a_failed_backup_is_not_swallowed(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    before = path.read_bytes()
    # 用同名目录占住 .bak，另存上一版那一步就会失败。
    store.backup_path(path).mkdir()

    with pytest.raises(OSError):
        store.append_trade(_row(reason="第二笔"), path, now=NOW)

    assert path.read_bytes() == before, "备份失败时不许把新版写进日志"
    assert list(tmp_path.glob("*.tmp")) == []


def test_the_backup_leaves_no_tmp_files(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    store.append_trade(_row(reason="第二笔"), path, now=NOW)

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]
    assert store.lock_path(path).read_bytes() == b"", "锁文件必须永远是空的"


def test_editing_the_whole_table_still_leaves_the_previous_version_behind(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    before = path.read_bytes()

    store.save_trades(store.empty_trades(), path)

    assert len(store.load_trades(path)) == 0
    assert store.backup_path(path).read_bytes() == before
    assert len(store.load_trades(store.backup_path(path))) == 1


def _two_saves(tmp_path) -> tuple[Path, bytes, bytes]:
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    store.append_trade(_row(symbol="600519", name="贵州茅台", reason="第二笔"), path, now=NOW)
    journal, previous = path.read_bytes(), store.backup_path(path).read_bytes()
    assert previous != journal, "前提：上一版与当前这版不一样，换没换才看得出来"
    return path, journal, previous


def _disk_full(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(pd.DataFrame, "to_csv", boom)


def test_a_failed_write_leaves_the_previous_version_alone_too(tmp_path, monkeypatch):
    path, journal, previous = _two_saves(tmp_path)
    _disk_full(monkeypatch)

    with pytest.raises(OSError, match="No space left"):
        store.append_trade(_row(symbol="600036", name="招商银行", reason="第三笔"), path, now=NOW)

    assert path.read_bytes() == journal
    assert store.backup_path(path).read_bytes() == previous, \
        "上一版被换成了当前这一版：唯一的撤销手段没了"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_a_failed_write_does_not_conjure_a_backup(tmp_path, monkeypatch):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    journal = path.read_bytes()
    _disk_full(monkeypatch)

    with pytest.raises(OSError, match="No space left"):
        store.append_trade(_row(symbol="600519", name="贵州茅台", reason="第二笔"), path, now=NOW)

    assert path.read_bytes() == journal
    assert not store.backup_path(path).exists(), "没写成的保存留下了一份「上一版」"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["trades.csv", "trades.csv.lock"]


def test_a_write_interrupted_by_ctrl_c_changes_nothing_either(tmp_path, monkeypatch):
    path, journal, previous = _two_saves(tmp_path)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(pd.DataFrame, "to_csv", interrupted)

    with pytest.raises(KeyboardInterrupt):
        store.append_trade(_row(symbol="600036", name="招商银行", reason="第三笔"), path, now=NOW)

    assert path.read_bytes() == journal
    assert store.backup_path(path).read_bytes() == previous
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]


# 单位是字节：几条记录的表比它小，_BIG 那张表（40 条，每条备注 900 字节）比它大。
_FILE_SIZE_LIMIT = 4096
_BIG = (40, "占地方" * 100)


def _table(n: int, note: str = "") -> pd.DataFrame:
    return pd.DataFrame([_row(trade_id=f"T{i:03d}", note=note) for i in range(n)],
                        columns=list(schema.COLUMNS))


def _save_under_a_file_size_limit(path: str, n: int, note: str) -> None:
    """压低单个文件的大小上限，让系统真的在写到一半时拒绝（EFBIG），和磁盘写满是同一类失败。
    在子进程里做，上限就不会影响跑测试的进程；spawn 要求入口是模块级函数。退出码 0 表示如期被拒绝。
    """
    import resource
    import signal

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # 超限时内核先发这个信号，默认动作是杀掉进程
    _, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (_FILE_SIZE_LIMIT, hard))
    try:
        store.save_trades(_table(n, note), path)
    except OSError as e:
        raise SystemExit(0 if e.errno == errno.EFBIG else 3) from e
    raise SystemExit(4)


def _refused_by_the_system(path: Path, n: int, note: str = "") -> None:
    proc = mp.get_context("spawn").Process(target=_save_under_a_file_size_limit,
                                           args=(str(path), n, note))
    proc.start()
    proc.join(120)
    if proc.is_alive():
        proc.kill()
        proc.join()
    assert proc.exitcode == 0, f"前提没成立（退出码 {proc.exitcode}）：没有在写的时候被系统拒绝"


def test_a_write_the_system_refuses_halfway_changes_nothing(tmp_path):
    pytest.importorskip("resource")
    path, journal, previous = _two_saves(tmp_path)
    assert len(journal) < _FILE_SIZE_LIMIT, "前提：现有的日志比限制小——另存上一版那一步写得进去"

    # 新表比上限大：被拒绝的是写新内容那一步。
    _refused_by_the_system(path, *_BIG)

    assert path.read_bytes() == journal
    assert store.backup_path(path).read_bytes() == previous, \
        "上一版被换成了当前这一版：唯一的撤销手段没了"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_a_backup_the_system_refuses_halfway_leaves_the_old_one_whole(tmp_path):
    pytest.importorskip("resource")
    path = tmp_path / "trades.csv"
    store.save_trades(_table(2), path)
    store.save_trades(_table(*_BIG), path)
    journal, previous = path.read_bytes(), store.backup_path(path).read_bytes()
    assert len(previous) < _FILE_SIZE_LIMIT < len(journal), \
        "前提：两条记录的表写得进去（下面要存的一条更是），现有的日志另存不进去"

    # 新表比上限小、现有日志比上限大：被拒绝的是另存上一版那一步。
    _refused_by_the_system(path, 1)

    assert path.read_bytes() == journal, "另存上一版没做成，日志却换了"
    assert store.backup_path(path).read_bytes() == previous, "另存到一半失败，把原来的上一版写坏了"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["trades.csv", "trades.csv.bak"]


def test_a_backup_that_cannot_be_moved_into_place_leaves_the_old_one_there(tmp_path, monkeypatch):
    path, journal, previous = _two_saves(tmp_path)
    bak = store.backup_path(path)
    real_replace = os.replace

    def no_room_for_the_backup(src, dst, *args, **kwargs):
        if Path(dst) == bak:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", no_room_for_the_backup)

    with pytest.raises(OSError, match="No space left"):
        store.append_trade(_row(symbol="600036", name="招商银行", reason="第三笔"), path, now=NOW)

    assert path.read_bytes() == journal, "另存上一版没做成，日志却换了"
    assert bak.exists() and bak.read_bytes() == previous, "另存没做成，却把原来的上一版弄丢了"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]


def test_the_previous_version_is_in_place_before_the_journal_is_replaced(tmp_path, monkeypatch):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(reason="第一笔"), path, now=NOW)
    first = path.read_bytes()
    bak = store.backup_path(path)
    seen: list[tuple[bytes, bytes | None]] = []
    real_replace = os.replace

    # 写完之后再看分不出先后，所以在换日志的那一刻看 .bak 里是什么。
    def spy(src, dst, *args, **kwargs):
        if Path(dst) == path:
            seen.append((path.read_bytes(), bak.read_bytes() if bak.exists() else None))
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", spy)

    store.append_trade(_row(symbol="600519", name="贵州茅台", reason="第二笔"), path, now=NOW)

    assert seen == [(first, first)], "换日志的那一刻，被换掉的那一版还不在 .bak 里"
    assert path.read_bytes() != first, "前提：日志真的换成了新的一版"


def test_the_gap_that_is_left_a_failed_final_rename_costs_the_previous_version(tmp_path, monkeypatch):
    path, journal, previous = _two_saves(tmp_path)
    real_replace = os.replace

    def refuse_the_journal(src, dst, *args, **kwargs):
        if Path(dst) == path:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real_replace(src, dst, *args, **kwargs)
    monkeypatch.setattr(store.os, "replace", refuse_the_journal)

    with pytest.raises(PermissionError) as caught:
        store.append_trade(_row(symbol="600036", name="招商银行", reason="第三笔"), path, now=NOW)

    assert path.read_bytes() == journal
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "trades.csv", "trades.csv.bak", "trades.csv.lock"]
    assert store.backup_path(path).read_bytes() == journal, \
        "已知的缺口变了：若是补上了回退，这里该是 == previous，把这条断言改过去"
    assert store.PREVIOUS_VERSION_SPENT in _notes(caught.value), \
        "上一版被换掉了，却没有任何一句话告诉调用方"


def _notes(error: BaseException) -> list[str]:
    return list(getattr(error, "__notes__", []))


def test_the_spent_note_is_only_said_when_a_previous_version_was_really_lost(tmp_path, monkeypatch):
    path, journal, previous = _two_saves(tmp_path)
    more = _row(symbol="600036", name="招商银行", reason="第三笔")

    with monkeypatch.context() as patch:
        _disk_full(patch)
        with pytest.raises(OSError) as caught:
            store.append_trade(more, path, now=NOW)
    assert _notes(caught.value) == []

    real_replace = os.replace

    def refuse(target: Path):
        def replace(src, dst, *args, **kwargs):
            if Path(dst) == target:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_replace(src, dst, *args, **kwargs)
        return replace

    with monkeypatch.context() as patch:
        patch.setattr(store.os, "replace", refuse(store.backup_path(path)))
        with pytest.raises(OSError) as caught:
            store.append_trade(more, path, now=NOW)
    assert _notes(caught.value) == []
    assert path.read_bytes() == journal and store.backup_path(path).read_bytes() == previous

    fresh = tmp_path / "fresh" / "trades.csv"
    store.append_trade(_row(reason="第一笔"), fresh, now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(store.os, "replace", refuse(fresh))
        with pytest.raises(OSError) as caught:
            store.append_trade(more, fresh, now=NOW)
    assert _notes(caught.value) == []

    gone = tmp_path / "gone" / "trades.csv"
    store.append_trade(_row(reason="第一笔"), gone, now=NOW)
    store.append_trade(more, gone, now=NOW)
    gone.unlink()
    kept = store.backup_path(gone).read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(store.os, "replace", refuse(gone))
        with pytest.raises(OSError) as caught:
            store.save_trades(store.empty_trades(), gone)
    assert _notes(caught.value) == []
    assert store.backup_path(gone).read_bytes() == kept


def test_the_repo_journal_still_loads_if_this_machine_has_one():
    path = ROOT / "journal" / "trades.csv"
    if not path.exists():
        pytest.skip("本机还没记过任何一笔（新克隆的正常状态）")

    df = store.load_trades(path)
    assert list(df.columns) == list(schema.COLUMNS)


def test_a_fresh_clone_without_any_journal_file_works_out_of_the_box(tmp_path):
    path = tmp_path / "journal" / "trades.csv"

    assert len(store.load_trades(path)) == 0
    store.append_trade(_row(), path, now=NOW)
    assert len(store.load_trades(path)) == 1


def test_the_journal_and_its_backup_are_gitignored():
    for rel in ("journal/trades.csv", "journal/trades.csv.bak"):
        proc = subprocess.run(["git", "check-ignore", rel],
                              cwd=ROOT, capture_output=True, text=True)
        assert proc.returncode == 0, f"{rel} 没有被 .gitignore 掉：用户数据不该进版本控制"
