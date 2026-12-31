import dataclasses
import gc
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from quant.runner import process
from quant.runner.process import RunState

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BACKTEST_LOG = (FIXTURES / "backtest_sample.log").read_text(encoding="utf-8")
# 只跑完第一个策略的日志：最后一行就是“报告目录:”，不能拿它当整轮完成的标记。
BACKTEST_HALF = BACKTEST_LOG.split("\n\n===== donchian")[0] + "\n"
PY = sys.executable
SLEEP = [PY, "-c", "import time; time.sleep(30)"]
ECHO = [PY, "-c", "print('hi')"]
FAIL3 = [PY, "-c", "import sys; sys.exit(3)"]

SPAWNER = [PY, "-c", (
    "import subprocess, sys, time\n"
    "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "print('child', p.pid, flush=True)\n"
    "time.sleep(60)\n"
)]
IGNORES_TERM = [PY, "-c", (
    "import signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('ready', flush=True)\n"
    "time.sleep(60)\n"
)]
# 收尾故意拖 0.3 秒：没有真的等宽限期的话，cleanup-done 写不出来。
CLEANS_UP_ON_TERM = [PY, "-c", (
    "import signal, sys, time\n"
    "def bye(*_):\n"
    "    time.sleep(0.3)\n"
    "    print('cleanup-done', flush=True)\n"
    "    sys.exit(0)\n"
    "signal.signal(signal.SIGTERM, bye)\n"
    "print('ready', flush=True)\n"
    "time.sleep(60)\n"
)]


@pytest.fixture
def runs(tmp_path):
    d = tmp_path / "runs"
    yield d
    for f in sorted(d.glob("*.json")) if d.exists() else []:
        try:
            pid = json.loads(f.read_text(encoding="utf-8")).get("pid")
        except json.JSONDecodeError:
            continue
        # 有的用例把自己的 PID 写进状态文件，照着 killpg 会把 pytest 连同终端一起杀掉。
        if not isinstance(pid, int) or pid == os.getpid():
            continue
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def wait_until(fn, timeout=15.0, what="条件"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = fn()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError(f"等待{what}超时（{timeout}s）")


def wait_done(job, runs_dir, timeout=15.0):
    return wait_until(
        lambda: (lambda s: s if s and s.status != "running" else None)(
            process.read_state(job, runs_dir)),
        timeout, what=f"{job} 结束")


def wait_log(state, marker, timeout=10.0):
    return wait_until(lambda: marker in Path(state.log_path).read_text(encoding="utf-8"),
                      timeout, what=f"日志出现 {marker!r}")


def write_state(runs_dir: Path, job: str, **over) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "logs").mkdir(exist_ok=True)
    log = runs_dir / "logs" / f"{job}_fake.log"
    log.write_text(over.pop("log_text", ""), encoding="utf-8")
    doc = {"script": job, "run_id": f"{job}_fake", "pid": 999999,
           "argv": ["/bin/echo", "x"], "log_path": str(log),
           "started_at": "2026-08-25T10:00:00", "status": "running",
           "exit_code": None, "finished_at": None}
    doc.update(over)
    p = runs_dir / f"{job}.json"
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return p


def dead_pid() -> int:
    p = subprocess.Popen([PY, "-c", "pass"])
    p.wait()
    return p.pid


def test_start_writes_running_state_and_log(runs):
    st = process.start("echo_job", ECHO, runs)
    assert isinstance(st, RunState)
    assert st.status == "running" and st.pid > 0
    assert st.script == "echo_job" and st.argv == ECHO
    assert st.exit_code is None and st.finished_at is None
    assert (runs / "echo_job.json").exists()
    assert Path(st.log_path).exists() and st.run_id in st.log_path


def test_success_exit_zero(runs):
    st = process.start("echo_job", ECHO, runs)
    done = wait_done("echo_job", runs)
    assert done.status == "success" and done.exit_code == 0
    assert done.finished_at
    assert "hi" in Path(st.log_path).read_text(encoding="utf-8")


def test_exit_code_survives_popen_being_garbage_collected(runs):
    st = process.start("loud_fail_job", [PY, "-c",
                                         "import sys; print('bye', flush=True); sys.exit(3)"], runs)
    wait_log(st, "bye")
    # 等子进程真的退出，再触发 subprocess 的内部收尸（平时由下一次创建 Popen 触发）：
    # Popen 的引用没留住的话，退出码会在这一步丢掉。
    time.sleep(0.3)
    gc.collect()
    subprocess._cleanup()
    done = wait_done("loud_fail_job", runs)
    assert (done.status, done.exit_code) == ("failed", 3)


