import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from quant.data import symbols
from quant.data import baostock_provider as bp
from quant.runner import failure, progress
from tests.fake_baostock import CALENDAR, KLINES, LOGIN, LOGOUT, PAGE, SNAPSHOT, FakeBaostock

ROOT = Path(__file__).resolve().parent.parent
START, END = date(2026, 8, 3), date(2026, 8, 28)


@pytest.fixture
def source(monkeypatch):
    servers = []

    def start(**options):
        server = FakeBaostock(**options)
        servers.append(server)
        monkeypatch.setattr(bp.bs_constants, "BAOSTOCK_SERVER_IP", "127.0.0.1")
        monkeypatch.setattr(bp.bs_constants, "BAOSTOCK_SERVER_PORT", server.port)
        return server

    monkeypatch.setattr(bp, "LOGIN_QUIET_S", 0.3)
    monkeypatch.setattr(bp, "QUERY_QUIET_S", 0.3)
    monkeypatch.setattr(bp, "RECONNECT_WAITS_S", (0.0, 0.0))
    yield start
    for server in servers:
        server.__exit__()


def _bars(provider):
    return provider.get_daily_bars("600519", START, END)


def test_a_healthy_source_logs_in_once_and_says_so_first(source, capsys):
    server = source()
    with bp.BaostockProvider() as p:
        assert len(_bars(p)) == 20
    assert server.count(LOGIN) == 1 and server.count(LOGOUT) == 1
    assert capsys.readouterr().out.splitlines()[0] == "正在连接数据源…"


@pytest.mark.parametrize("fault", ["silent", "close", "half"])
def test_login_that_never_completes_gives_up(source, fault):
    server = source(faults={LOGIN: fault})
    t0 = time.monotonic()
    with pytest.raises(bp.SourceUnavailable):
        bp.BaostockProvider().__enter__()
    assert server.count(LOGIN) == 3
    assert time.monotonic() - t0 < 5


def test_nobody_listening_gives_up(source):
    source().__exit__()
    with pytest.raises(bp.SourceUnavailable):
        bp.BaostockProvider().__enter__()


@pytest.mark.parametrize("fault", ["silent", "close", "half"])
def test_a_broken_query_is_asked_again_on_a_fresh_login(source, fault):
    server = source(faults={KLINES: [fault]})
    with bp.BaostockProvider() as p:
        df = _bars(p)
    assert len(df) == 20 and df.index.is_unique
    assert server.count(LOGIN) == 2 and server.count(KLINES) == 2


def test_a_query_that_never_answers_gives_up_and_does_not_wait_on_logout(source):
    server = source(faults={KLINES: "silent"})
    with pytest.raises(bp.SourceUnavailable), bp.BaostockProvider() as p:
        _bars(p)
    assert server.count(KLINES) == 3
    assert server.count(LOGOUT) == 0


def test_after_giving_up_later_requests_are_tried_only_once_until_one_succeeds(source):
    server = source(faults={KLINES: ["silent"] * 4})
    with bp.BaostockProvider() as p:
        with pytest.raises(bp.SourceUnavailable):
            _bars(p)
        with pytest.raises(bp.SourceUnavailable):
            _bars(p)
        assert server.count(KLINES) == 4
        assert len(_bars(p)) == 20
        server.faults[KLINES] = ["silent"]
        assert len(_bars(p)) == 20, "恢复之后又该照常重试"


def test_a_slow_answer_that_keeps_coming_is_not_cut_off(source):
    server = source(faults={KLINES: "trickle"}, trickle_s=0.1)
    t0 = time.monotonic()
    with bp.BaostockProvider() as p:
        assert len(_bars(p)) == 20
    assert time.monotonic() - t0 > bp.QUERY_QUIET_S * 2, "没慢过时限，这条测试就没在测它"
    assert server.count(LOGIN) == 1


def test_a_second_page_that_never_comes_is_not_taken_as_the_end(source):
    server = source(faults={KLINES: [None, "silent"]})
    with bp.BaostockProvider() as p:
        df = p.get_daily_bars("600519", date(2016, 1, 1), END)
    assert len(df) > PAGE, "只拿到第一页，却当成全部历史交了出去"
    assert server.count(LOGIN) == 2


def test_the_snapshot_times_out_without_retrying_here(source, monkeypatch):
    monkeypatch.setattr(bp, "BULK_QUIET_S", 0.3)
    server = source(faults={SNAPSHOT: "silent"})
    with bp.BaostockProvider() as p:
        with pytest.raises(bp.BaostockError) as e:
            p.get_market_snapshot(END)
    assert e.value.is_session_error, "补数脚本靠这个判断要不要重新登录"
    assert server.count(SNAPSHOT) == 1


def _run_script(tmp_path, server, script: str, *argv: str) -> tuple[int, str]:
    """换掉服务器地址与等待时间，其余照命令行真跑一遍。"""
    launcher = tmp_path / "launch.py"
    launcher.write_text(
        "import runpy, sys\n"
        f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
        "from quant.data import baostock_provider as bp\n"
        "bp.bs_constants.BAOSTOCK_SERVER_IP = '127.0.0.1'\n"
        f"bp.bs_constants.BAOSTOCK_SERVER_PORT = {server.port}\n"
        "bp.LOGIN_QUIET_S = bp.QUERY_QUIET_S = bp.BULK_QUIET_S = 0.3\n"
        "bp.RECONNECT_WAITS_S = (0.0, 0.0)\n"
        f"sys.argv = {[script, *argv]!r}\n"
        f"runpy.run_path({str(ROOT / 'scripts' / script)!r}, run_name='__main__')\n",
        encoding="utf-8")
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "settings.yaml").write_text(
        (ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    done = subprocess.run([sys.executable, "-u", str(launcher)], cwd=tmp_path, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    return done.returncode, done.stdout


def _seed_listing(tmp_path, n: int = 60) -> None:
    symbols.save_symbols(pd.DataFrame({"symbol": [f"{600000 + i}" for i in range(n)],
                                       "name": [f"示例{i}" for i in range(n)]}),
                         date.today(), tmp_path / "data" / "symbols.parquet")


@pytest.mark.parametrize("script", ["run_market_scan.py", "run_daily_signal.py",
                                    "run_backtest.py", "run_market_breadth.py"])
def test_every_script_ends_with_one_chinese_sentence_when_login_hangs(tmp_path, source, script):
    code, log = _run_script(tmp_path, source(faults={LOGIN: "silent"}), script)
    assert code == 1, log
    assert "正在连接数据源…" in log.splitlines()[:2]
    assert failure.diagnose(log, code) == failure.Failure(failure.SOURCE_DOWN)


def test_the_scan_stops_early_when_the_source_dies_halfway(tmp_path, source):
    _seed_listing(tmp_path)
    server = source(faults={KLINES: [None] * 30 + ["silent"] * 50})
    code, log = _run_script(tmp_path, server, "run_market_scan.py")
    assert code == 1, log
    assert server.count(KLINES) == 34, "第 31 只试三遍、第 32 只试一遍，就该停了"
    assert progress.parse_market_scan(log).current == 25
    found = failure.diagnose(log, code)
    assert found.recognised and "提前停下" in found.text and failure.SOURCE_DOWN in found.text
    assert not list(tmp_path.rglob("output/scan/*.csv"))


def test_the_calendar_hanging_is_survivable(tmp_path, source):
    _seed_listing(tmp_path, n=30)
    code, log = _run_script(tmp_path, source(faults={CALENDAR: ["silent"]}), "run_market_scan.py")
    assert code == 0, log
    assert "与数据源的连接中断" in log and "已保存: " in log
