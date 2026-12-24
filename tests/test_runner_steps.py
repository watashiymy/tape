from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from quant.runner import steps  # noqa: E402

DAY = date(2026, 9, 1)


def _scan(dirpath: Path, day: str, *, scanned=3010, pool=3010, failed=0, signals=86,
          limit=None) -> None:
    dirpath.mkdir(parents=True, exist_ok=True)
    stem = day if limit is None else f"{day}_limit{limit}"
    (dirpath / f"{stem}.csv").write_text("date,symbol\n", encoding="utf-8")
    (dirpath / f"{stem}.meta.json").write_text(json.dumps({
        "date": day, "scanned": scanned, "pool_total": pool, "limit": limit,
        "is_full": scanned == pool, "signals": signals, "skipped": {},
        "failed": failed, "elapsed_s": 900.0, "started_at": f"{day}T18:30:00",
    }), encoding="utf-8")


def test_scan_status_says_it_never_ran_instead_of_zero(tmp_path):
    got = steps.scan_status(tmp_path / "scan", DAY)
    assert steps.UNKNOWN in got.text and got.ready is False
    assert "0" not in got.text


def test_scan_status_quotes_the_same_scope_wording_as_the_badge(tmp_path):
    d = tmp_path / "scan"
    _scan(d, "2026-09-01")
    got = steps.scan_status(d, DAY)
    assert "2026-09-01" in got.text and "全量 3010 只" in got.text and "86" in got.text
    assert got.ready is True


def test_scan_status_carries_the_failure_count_through(tmp_path):
    d = tmp_path / "scan"
    _scan(d, "2026-09-01", failed=800, signals=0)
    assert "800" in steps.scan_status(d, DAY).text


def test_scan_status_flags_a_stale_result(tmp_path):
    d = tmp_path / "scan"
    _scan(d, "2026-08-25")
    assert "不是今天的" in steps.scan_status(d, DAY).text


def test_scan_status_survives_a_product_with_no_meta(tmp_path):
    d = tmp_path / "scan"
    d.mkdir(parents=True)
    (d / "2026-08-20.csv").write_text("date,symbol\n", encoding="utf-8")
    got = steps.scan_status(d, DAY)
    assert "范围未知" in got.text and got.ready is True


def test_pool_status_separates_broken_config_from_empty_pool():
    broken = steps.pool_status(None)
    empty = steps.pool_status(())
    assert "读不到" in broken.text and broken.ready is False
    assert "文件" not in broken.text, "别把人支去找文件——「信号池」页的错误会指名"
    assert "空的" in empty.text and empty.ready is False
    assert broken.text != empty.text


def test_pool_status_counts_without_naming_any_file():
    got = steps.pool_status(("600519", "000333"))
    assert "2 只" in got.text and "yaml" not in got.text
    assert got.ready is True


def test_signal_status_says_it_never_ran(tmp_path):
    got = steps.signal_status(tmp_path / "signals", DAY)
    assert steps.UNKNOWN in got.text and got.ready is False


def test_signal_status_never_claims_there_are_no_signals_today(tmp_path):
    d = tmp_path / "signals"
    d.mkdir(parents=True)
    (d / "2026-09-01.csv").write_text("date,symbol\n", encoding="utf-8")
    got = steps.signal_status(d, DAY)
    assert "2026-09-01" in got.text and got.ready is True
    assert "无信号" not in got.text and "没有信号" not in got.text


def test_signal_status_flags_a_stale_result(tmp_path):
    d = tmp_path / "signals"
    d.mkdir(parents=True)
    (d / "2026-08-28.csv").write_text("date,symbol\n", encoding="utf-8")
    assert "不是今天的" in steps.signal_status(d, DAY).text


@pytest.mark.parametrize("fn", [steps.scan_status, steps.signal_status])
def test_a_missing_directory_is_not_an_error(fn, tmp_path):
    assert fn(tmp_path / "does-not-exist", DAY).ready is False


def test_signal_status_ignores_files_whose_name_is_not_a_trading_day(tmp_path):
    d = tmp_path / "signals"
    d.mkdir(parents=True)
    (d / "备份.csv").write_text("date,symbol\n", encoding="utf-8")
    (d / "zzz-latest.csv").write_text("date,symbol\n", encoding="utf-8")
    got = steps.signal_status(d, DAY)
    assert steps.UNKNOWN in got.text and got.ready is False
    assert "备份" not in got.text and "zzz" not in got.text

    (d / "2026-08-28.csv").write_text("date,symbol\n", encoding="utf-8")
    # 按文件名倒序取第一个会取到 zzz-latest。
    assert "2026-08-28" in steps.signal_status(d, DAY).text


def test_a_trial_run_with_failures_does_not_nest_parentheses(tmp_path):
    d = tmp_path / "scan"
    _scan(d, "2026-09-01", scanned=100, pool=3010, limit=100, failed=7, signals=0)
    text = steps.scan_status(d, DAY).text
    assert "（（" not in text and "））" not in text, text
    assert "7" in text and "试跑 100 只" in text


def test_backtest_status_names_the_latest_run_and_counts_them():
    s = steps.backtest_status(["时序动量 2026-09-05 21:21", "双均线交叉 2026-09-05 21:21"])
    assert s.ready is True
    assert s.text == "最近一次：时序动量 2026-09-05 21:21，共 2 次", s.text


def test_backtest_status_says_never_only_when_there_is_no_result_at_all():
    s = steps.backtest_status([])
    assert s.ready is False and steps.UNKNOWN in s.text, s.text


def test_the_no_result_wording_does_not_claim_the_job_never_ran(tmp_path):
    texts = [steps.scan_status(tmp_path / "scan", DAY).text,
             steps.signal_status(tmp_path / "signals", DAY).text,
             steps.backtest_status([]).text]
    for text in texts:
        assert text.startswith(steps.UNKNOWN), text
        for claim in ("没跑过", "没扫过", "没人盯", "没做过"):
            assert claim not in text, f"任务也许正在跑、也许跑失败了——只能说没有结果: {text}"
        assert "才" in text, f"后半句说的应是'跑完一次才有什么': {text}"
    assert steps.UNKNOWN == "还没有结果"


def test_the_backtest_no_result_sentence_does_not_say_the_same_thing_twice():
    text = steps.backtest_status([]).text
    assert text.count("没有") == 1 and "结果" in text, text