def test_exit_code_3_is_failed(runs):
    process.start("fail_job", FAIL3, runs)
    done = wait_done("fail_job", runs)
    assert done.status == "failed" and done.exit_code == 3


def test_stderr_goes_to_the_same_log(runs):
    process.start("err_job", [PY, "-c", "import sys; print('boom', file=sys.stderr)"], runs)
    done = wait_done("err_job", runs)
    assert "boom" in Path(done.log_path).read_text(encoding="utf-8")


def test_finished_state_is_persisted_not_recomputed(runs):
    process.start("fail_job", FAIL3, runs)
    wait_done("fail_job", runs)
    doc = json.loads((runs / "fail_job.json").read_text(encoding="utf-8"))
    assert doc["status"] == "failed" and doc["exit_code"] == 3


def test_read_state_missing_returns_none(runs):
    assert process.read_state("never_ran", runs) is None


def test_no_tmp_files_left_behind(runs):
    process.start("echo_job", ECHO, runs)
    wait_done("echo_job", runs)
    assert list(runs.glob("*.tmp")) == []


def test_state_file_is_replaced_atomically_not_overwritten_in_place(runs):
    process.start("echo_job", ECHO, runs)
    p = runs / "echo_job.json"
    first_inode = p.stat().st_ino
    wait_done("echo_job", runs)
    assert p.stat().st_ino != first_inode, "同一个 inode 被就地改写 = 非原子写"
    assert json.loads(p.read_text(encoding="utf-8"))["status"] == "success"


def test_corrupt_state_file_fails_loudly(runs):
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "market_scan.json").write_text(
        '{"script": "market_scan", "run_id": "x", "pid": 123', encoding="utf-8")
    with pytest.raises(RuntimeError) as e:
        process.read_state("market_scan", runs)
    assert "market_scan.json" in str(e.value)
    with pytest.raises(RuntimeError):
        process.any_running(runs)
    (runs / "backtest.json").write_text('{"script": "backtest"}', encoding="utf-8")
    with pytest.raises(RuntimeError):
        process.read_state("backtest", runs)


