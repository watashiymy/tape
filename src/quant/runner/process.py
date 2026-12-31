from __future__ import annotations

import json
import os
import re
import select
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from quant import filelock
from quant.runner import progress

RUNNING, SUCCESS, FAILED, STOPPED = "running", "success", "failed", "stopped"

TERM_GRACE_S = 10.0
REAP_WAIT_S = 2.0
# 日志这么久没动静，就当 PID 已被别的进程占用。调小的话，回测写报告时几分钟不出声会被误判成已结束。
LOG_STALE_S = 600.0
# 各脚本收尾那一行的开头，按子串在日志里找。不能加“报告目录:”：回测每个策略打一次，第一次出现时还没跑完。
DONE_MARKERS = ("已保存:", "全部完成:")

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

# 一串任务刚占上位置、还没写下是哪一件时，用它当任务名。
CHAIN = "chain"

# 引用必须留着：Popen 被回收后，subprocess 会自己收掉子进程，退出码就拿不到了。
_CHILDREN: dict[int, subprocess.Popen] = {}


@dataclass(frozen=True)
class RunState:
    script: str  # 任务名，不是脚本路径；也是状态文件名
    run_id: str
    pid: int
    argv: list[str]
    log_path: str
    started_at: str
    status: str
    exit_code: int | None = None
    finished_at: str | None = None


def _state_path(job_name: str, runs_dir: str | Path) -> Path:
    return Path(runs_dir) / f"{job_name}.json"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _write_state(state: RunState, runs_dir: str | Path) -> RunState:
    d = Path(runs_dir)
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=f"{state.script}.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(asdict(state), ensure_ascii=False))
    os.replace(tmp, _state_path(state.script, d))
    return state


def is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # Linux 容器里，面板未必能 wait 到已退出的孙进程；只要还没被回收，kill(pid, 0)
    # 就会成功。pidfd 在进程退出时即变为可读，检查它不会拿走父进程要用的退出码。
    if not hasattr(os, "pidfd_open"):
        return True
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # 内核太旧或不允许打开时，沿用上面的探活结果
    try:
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        return not poller.poll(0)
    finally:
        os.close(fd)


def _probe(pid: int) -> tuple[str, int | None]:
    """unknown 表示不是本进程的子进程（面板重启过）。必须先 wait 再探活：僵尸进程的 os.kill(pid, 0) 也会成功。"""
    proc = _CHILDREN.get(pid)
    if proc is not None:
        rc = proc.poll()
        if rc is None:
            return "running", None
        _CHILDREN.pop(pid, None)
        return "exited", rc
    try:
        got, status = os.waitpid(pid, os.WNOHANG)
    except (ChildProcessError, OSError):
        return "unknown", None
    if got == 0:
        return "running", None
    return "exited", os.waitstatus_to_exitcode(status)


