from __future__ import annotations

import sys
import threading
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from quant import filelock  # noqa: E402
from quant.journal import store  # noqa: E402


def _load_pool():
    import importlib.util
    spec = importlib.util.spec_from_file_location("qd_pool_conc", ROOT / "app" / "pool.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qd_pool_conc"] = mod
    spec.loader.exec_module(mod)
    return mod


_pool = _load_pool()


def _seed_universe(settings_path) -> tuple[str, ...]:
    import yaml
    return tuple(yaml.safe_load(Path(settings_path).read_text(encoding="utf-8"))["universe"])

WORKERS = 8


REAL_CONFIG = ROOT / "config" / "settings.yaml"


def _row(i: int) -> dict:
    return {"date": date(2026, 9, 2), "time": "14:35", "symbol": "600519",
            "name": "贵州茅台", "kind": "buy", "shares": 100.0, "price": 1500.0,
            "amount": 150000.0, "fee": 37.5, "tax": 0.0, "source": "manual",
            "stop_plan": None, "reason": f"第 {i} 笔", "note": ""}


def _run_together(fn, n: int = WORKERS) -> list[BaseException]:
    # Barrier 让线程同时起跑：不卡的话，第一个线程在第二个启动前就跑完了，竞态不会发生。
    gate = threading.Barrier(n)
    errors: list[BaseException] = []

    def worker(i: int) -> None:
        gate.wait()
        try:
            fn(i)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


def test_concurrent_appends_keep_every_trade(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(0), path)

    assert _run_together(lambda i: store.append_trade(_row(i + 1), path)) == []

    df = store.load_trades(path)
    assert len(df) == WORKERS + 1, f"丢了 {WORKERS + 1 - len(df)} 笔"
    assert df["trade_id"].is_unique, "主键撞车：重复主键的表现是「删一笔少两笔」"


def test_the_unlocked_version_really_does_lose_trades(tmp_path):
    """对照组：不加锁必须真的丢数据，否则上一条测试什么也没证明。"""
    path = tmp_path / "trades.csv"
    store.append_trade(_row(0), path)

    def unlocked_append(i: int) -> None:
        df = store.load_trades(path)
        row = {c: None for c in df.columns} | _row(i + 1) | {"trade_id": f"T{i:03d}"}
        merged = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
        store.save_trades(merged, path)

    assert _run_together(unlocked_append) == [], \
        "线程里抛了异常——那不叫'丢单'，这条对照当场失去意义"
    assert len(store.load_trades(path)) < WORKERS + 1, \
        "没加锁却一笔没丢——并发没真正发生，上面那条测试是空跑"


def test_the_lock_file_is_disposable(tmp_path):
    path = tmp_path / "trades.csv"
    store.append_trade(_row(1), path)
    lock = store.lock_path(path)
    assert lock.exists() and lock.read_bytes() == b""

    lock.unlink()
    store.append_trade(_row(2), path)
    assert len(store.load_trades(path)) == 2


def test_edits_inside_the_lock_see_the_freshest_table(tmp_path):
    path = tmp_path / "trades.csv"
    first = store.append_trade(_row(1), path)
    stale = store.load_trades(path)
    second = store.append_trade(_row(2), path)

    with store.locked(path):  # 照 app/journal_ui.save_edits 的写法
        fresh = store.load_trades(path)
        edits = pd.DataFrame([{"trade_id": first, "reason": "改过了"}])
        store.save_trades(store.apply_edits(fresh, edits), path)

    out = store.load_trades(path)
    assert set(out["trade_id"]) == {first, second}, "另一个标签页那笔被抹掉了"
    assert len(stale) == 1


def _load_journal_ui():
    import importlib.util
    spec = importlib.util.spec_from_file_location("qd_journal_ui_conc", ROOT / "app" / "journal_ui.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qd_journal_ui_conc"] = mod
    spec.loader.exec_module(mod)
    return mod


_journal_ui = _load_journal_ui()


def _seed_trades(path: Path, n: int) -> list[str]:
    rows = [_row(i) | {"trade_id": f"T{i:03d}"} for i in range(n)]
    store.save_trades(pd.DataFrame(rows, columns=list(store.schema.COLUMNS)), path)
    return [row["trade_id"] for row in rows]


def test_concurrent_deletes_all_take_effect(tmp_path, monkeypatch):
    monkeypatch.setattr(_journal_ui, "flash", lambda level, text: None)  # 线程里没有 Streamlit 会话，flash 存不了提示
    path = tmp_path / "trades.csv"
    ids = _seed_trades(path, WORKERS + 1)
    done: list[bool] = [False] * WORKERS

    def delete(i: int) -> None:
        done[i] = _journal_ui.delete_trades([ids[i]], path=path, today=date(2026, 9, 3))

    assert _run_together(delete) == []
    assert done == [True] * WORKERS, "有的标签页没删成"
    left = list(store.load_trades(path)["trade_id"])
    assert left == [ids[-1]], f"删掉的记录又回来了 {len(left) - 1} 条: {left}"


def test_the_unlocked_delete_really_does_bring_records_back(tmp_path):
    path = tmp_path / "trades.csv"
    ids = _seed_trades(path, WORKERS + 1)

    def unlocked_delete(i: int) -> None:
        df = store.load_trades(path)
        merged = store.apply_edits(df, pd.DataFrame(columns=["trade_id"]), delete_ids=[ids[i]])
        store.save_trades(merged, path)

    assert _run_together(unlocked_delete) == [], \
        "线程里抛了异常——那不叫'删掉的又回来'，这条对照当场失去意义"
    assert len(store.load_trades(path)) > 1, \
        "没加锁却一条没回来——并发没真正发生，上面那条测试是空跑"


def test_concurrent_pool_adds_keep_every_symbol(tmp_path):
    from quant.config import load_local_universe

    settings = tmp_path / "settings.yaml"
    settings.write_text(REAL_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")

    # 要挑种子池之外的代码：已经在池里的，pool.add 直接返回、不写文件，测不到并发。
    seed = set(load_local_universe(settings) or ()) | set(_seed_universe(settings))
    picks = [s for s in ("600009", "600028", "600050", "600104", "600585",
                         "600690", "601006", "601111", "601857", "601988")
             if s not in seed][:8]
    assert len(picks) == 8, f"备选里可用的不足 8 只：{picks}"
    allowed = frozenset({*seed, *picks})

    assert _run_together(lambda i: _pool.add(picks[i], config_path=settings,
                                             allowed=allowed), len(picks)) == []

    got = set(load_local_universe(settings) or ())
    assert set(picks) <= got, f"丢了 {sorted(set(picks) - got)}"
    assert seed <= got, "原有的池子成员被冲掉了"


@pytest.mark.parametrize("fn", [filelock.lock_path, store.lock_path])
def test_lock_path_hangs_the_suffix_off_the_full_name(fn, tmp_path):
    assert fn(tmp_path / "trades.csv").name == "trades.csv.lock"
