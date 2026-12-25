"""「更新」依次跑的那一串：真的起进程，任务脚本换成假的，不联网。"""
import os
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from quant import market
from quant.market.breadth import COLUMNS
from quant.market.session import last_closed_day
from quant.market.store import MarketStore
from quant.runner import autorun, process

REPO = Path(__file__).resolve().parent.parent
SLEEP = [sys.executable, "-c", "import time; time.sleep(30)"]

SIGNALS = """
import sys
from pathlib import Path
out = Path("output/signals")
out.mkdir(parents=True, exist_ok=True)
(out / (sys.argv[sys.argv.index("--date") + 1] + ".csv")).write_text("date,symbol,strategy,action,close\\n")
"""
# 等到 go 出现才往下走，测试就能停在这一件上看。
SCAN = """
import sys, time
from pathlib import Path
print("scanning", flush=True)
while not Path("go").exists():
    time.sleep(0.02)
out = Path("output/scan")
out.mkdir(parents=True, exist_ok=True)
(out / (sys.argv[sys.argv.index("--date") + 1] + ".csv")).write_text("symbol\\n")
"""
CLOSES = """
import shutil
from pathlib import Path
shutil.copytree("published", "data/market", dirs_exist_ok=True)
"""


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    # 起的是另一个进程，那边看到的是真的钟。
    monkeypatch.setattr(market, "now", datetime.now)
    shutil.copytree(REPO / "src", tmp_path / "src", ignore=shutil.ignore_patterns("__pycache__"))
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(REPO / "scripts" / "run_after_close.py", scripts)
    for name, text in (("daily_signal", SIGNALS), ("market_scan", SCAN), ("market_breadth", CLOSES)):
        (scripts / f"run_{name}.py").write_text(text, encoding="utf-8")
    today = date.today()
    days = [today + timedelta(days=i) for i in range(-20, 10)]
    trading = [d for d in days if d.weekday() < 5]
    data = MarketStore(tmp_path / "data" / "market")
    data.save_calendar(days, trading)
    out = MarketStore(tmp_path / "published")
    out.daily_dir.mkdir(parents=True)
    done = [d for d in trading if d <= today]
    for d in done:
        out.snapshot_path(d).touch()
    out.save_breadth(pd.DataFrame({c: done if c == "date" else 0.0 for c in COLUMNS}))
    yield tmp_path
    (tmp_path / "go").touch()
    autorun.stop_now(tmp_path)


def _runs(root: Path) -> Path:
    return root / "output" / "runs"


def _until(check, what: str, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if got := check():
            return got
        time.sleep(0.01)
    raise AssertionError(f"等不到{what}")


def _scanning(root: Path) -> process.RunState:
    def running():
        state = process.read_state("market_scan", _runs(root))
        return state if state and state.status == process.RUNNING and process.read_log(state) else None
    return _until(running, "扫描开始")


def _over(root: Path) -> None:
    _until(lambda: process.running_chain(_runs(root)) is None, "这一串结束")


def test_one_click_runs_all_three_and_nothing_else_can_start_meanwhile(root):
    autorun.start_now(root)
    chain = process.running_chain(_runs(root))
    assert chain is not None, "返回的时候就该认得出来，不然按钮会闪一下"
    assert os.getsid(chain.pid) == chain.pid, "不在自己的会话里的话，面板一关它就跟着没了"
    _scanning(root)
    assert process.running_chain(_runs(root)) == process.Chain(chain.pid, "market_scan", 2, 3)
    (root / "go").touch()
    seen = []
    while process.running_chain(_runs(root)) is not None:
        busy = process.any_running(_runs(root))
        seen.append(busy or process.running_chain(_runs(root)) is None)
        time.sleep(0.001)
    assert seen and all(seen), "两件之间也不能让别的任务钻进来"
    day = last_closed_day(datetime.now(), MarketStore(root / "data" / "market").load_calendar(),
                          market.BREADTH_READY)
    now = autorun.standing(root, datetime.now())
    assert now.todo == () and now.day == day
    record = autorun.load_record(root, autorun.MANUAL)
    assert record.run.status == process.SUCCESS and record.manual and not record.interrupted
    assert not (root / autorun.STATE_DIR / autorun.LAST).exists()


def test_nothing_starts_between_two_jobs(tmp_path, chain_elsewhere):
    runs = _runs(tmp_path)
    turn = chain_elsewhere(runs, "market_scan")
    assert process.any_running(runs) == "market_scan", "这时一个任务的状态文件都没有"
    with pytest.raises(RuntimeError, match="market_scan"):
        process.start("backtest", SLEEP, runs)
    turn.close()
    assert process.any_running(runs) is None


def test_a_second_click_does_not_start_a_second_one(root, monkeypatch):
    autorun.start_now(root)
    first = process.running_chain(_runs(root))
    monkeypatch.setattr(process, "spawn", lambda *_, **__: pytest.fail("又起了一个"))
    autorun.start_now(root)
    assert process.running_chain(_runs(root)).pid == first.pid


def test_stopping_ends_the_job_and_the_ones_after_it(root):
    autorun.start_now(root)
    job = _scanning(root)
    chain = process.running_chain(_runs(root))
    autorun.stop_now(root)
    assert process.any_running(_runs(root)) is None
    assert not process.is_alive(job.pid)
    assert process.read_state("market_scan", _runs(root)).status == process.STOPPED
    assert process.read_state("market_breadth", _runs(root)) is None
    record = autorun.load_record(root, autorun.MANUAL)
    assert record.run.pid == chain.pid and record.run.status == process.STOPPED and record.run.finished_at
    autorun.stop_now(root)


def test_stopping_while_it_waits_leaves_the_other_job_alone(root):
    other = process.start("backtest", SLEEP, _runs(root))
    try:
        autorun.start_now(root)
        assert process.any_running(_runs(root)) == "backtest"
        autorun.stop_now(root)
        assert process.running_chain(_runs(root)) is None
        assert process.read_state("backtest", _runs(root)).status == process.RUNNING
    finally:
        process.stop(other, _runs(root))
    assert process.read_state("daily_signal", _runs(root)) is None


def test_a_dead_run_is_told_from_a_running_one(root):
    autorun.start_now(root)
    _scanning(root)
    assert not autorun.load_record(root, autorun.MANUAL).interrupted
    os.kill(process.running_chain(_runs(root)).pid, 9)
    _over(root)
    assert autorun.load_record(root, autorun.MANUAL).interrupted
    assert process.any_running(_runs(root)) == "market_scan", "那一件还在跑，只是后面的没人接着跑了"
    process.stop(process.read_state("market_scan", _runs(root)), _runs(root))


def test_another_run_does_not_make_a_dead_one_look_alive(tmp_path, chain_elsewhere):
    dead = autorun.Run(day="2026-09-18", started_at="2026-09-18T18:30:00", status=process.RUNNING, pid=1)
    autorun.save_record(tmp_path, datetime(2026, 9, 18, 18, 30), dead)
    chain_elsewhere(_runs(tmp_path))
    assert autorun.load_record(tmp_path).interrupted


def test_a_script_that_cannot_start_says_why(root):
    autorun.script_path(root).write_text("import no_such_package_here", encoding="utf-8")
    with pytest.raises(RuntimeError, match="缺少运行组件 no_such_package_here"):
        autorun.start_now(root)
    assert process.any_running(_runs(root)) is None


def test_nothing_to_do_is_not_an_error(root):
    (root / "go").touch()
    autorun.start_now(root)
    _over(root)
    autorun.start_now(root)
    _over(root)
    assert autorun.load_record(root, autorun.MANUAL).run.status == process.SUCCESS
