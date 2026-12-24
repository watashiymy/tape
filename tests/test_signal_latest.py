from datetime import date, datetime

import pytest

from quant.signal import latest, scan_meta

HEAD = "date,symbol,strategy,action,close\n"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_the_newest_dated_file_wins_over_a_hand_made_backup(tmp_path):
    for name in ("2026-09-01", "2026-09-03", "zzz-latest"):
        _write(tmp_path / f"{name}.csv", HEAD)
    assert latest.signal_file(tmp_path).name == "2026-09-03.csv"
    assert latest.signal_file(tmp_path / "没有这个目录") is None


def test_a_symbol_two_strategies_agree_on_is_counted_once(tmp_path):
    path = _write(tmp_path / "2026-09-03.csv", HEAD + "2026-09-03,000333,ma_cross,BUY,71.5\n"
                  "2026-09-03,000333,donchian,BUY,71.5\n2026-09-03,600519,ma_cross,SELL,1500\n")
    assert latest.read_signals(path) == latest.Signals(date(2026, 9, 3), ("000333",), ("600519",))


def test_a_day_without_signals_is_a_result_not_an_error(tmp_path):
    got = latest.read_signals(_write(tmp_path / "2026-09-03.csv", HEAD))
    assert got.buys == got.sells == ()


@pytest.mark.parametrize("text", ["", "x,y\n1,2\n"], ids=["空文件", "列不对"])
def test_a_damaged_file_is_unreadable_rather_than_empty(tmp_path, text):
    path = _write(tmp_path / "2026-09-03.csv", text)
    for read in (latest.read_signals, latest.read_scan):
        with pytest.raises(latest.Unreadable):
            read(path)


def test_a_scan_counts_stocks_and_says_how_much_was_scanned(tmp_path):
    path = _write(tmp_path / "2026-09-03_limit300.csv", "date,symbol,strategy\n"
                  "2026-09-03,000333,ma_cross\n2026-09-03,000333,donchian\n2026-09-03,600519,ma_cross\n")
    assert latest.read_scan(path) == latest.Scan(date(2026, 9, 3), ("000333", "600519"), scan_meta.UNKNOWN_SCOPE)
    scan_meta.save_meta(scan_meta.ScanMeta(
        date=date(2026, 9, 3), scanned=300, pool_total=3000, limit=300, signals=3, skipped={}, failed=0,
        elapsed_s=1.0, started_at=datetime(2026, 9, 3, 18)), path)
    assert latest.read_scan(path).scope == "试跑 300 只"
    scan_meta.meta_path(path).write_text("{", encoding="utf-8")
    assert latest.read_scan(path).scope == scan_meta.UNKNOWN_SCOPE
