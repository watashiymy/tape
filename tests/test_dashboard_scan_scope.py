import pytest
from streamlit.testing.v1 import AppTest

from quant.signal import scan_meta
from tests.conftest import copy_app, goto_page

SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
DAY = "2026-08-27"
# 两份产物的标的故意不同，面板挑错文件时断言才看得出来。
FULL_ROWS = ("600000", "000020")
TRIAL_ROWS = ("600519",)


def _row(symbol: str) -> str:
    return f"{DAY},{symbol},某股票,ma_cross,11.74,-5.09,2.9e8,4.22\n"


def _write_scan(tmp_path, *, limit=None, symbols=FULL_ROWS, pool_total=3010,
                with_meta=True) -> None:
    from datetime import date, datetime

    scan_dir = tmp_path / "output" / "scan"
    scan_dir.mkdir(parents=True, exist_ok=True)
    day = date.fromisoformat(DAY)
    csv = scan_meta.scan_csv_path(day, limit, scan_dir)
    csv.write_text(SCAN_HEADER + "".join(_row(s) for s in symbols), encoding="utf-8")
    if with_meta:
        scan_meta.save_meta(scan_meta.ScanMeta(
            date=day, scanned=limit or pool_total, pool_total=pool_total, limit=limit,
            signals=len(symbols), skipped={"no_signal": 1}, failed=0, elapsed_s=12.0,
            started_at=datetime(2026, 8, 27, 18, 32, 11)), csv)


def _only_full(tmp_path):
    _write_scan(tmp_path)


def _only_trial(tmp_path):
    _write_scan(tmp_path, limit=3, symbols=TRIAL_ROWS)


def _both(tmp_path):
    _write_scan(tmp_path, limit=3, symbols=TRIAL_ROWS)
    _write_scan(tmp_path)


def _neither(tmp_path):
    pass


def _legacy(tmp_path):
    _write_scan(tmp_path, with_meta=False)


STATES = [("只有全量", _only_full), ("只有试跑", _only_trial), ("两者都有", _both),
          ("都没有", _neither), ("有CSV无meta", _legacy)]


def _open(tmp_path) -> AppTest:
    at = goto_page(AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), "信号")
    assert not at.exception, at.exception
    return at


def _symbols(at: AppTest) -> list[str]:
    value = at.get("dataframe")[0].value
    return getattr(value, "data", value)["symbol"].tolist()


def _head(at: AppTest) -> str:
    [found] = [b for e in at.main.get("html") if (b := e.proto.body).startswith('<div class="qd-list-head')]
    return found


def test_only_a_full_scan_is_shown_as_a_full_scan(tmp_path):
    _only_full(tmp_path)
    at = _open(tmp_path)
    assert _symbols(at) == list(FULL_ROWS) and "全量 3,010 只" in _head(at)


def test_only_a_trial_run_is_labelled_as_a_trial(tmp_path):
    _only_trial(tmp_path)
    at = _open(tmp_path)
    assert _symbols(at) == list(TRIAL_ROWS) and "试跑 3 只" in _head(at)


def test_a_full_scan_wins_when_the_same_day_also_has_a_trial(tmp_path):
    _both(tmp_path)
    at = _open(tmp_path)
    assert _symbols(at) == list(FULL_ROWS), "同一天既有全量又有试跑，面板显示的却是试跑那份"
    assert "全量 3,010 只" in _head(at) and "试跑" not in _head(at)


def test_an_old_product_without_meta_says_unknown_instead_of_guessing(tmp_path):
    _legacy(tmp_path)
    at = _open(tmp_path)
    head = _head(at)
    assert _symbols(at) == list(FULL_ROWS), "老产物照常显示表格"
    assert "范围未知" in head
    assert "全量" in head and "试跑" in head, f"tooltip 没解释未知在哪儿: {head}"


def test_the_list_carries_the_scan_date_without_the_trial_suffix(tmp_path):
    _only_trial(tmp_path)
    head = _head(_open(tmp_path))
    assert DAY in head and "_limit3" not in head


def test_a_corrupt_meta_is_reported_as_broken_not_as_an_old_product(tmp_path):
    _only_full(tmp_path)
    scan_meta.meta_path(tmp_path / "output" / "scan" / f"{DAY}.csv").write_text(
        "{不是 json", encoding="utf-8")
    at = _open(tmp_path)
    assert any("损坏" in w.value for w in at.warning), \
        f"坏 meta 应有 st.warning 说明是文件坏了: {[w.value for w in at.warning]}"
    assert _symbols(at) == list(FULL_ROWS), "坏 meta 不该把清单一起藏掉"


@pytest.mark.parametrize("label,setup", STATES, ids=[n for n, _ in STATES])
def test_the_signals_page_renders_in_every_scope_state(tmp_path, label, setup):
    setup(tmp_path)
    at = _open(tmp_path)
    assert not at.error, f"扫描范围状态“{label}”不该报错: {[e.value for e in at.error]}"
