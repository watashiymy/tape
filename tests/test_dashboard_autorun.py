import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant import market
from quant.market.store import MarketStore
from quant.runner import autorun, process
from quant.market.breadth import COLUMNS
from tests.conftest import copy_app, goto_page, sits_on_the_right
from tests.test_dashboard_console import CONSOLE, _card_titles

NOW = datetime(2026, 9, 18, 10, 0)  # 周五
KEY = "autorun_switch"


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(market, "now", lambda: NOW)
    days = [date(2026, 8, 1) + timedelta(days=i) for i in range(90)]
    MarketStore(tmp_path / "data" / "market").save_calendar(days, [d for d in days if d.weekday() < 5])
    return tmp_path


def _open(root: Path) -> AppTest:
    at = goto_page(AppTest.from_file(str(copy_app(root)), default_timeout=30).run(), CONSOLE)
    assert not at.exception
    return at


def _text(at: AppTest) -> str:
    return "\n".join(b for e in at.get("html") if not (b := e.proto.body).lstrip().startswith("<style>"))


def _on(root: Path, since: datetime = NOW) -> None:
    autorun.enable(root)
    (root / autorun.STATE_DIR / "switch.json").write_text(f'{{"on_since": "{since.isoformat()}"}}')


def _record(root: Path, status: str = process.SUCCESS, *, day: str = "2026-09-17",
            started: str = "2026-09-17T18:30:02", **over) -> None:
    run = autorun.Run(**dict(day=day, started_at=started, status=status, pid=os.getpid(),
                             finished_at="" if status == process.RUNNING else "2026-09-17T18:52:40") | over)
    autorun.save_record(root, datetime.fromisoformat(started), run)


def test_nothing_is_drawn_where_it_cannot_work(root):
    text = _text(_open(root))
    assert "收盘后自动跑" not in text and "每日流水线" in text


def test_it_is_off_by_default_and_says_what_turning_it_on_installs(root, fake_launchd):
    at = _open(root)
    assert at.toggle(KEY).value is False
    assert "装一个后台定时项" in _text(at) and "18:30" in _text(at)
    assert not autorun.plist_path().exists(), "没有点开关就不许装"
    assert sits_on_the_right(at, KEY)
    assert [t for t in _card_titles(at) if "收盘后自动跑" in t]


def test_the_switch_installs_and_removes(root, fake_launchd):
    at = _open(root)
    at.toggle(KEY).set_value(True).run()
    assert not at.exception and at.toggle(KEY).value is True
    assert autorun.plist_path().exists()
    assert "9 月 18 日 18:30，依次跑信号跟踪、全市场扫描和收盘数据" in _text(at) and "还没有自动跑过" in _text(at)
    at.toggle(KEY).set_value(False).run()
    assert at.toggle(KEY).value is False and not autorun.plist_path().exists()


def test_a_refused_switch_flips_back_and_says_where_to_look(root, fake_launchd):
    (fake_launchd / "refuse").touch()
    at = _open(root)
    at.toggle(KEY).set_value(True).run()
    assert at.toggle(KEY).value is False
    assert "没能打开" in at.error[0].value and "登录项" in at.error[0].value
    at.run()
    assert not at.error, "报错只说一次"


def test_a_deleted_plist_is_noticed(root, fake_launchd):
    _on(root)
    autorun.plist_path().unlink()
    at = _open(root)
    assert at.toggle(KEY).value is False and "后台定时项被删掉了" in _text(at)


@pytest.mark.parametrize("record, expected", [
    ({}, "9 月 17 日 18:52 跑完，没有要提醒的事"),
    ({"breached": 1, "sells": 2}, "9 月 17 日 18:52 跑完，1 只持仓跌破计划止损价，2 条卖出信号"),
    ({"day": "2026-09-16"}, "9 月 17 日 18:52 补跑了 9 月 16 日的，没有要提醒的事"),
    ({"status": process.STOPPED}, "9 月 17 日 18:52 被手动停止"),
    ({"status": process.RUNNING}, "上次自动跑中途断了"),
    ({"status": process.FAILED, "failures": (autorun.Failure("market_scan", "连不上数据源。"),)},
     "全市场扫描没跑成：连不上数据源。"),
])
def test_the_last_run_is_told_in_one_line(root, fake_launchd, record, expected):
    _on(root)
    _record(root, **record)
    assert expected in _text(_open(root))


def test_a_run_that_is_still_going_is_not_called_cut_off(root, fake_launchd, chain_elsewhere):
    _on(root)
    _record(root, status=process.RUNNING)
    chain_elsewhere(root / "output" / "runs", pid=os.getpid())
    text = _text(_open(root))
    assert "正在跑，9 月 17 日 18:30 开始的" in text and "中途断了" not in text


def test_a_day_that_was_never_run_is_pointed_out_until_it_has_results(root, fake_launchd):
    _on(root, since=NOW - timedelta(days=3))
    text = _text(_open(root))
    assert "9 月 17 日 18:30 没有自动跑" in text and "点右上角的「更新」补上" in text
    for folder in ("signals", "scan"):
        (root / "output" / folder).mkdir(parents=True)
        (root / "output" / folder / "2026-09-17.csv").write_text(
            "date,symbol,name,strategy,action,close,pct_chg,amount,amount_ratio_20d\n")
    assert "18:30 没有自动跑" in _text(_open(root)), "收盘数据还没补到那天"
    data = MarketStore(root / "data" / "market")
    window = [d for d in sorted(data.load_calendar().trading) if d <= date(2026, 9, 17)]
    data.save_breadth(pd.DataFrame([dict.fromkeys(COLUMNS, 0) | {"date": d} for d in window]))
    data.daily_dir.mkdir(parents=True)
    for d in window:
        data.snapshot_path(d).touch()
    assert "18:30 没有自动跑" not in _text(_open(root))
