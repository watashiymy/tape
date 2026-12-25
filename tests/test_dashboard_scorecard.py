import json
import os
import re
import sys
import time
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant.signal import outcome
from tests.conftest import copy_app, goto_page
from tests.test_guide import IMPLEMENTATION_TOKENS, guide
from tests.test_signal_outcome import BUY, SELL, SIGNAL, DAYS, _scan, _write

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def root(tmp_path) -> Path:
    config = tmp_path / "config" / "settings.yaml"
    config.parent.mkdir()
    config.write_bytes((ROOT / "config" / "settings.yaml").read_bytes())
    return tmp_path


def _prices(root, symbol, **kwargs):
    _write(root / "data" / "cache", symbol, **kwargs)


def _signals(root, *rows, **kwargs):
    _scan(root / "output" / "scan", *rows, **kwargs)


def _age(root, seconds=60):
    for path in (*(root / "output" / "scan").glob("*"), *(root / "data" / "cache").glob("*")):
        os.utime(path, (time.time() - seconds,) * 2)


def _result(root) -> Path:
    return root / "output" / "scorecard.json"


def _open(root, view: str = "score") -> AppTest:
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    at.query_params["view"] = view
    at = goto_page(at, "信号")
    assert not at.exception, at.exception
    return at


def _finish(root, at) -> AppTest:
    task = sys.modules["scorecard_ui"]._TASKS.get(_result(root))
    if task is not None:
        task.thread.join(30)
    at.run()
    assert not at.exception, at.exception
    return at


def _ready(root) -> AppTest:
    _age(root)
    return _finish(root, _open(root))


def _metrics(at) -> dict[str, str]:
    html = "".join(e.proto.body for e in at.get("html"))
    return dict(re.findall(r'qd-metric-label">(.*?)</div><div class="qd-metric-value"[^>]*>(.*?)</div>', html))


def _text(at) -> str:
    html = [e.proto.body for e in at.get("html") if '<div class="qd-notice' in e.proto.body]
    return "\n".join([*html, *(c.value for c in at.caption)])


def _two_strategies(root):
    _prices(root, "600519", changes={SELL: {"close": 12.0}})
    _prices(root, "600036", changes={SELL: {"close": 9.0}})
    _prices(root, "000333", changes={BUY: {"open": 11.0}})
    _signals(root, ("600519", "donchian"), ("600519", "ma_cross"), ("600036", "ma_cross"),
             ("000333", "ma_cross"))


def test_the_page_shows_signals_against_the_market(root):
    _two_strategies(root)
    at = _ready(root)
    assert _metrics(at) == {"信号平均": "+5.00%", "同期对照": "+5.00%", "跑赢对照": "50%",
                            "统计条数": "2"}
    assert "差不多" in _text(at) and "样本还少" in _text(at)
    assert "qd-notice-plain" in _text(at), "这是结论，不是提醒，圆点不用警告色"
    assert "没算进来 1 条：1 条次日开盘接近涨停、买不进。" in _text(at)


def test_switching_the_strategy_changes_the_numbers(root):
    _two_strategies(root)
    at = _ready(root)
    radio = at.radio(key="scorecard_strategy")
    assert radio.options == ["全部", "唐奇安通道突破", "双均线交叉"]
    radio.set_value("donchian").run()
    assert _metrics(at)["信号平均"] == "+20.00%"
    assert "比对照高 15.00 个百分点" in _text(at)


def test_a_strategy_that_disappears_falls_back_to_all(root):
    _two_strategies(root)
    at = _ready(root)
    at.radio(key="scorecard_strategy").set_value("donchian").run()
    _signals(root, ("600519", "tsmom"), ("600036", "ma_cross"))
    _age(root, 50)
    at.run()
    at = _finish(root, at)
    assert at.radio(key="scorecard_strategy").value == outcome.ALL