def test_log_path_is_absolute_so_it_survives_a_cwd_change(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    st = process.start("echo_job", ECHO, Path("runs"))
    assert Path(st.log_path).is_absolute(), st.log_path
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    done = wait_done("echo_job", tmp_path / "runs")
    assert Path(done.log_path).is_absolute()
    assert "hi" in Path(done.log_path).read_text(encoding="utf-8")
    assert done.status == "success"


def test_is_alive_true_for_self_false_for_dead():
    assert process.is_alive(os.getpid()) is True
    assert process.is_alive(dead_pid()) is False


def test_probe_checks_exit_even_before_the_parent_reaps_the_process(monkeypatch):
    # 用管道模拟 Linux 的 pidfd，两种状态都不需要真的留下僵尸进程。
    reader, writer = os.pipe()
    try:
        monkeypatch.setattr(os, "pidfd_open", lambda pid: os.dup(reader), raising=False)
        assert process.is_alive(os.getpid())
        os.write(writer, b"x")
        assert not process.is_alive(os.getpid())
    finally:
        os.close(reader)
        os.close(writer)


def test_probe_keeps_kill_result_when_pidfd_is_unavailable(monkeypatch):
    def unsupported(pid):
        raise OSError("pidfd unavailable")

    monkeypatch.setattr(os, "pidfd_open", unsupported, raising=False)
    assert process.is_alive(os.getpid())


def test_stop_waits_for_chain_pid_to_be_written(runs, monkeypatch):
    chain = process.Chain(123, "daily_signal", 1, 3)
    reads = iter((process.Chain(0, process.CHAIN, 0, 0), chain, None))
    signals = []
    monkeypatch.setattr(process, "running_chain", lambda _: next(reads))
    monkeypatch.setattr(process, "_read_chain", lambda _: chain)
    monkeypatch.setattr(os, "kill", lambda pid, sig: signals.append((pid, sig)))
    assert process.end_chain(runs) == chain
    assert signals == [(chain.pid, signal.SIGTERM)]


def test_monitor_leaves_an_exited_job_for_its_chain_to_reap(runs, monkeypatch):
    write_state(runs, "market_scan", pid=dead_pid())
    chain = process.Chain(123, "market_scan", 2, 3)
    monkeypatch.setattr(process, "running_chain", lambda _: chain)
    assert process.read_state("market_scan", runs).status == process.RUNNING
    chain = None
    assert process.read_state("market_scan", runs).status == process.FAILED


def test_stop_terminates_process(runs):
    st = process.start("sleep_job", SLEEP, runs)
    t0 = time.monotonic()
    stopped = process.stop(st, runs)
    assert stopped.status == "stopped"
    assert time.monotonic() - t0 < 10, "SIGTERM 就该秒退，不该等到 SIGKILL 宽限期"
    wait_until(lambda: not process.is_alive(st.pid), 5, what="进程消失")
    assert process.read_state("sleep_job", runs).status == "stopped"


def test_stop_signals_the_whole_process_group(runs):
    st = process.start("group_job", SPAWNER, runs)
    wait_log(st, "child ")
    child = int(Path(st.log_path).read_text(encoding="utf-8").split("child ")[1].split()[0])
    assert process.is_alive(child)
    process.stop(st, runs)
    wait_until(lambda: not process.is_alive(child), 5, what="子进程消失")


def test_stop_sends_sigterm_first_and_waits_out_the_grace_period(runs):
    st = process.start("graceful_job", CLEANS_UP_ON_TERM, runs)
    wait_log(st, "ready")
    stopped = process.stop(st, runs)
    assert stopped.status == "stopped"
    assert stopped.exit_code == 0, "自行退出的退出码必须是 0（被 SIGKILL 收掉会是 -9）"
    assert "cleanup-done" in Path(st.log_path).read_text(encoding="utf-8"), \
        "SIGTERM 的收尾输出必须落盘——没有它说明进程是被强杀的"


def test_stop_escalates_to_sigkill(runs):
    st = process.start("stubborn_job", IGNORES_TERM, runs)
    wait_log(st, "ready")
    stopped = process.stop(st, runs, grace_s=0.5)
    assert stopped.status == "stopped"
    wait_until(lambda: not process.is_alive(st.pid), 5, what="进程被 SIGKILL")


def test_stop_on_finished_state_is_noop(runs):
    process.start("fail_job", FAIL3, runs)
    done = wait_done("fail_job", runs)
    again = process.stop(done, runs)
    assert (again.status, again.exit_code) == ("failed", 3)


def test_signal_group_refuses_a_pid_that_is_not_a_group_leader(runs):
    st = process.start("group_job", SPAWNER, runs)
    wait_log(st, "child ")
    child = int(Path(st.log_path).read_text(encoding="utf-8").split("child ")[1].split()[0])
    assert os.getpgid(child) == st.pid != child, "前提：child 是组员而不是组长"
    assert process._signal_group(child, signal.SIGTERM) is False
    time.sleep(0.3)
    assert process.is_alive(child) and process.is_alive(st.pid), "整组一个都不该被碰"
    process.stop(st, runs)


def test_is_alive_treats_permission_error_as_alive(monkeypatch):
    def denied(pid, sig):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(os, "kill", denied)
    assert process.is_alive(4242) is True


def test_probe_reports_running_when_waitpid_says_not_exited_yet(monkeypatch):
    monkeypatch.setattr(process, "_CHILDREN", {})
    monkeypatch.setattr(os, "waitpid", lambda pid, flags: (0, 0))
    assert process._probe(4242) == ("running", None)


def test_stop_does_not_kill_our_own_group(runs):
    st = process.start("sleep_job", SLEEP, runs)
    faked = dataclasses.replace(st, pid=os.getpid())
    assert process.stop(faked, runs).status == "stopped"
    assert process.is_alive(os.getpid())
    process.stop(st, runs)


def test_any_running_reports_the_running_job(runs):
    assert process.any_running(runs) is None
    st = process.start("sleep_job", SLEEP, runs)
    assert process.any_running(runs) == "sleep_job"
    process.stop(st, runs)
    assert process.any_running(runs) is None


def test_any_running_ignores_finished_jobs(runs):
    process.start("echo_job", ECHO, runs)
    wait_done("echo_job", runs)
    assert process.any_running(runs) is None


def test_start_refuses_while_another_job_runs(runs):
    st = process.start("sleep_job", SLEEP, runs)
    with pytest.raises(RuntimeError) as e:
        process.start("echo_job", ECHO, runs)
    assert "sleep_job" in str(e.value)
    assert process.read_state("echo_job", runs) is None
    process.stop(st, runs)
    process.start("echo_job", ECHO, runs)
    assert wait_done("echo_job", runs).status == "success"


def test_zombie_running_state_with_dead_pid_becomes_success(runs):
    write_state(runs, "market_scan", pid=dead_pid(),
                log_text="[100/3010] 信号 1 条，失败 0 只，耗时 38s\n"
                         "已保存: output/scan/2026-08-24.csv\n")
    st = process.read_state("market_scan", runs)
    assert st.status == "success" and st.finished_at


def test_zombie_running_state_without_saved_marker_becomes_failed(runs):
    write_state(runs, "market_scan", pid=dead_pid(),
                log_text="[100/3010] 信号 1 条，失败 0 只，耗时 38s\n")
    assert process.read_state("market_scan", runs).status == "failed"


def test_zombie_backtest_infers_success_from_all_finished_marker(runs):
    write_state(runs, "backtest", pid=dead_pid(), log_text=BACKTEST_LOG)
    assert process.read_state("backtest", runs).status == "success"


def test_zombie_backtest_half_done_is_not_success(runs):
    write_state(runs, "backtest", pid=dead_pid(), log_text=BACKTEST_HALF)
    assert process.read_state("backtest", runs).status == "failed"


def test_zombie_with_traceback_is_failed_even_with_done_marker(runs):
    write_state(runs, "market_scan", pid=dead_pid(),
                log_text="已保存: output/scan/2026-08-24.csv\n"
                         "Traceback (most recent call last):\n"
                         '  File "scripts/run_market_scan.py", line 148, in main\n'
                         "ValueError: 2026-08-24 的证券清单为空\n")
    assert process.read_state("market_scan", runs).status == "failed"


def test_zombie_cleanup_is_persisted(runs):
    p = write_state(runs, "market_scan", pid=dead_pid(),
                    log_text="已保存: output/scan/2026-08-24.csv\n")
    process.read_state("market_scan", runs)
    doc = json.loads(p.read_text(encoding="utf-8"))
    assert doc["status"] == "success" and doc["finished_at"]


def test_zombie_cleanup_unblocks_any_running(runs):
    write_state(runs, "market_scan", pid=dead_pid(), log_text="")
    assert process.any_running(runs) is None


def test_zombie_cleanup_survives_missing_log(runs):
    p = write_state(runs, "market_scan", pid=dead_pid(), log_text="")
    doc = json.loads(p.read_text(encoding="utf-8"))
    Path(doc["log_path"]).unlink()
    assert process.read_state("market_scan", runs).status == "failed"


def test_pid_reuse_guard_marks_stale_log_as_finished(runs):
    p = write_state(runs, "market_scan", pid=os.getpid(),
                    log_text="已保存: output/scan/2026-08-24.csv\n",
                    started_at="2026-08-25T10:00:00")
    log = Path(json.loads(p.read_text(encoding="utf-8"))["log_path"])
    old = time.time() - 3600
    os.utime(log, (old, old))
    assert process.read_state("market_scan", runs).status == "success"


def test_pid_alive_with_fresh_log_stays_running(runs):
    write_state(runs, "market_scan", pid=os.getpid(),
                log_text="[100/3010] 信号 1 条，失败 0 只，耗时 38s\n")
    st = process.read_state("market_scan", runs)
    assert st.status == "running"
    assert process.any_running(runs) == "market_scan"


def test_long_silent_gap_still_counts_as_running(runs):
    p = write_state(runs, "market_scan", pid=os.getpid(), log_text="扫描中\n")
    log = Path(json.loads(p.read_text(encoding="utf-8"))["log_path"])
    quiet = time.time() - 120
    os.utime(log, (quiet, quiet))
    assert process.read_state("market_scan", runs).status == "running"


def test_has_ever_run_is_false_for_a_missing_or_empty_runs_dir(tmp_path):
    assert process.has_ever_run(tmp_path / "output" / "runs") is False
    (tmp_path / "runs").mkdir()
    assert process.has_ever_run(tmp_path / "runs") is False


def test_has_ever_run_ignores_the_logs_dir_and_counts_any_state_file(tmp_path):
    runs = tmp_path / "runs"
    (runs / "logs").mkdir(parents=True)
    assert process.has_ever_run(runs) is False
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    assert process.has_ever_run(runs) is True



def test_has_ever_run_can_be_asked_about_particular_jobs(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "market_breadth.json").write_text("{}", encoding="utf-8")
    console_jobs = ("market_scan", "daily_signal", "backtest")
    assert process.has_ever_run(runs) is True
    assert process.has_ever_run(runs, console_jobs) is False
    (runs / "backtest.json").write_text('{"script": "backtest", "pid":', encoding="utf-8")
    assert process.has_ever_run(runs, console_jobs) is True
    assert process.has_ever_run(tmp_path / "nowhere", console_jobs) is False