def read_log(state: RunState) -> str:
    try:
        text = Path(state.log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return _ANSI.sub("", text)


def quiet_seconds(state: RunState) -> float:
    try:
        mtime = os.path.getmtime(state.log_path)
    except OSError:
        mtime = 0.0
    try:
        started = datetime.fromisoformat(state.started_at).timestamp()
    except ValueError:
        started = 0.0
    return time.time() - max(mtime, started)


def last_output_at(state: RunState) -> datetime | None:
    try:
        return datetime.fromtimestamp(os.path.getmtime(state.log_path))
    except OSError:
        return None


def _log_is_stale(state: RunState) -> bool:
    return quiet_seconds(state) > LOG_STALE_S


def _plain_env() -> dict[str, str]:
    # 启动面板的环境里若有 FORCE_COLOR，Python 写进日志的报错也会带上颜色控制符。
    env = {k: v for k, v in os.environ.items() if k not in ("FORCE_COLOR", "CLICOLOR_FORCE")}
    return env | {"NO_COLOR": "1", "PYTHON_COLORS": "0"}


def _finish(state: RunState, runs_dir: str | Path, exit_code: int | None,
            status: str | None = None) -> RunState:
    if status is None:
        status = SUCCESS if exit_code == 0 else FAILED
    return _write_state(
        replace(state, status=status, exit_code=exit_code, finished_at=_now()), runs_dir)


def _reap_zombie(state: RunState, runs_dir: str | Path) -> RunState:
    log = read_log(state)
    ok = any(marker in log for marker in DONE_MARKERS) and progress.TRACEBACK not in log
    return _finish(state, runs_dir, exit_code=None, status=SUCCESS if ok else FAILED)


def read_state(job_name: str, runs_dir: str | Path) -> RunState | None:
    p = _state_path(job_name, runs_dir)
    if not p.is_file():
        return None
    try:
        state = RunState(**json.loads(p.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, TypeError, OSError) as e:
        # 不能当成“没跑过”返回 None：真任务可能还在跑，互斥就失效了。
        raise RuntimeError(f"运行状态文件损坏: {p}，删除该文件后重开面板即可") from e
    if state.status != RUNNING:
        return state
    kind, rc = _probe(state.pid)
    if kind == "exited":
        return _finish(state, runs_dir, exit_code=rc)
    if kind == "unknown":
        if not is_alive(state.pid) or _log_is_stale(state):
            # 另一进程还在主持这一串时，等它收取子进程的真实退出码。面板抢先
            # 按日志推断的话，刚退出、尚未 wait 的正常任务也可能被记成失败。
            chain = running_chain(runs_dir)
            if chain is not None and chain.pid != os.getpid() and chain.job == job_name:
                return state
            return _reap_zombie(state, runs_dir)
    return state


def has_ever_run(runs_dir: str | Path, names: Iterable[str] | None = None) -> bool:
    d = Path(runs_dir)
    if not d.is_dir():
        return False
    if names is None:
        return any(d.glob("*.json"))
    return any(_state_path(name, d).exists() for name in names)


def any_running(runs_dir: str | Path) -> str | None:
    """一串任务依次跑的时候，两件之间也算在跑：返回接下来要跑的那一件。"""
    d = Path(runs_dir)
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        state = read_state(p.stem, d)
        if state is not None and state.status == RUNNING:
            return state.script
    chain = running_chain(d)
    return chain.job if chain is not None and chain.pid != os.getpid() else None


@dataclass(frozen=True)
class Chain:
    """一串依次跑的任务。job 是正在跑的那一件，或者接下来要跑的。"""
    pid: int
    job: str
    step: int
    total: int


def _chain_path(runs_dir: str | Path) -> Path:
    # 不能放进 runs_dir：那里的每个 .json 都被当成一个任务的状态。
    return Path(runs_dir).parent / "autorun" / "chain.lock"


def _read_chain(runs_dir: str | Path) -> Chain:
    try:
        return Chain(**json.loads(_chain_path(runs_dir).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return Chain(0, CHAIN, 0, 0)


def running_chain(runs_dir: str | Path) -> Chain | None:
    # 靠锁判断，不靠进程号：进程一结束系统就松开锁，重启之后进程号会落到别的程序头上。
    return _read_chain(runs_dir) if filelock.is_taken(_chain_path(runs_dir)) else None


class Turn:
    """占住“正在依次跑”的位置，关掉或进程结束才让出来。"""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def mark(self, job: str, step: int, total: int) -> None:
        text = json.dumps(asdict(Chain(os.getpid(), job, step, total)))
        # 每次写一样长，读的那边不会读到半截。
        os.pwrite(self._fd, text.ljust(200).encode(), 0)

    def close(self) -> None:
        os.close(self._fd)


def take_turn(runs_dir: str | Path) -> Turn | None:
    """已经有一串在跑时返回 None。"""
    fd = filelock.take(_chain_path(runs_dir))
    return None if fd is None else Turn(fd)


def _chain_gone(runs_dir: str | Path, pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        chain = running_chain(runs_dir)
        if chain is None or chain.pid != pid:
            return True
        time.sleep(0.05)
    return False


def end_chain(runs_dir: str | Path, grace_s: float = TERM_GRACE_S) -> Chain | None:
    """让那一串不再往下跑，返回它停在哪一件；正在跑的那一件要另外停。"""
    chain = running_chain(runs_dir)
    # 刚占上锁、还没来得及写下 pid 时就点了停止。不要漏掉这次请求，也不能给 0 发信号。
    deadline = time.monotonic() + min(grace_s, REAP_WAIT_S)
    while chain is not None and chain.pid == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
        chain = running_chain(runs_dir)
    if chain is None or chain.pid <= 0:
        return None
    try:
        os.kill(chain.pid, signal.SIGTERM)
        if not _chain_gone(runs_dir, chain.pid, grace_s):
            os.kill(chain.pid, signal.SIGKILL)
            _chain_gone(runs_dir, chain.pid, REAP_WAIT_S)
    except ProcessLookupError:
        pass
    return _read_chain(runs_dir)


def spawn(cmd: list[str], log, cwd: str | Path | None = None) -> subprocess.Popen:
    return subprocess.Popen(
        cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        shell=False, env=_plain_env(), cwd=cwd,
        start_new_session=True,  # 面板退出不会带走任务；停止时能整组发信号
        close_fds=True)


def start(job_name: str, argv: list[str], runs_dir: str | Path) -> RunState:
    busy = any_running(runs_dir)
    if busy:
        raise RuntimeError(f"“{busy}”正在运行，同时只允许一个任务（baostock 单会话）")
    # 必须 resolve：状态文件里存相对路径的话，换个工作目录就读不到日志，而 read_log 不报错。
    logs = (Path(runs_dir) / "logs").resolve()
    logs.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    run_id = f"{job_name}_{now:%Y%m%d_%H%M%S}_{now.microsecond // 1000:03d}"
    log_path = logs / f"{run_id}.log"
    cmd = [str(a) for a in argv]
    with open(log_path, "wb") as log:
        proc = spawn(cmd, log)
    _CHILDREN[proc.pid] = proc
    state = RunState(script=job_name, run_id=run_id, pid=proc.pid, argv=cmd,
                     log_path=str(log_path), started_at=now.isoformat(timespec="seconds"),
                     status=RUNNING, exit_code=None, finished_at=None)
    return _write_state(state, runs_dir)


def _signal_group(pid: int, sig: int) -> bool:
    if pid <= 0:
        return False
    try:
        pgid = os.getpgid(pid)
        # 两个条件都要：不是组长，说明不是这里起的进程；和自己同组，发信号会把面板也杀掉。
        if pgid != pid or pgid == os.getpgid(0):
            return False
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return True


def _wait_gone(pid: int, timeout: float) -> tuple[bool, int | None]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        kind, rc = _probe(pid)
        if kind == "exited":
            return True, rc
        if kind == "unknown" and not is_alive(pid):
            return True, None
        time.sleep(0.05)
    return False, None


def stop(state: RunState, runs_dir: str | Path,
         grace_s: float = TERM_GRACE_S) -> RunState:
    if state.status != RUNNING:
        return state
    if _signal_group(state.pid, signal.SIGTERM):
        gone, rc = _wait_gone(state.pid, grace_s)
        if not gone:
            _signal_group(state.pid, signal.SIGKILL)
            _, rc = _wait_gone(state.pid, REAP_WAIT_S)
    else:
        rc = None
    return _finish(state, runs_dir, exit_code=rc, status=STOPPED)