def test_a_saved_result_is_shown_without_reading_prices_again(root, monkeypatch):
    _two_strategies(root)
    _ready(root)

    def fail(*_args):
        raise AssertionError("行情没变也重算了")
    monkeypatch.setattr(outcome, "build", fail)
    assert _metrics(_open(root))["统计条数"] == "2"


def test_newer_prices_are_recounted_while_the_old_numbers_stay(root, monkeypatch):
    _two_strategies(root)
    _ready(root)
    _prices(root, "600519", changes={SELL: {"close": 15.0}})
    at = _open(root)
    assert _metrics(at)["信号平均"] == "+5.00%"
    assert "行情正在更新" in _text(at)
    _age(root, 40)
    at = _finish(root, at.run())
    assert _metrics(at)["信号平均"] == "+20.00%"
    assert "正在" not in _text(at)


def test_a_failure_is_told_once_and_not_retried_until_something_changes(root, monkeypatch):
    _two_strategies(root)
    calls = []

    def fail(*_args):
        calls.append(1)
        raise OSError("disk full")
    monkeypatch.setattr(outcome, "build", fail)
    at = _ready(root)
    at.run()
    assert "这次没统计出来（OSError: disk full）" in _text(at)
    assert len(calls) == 1


def test_counting_starts_while_another_list_is_on_screen(root):
    _two_strategies(root)
    _age(root)
    at = _finish(root, _open(root, view="scan"))
    assert _metrics(at) == {}, "这时看的是扫描清单"
    assert outcome.load(_result(root)), "打开这一页就该在后台算上，点到成绩单时不用等"
    assert _metrics(_open(root))["统计条数"] == "2"


def test_no_scan_yet(root):
    at = _open(root)
    assert "还没有可以统计的信号" in _text(at)
    assert not _result(root).exists()


def test_signals_still_waiting(root):
    _prices(root, "600519", upto=SIGNAL + 5)
    _signals(root, ("600519", "donchian"))
    at = _ready(root)
    assert "还没有一条能算出涨跌" in _text(at)
    assert "1 条还没满 20 个交易日" in _text(at)
    assert _metrics(at) == {}


def test_signals_without_prices(root):
    _signals(root, ("600519", "donchian"))
    at = _ready(root)
    assert "跑一次「全市场扫描」就会补上" in _text(at)
    assert _metrics(at) == {}


def test_a_broken_scan_file_is_named(root):
    _two_strategies(root)
    name = f"{DAYS[SIGNAL - 1].date()}.csv"
    (root / "output" / "scan" / name).write_text("", encoding="utf-8")
    assert name in _text(_ready(root))


def test_broken_settings_do_not_break_the_page(root):
    _two_strategies(root)
    at = _open(root)
    (root / "config" / "settings.yaml").write_text("scan: [", encoding="utf-8")
    at.run()
    assert "读不到设置" in _text(at)


def test_enough_scan_days_drops_the_small_sample_warning():
    import scorecard_ui
    base = dict(first_day="2026-01-05", last_day="2026-06-05", mean_return=0.02, mean_market=0.01,
                beat_rate=0.5, pending=0, limit_up=0, suspended=0, missing=0)
    few = outcome.Score(counted=5000, scan_days=scorecard_ui.FEW_SCAN_DAYS - 1, **base)
    enough = outcome.Score(counted=5000, scan_days=scorecard_ui.FEW_SCAN_DAYS, **base)
    assert "样本还少" in scorecard_ui._verdict(few)
    assert "样本还少" not in scorecard_ui._verdict(enough)


def test_the_result_lives_in_an_ignored_folder():
    assert "output/" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("token", IMPLEMENTATION_TOKENS)
def test_scorecard_copy_has_no_implementation_details(token):
    copy = {n: json.dumps(getattr(guide, n), ensure_ascii=False)
            for n in dir(guide) if n.startswith("SCORE_")}
    assert copy
    assert {n for n, text in copy.items() if re.search(token, text)} == set()
