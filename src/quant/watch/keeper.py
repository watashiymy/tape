"""面板开着的时候替人看着盯盘程序：该盯的时候它没在跑，就把它启动起来。只管启动；关面板不停它。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time as stopwatch
import traceback
from collections.abc import Callable
from datetime import date, datetime, time
from pathlib import Path

from quant import filelock, watch
from quant.market import session
from quant.market.session import TradeDay
from quant.watch import STATE_DIR, hold, loop
from quant.watch import state as day_state

DUE_FROM, DUE_UNTIL = time(9, 0), time(15, 30)
EVERY_S = 30.0
QUICK, SETTLE_S, SLOW_S = 3, 20.0, 300.0
HANDOFF_S = 30.0
THREAD = "tape-watch-keeper"
STARTS = "starts.json"
LOGS = "logs"
BY_PANEL = "--by-panel"
AUTO, ASKED = "面板自动启动盯盘程序。", "在面板上按了“启动”。"

# 先起一个马上退出的中间进程，由它来起盯盘程序，盯盘程序就不算面板的子进程。
# 直接起的话，在 PyCharm 里停面板会把盯盘一起停掉：它的“停止”给面板的子子孙孙都发中断信号。
_HANDOFF = ("import os, subprocess, sys\n"
            "subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, start_new_session=True)\n"
            "os._exit(0)\n")


def open_day(root: Path, now: datetime) -> bool:
    """今天开不开市。日历不够用的工作日也算开市。"""
    verdict = session.trade_day(now.date(), loop.load_calendar(root), False, None, now.time())
    return verdict != TradeDay.NON_TRADING


def due(root: Path, now: datetime) -> bool:
    """这会儿盯盘程序该不该开着。"""
    return DUE_FROM <= now.time() < DUE_UNTIL and open_day(root, now)


def wanted(root: Path, now: datetime) -> bool:
    """该开着，今天没人叫停，也还没盯完。"""
    if not due(root, now) or hold.on(root, now.date()):
        return False
    state = day_state.peek(root)
    if state is None or state.day != now.date().isoformat():
        return True
    return loop.CLOSED not in state.done and state.phase != loop.HOLIDAY


def running(root: Path) -> bool:
    return filelock.is_taken(day_state.lock_path(root))


def log_path(root: Path, day: date) -> Path:
    return root / STATE_DIR / LOGS / f"{day.isoformat()}.log"


def _starts_path(root: Path) -> Path:
    return root / STATE_DIR / STARTS


def starts(root: Path, day: date) -> list[datetime]:
    """这一天面板启动过它的那几个时刻，从早到晚。"""
    try:
        doc = json.loads(_starts_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(doc, dict) or doc.get("day") != day.isoformat() or not isinstance(doc.get("at"), list):
        return []
    found = [day_state.moment(text) for text in doc["at"] if isinstance(text, str)]
    return [at for at in found if at is not None]


def failed_starts(root: Path, now: datetime) -> list[datetime]:
    """今天启动了却没跑起来的那几次。它转过一圈之后，在那之前的启动就都算成了。"""
    state = day_state.peek(root)
    alive = day_state.moment(state.alive) if state is not None else None
    return [at for at in starts(root, now.date()) if alive is None or at > alive]


def _may_retry(failed: list[datetime], now: datetime) -> bool:
    """头几次接着试；还起不来就隔久一点，不然一天下来运行日志里全是同一段报错。"""
    if not failed:
        return True
    return (now - failed[-1]).total_seconds() >= (SETTLE_S if len(failed) < QUICK else SLOW_S)


def _env() -> dict[str, str]:
    # 面板的环境里可能有强制上色的变量，带过去的话报错会夹着颜色控制符写进日志。
    env = {k: v for k, v in os.environ.items() if k not in ("FORCE_COLOR", "CLICOLOR_FORCE")}
    return env | {"NO_COLOR": "1", "PYTHON_COLORS": "0", "PYTHONUNBUFFERED": "1"}


def _spawn(root: Path, log: Path) -> None:
    cmd = [sys.executable, str(root / "scripts" / "run_watch.py"), BY_PANEL]
    with open(log, "ab") as out:
        subprocess.run([sys.executable, "-c", _HANDOFF, *cmd], stdout=out, stderr=subprocess.STDOUT,
                       stdin=subprocess.DEVNULL, cwd=root, env=_env(), check=True, timeout=HANDOFF_S)


def start(root: Path, now: datetime, why: str = AUTO, *, force: bool = False) -> bool:
    """没在跑就启动它，返回启动了没有。它说的话记在当天的运行日志里。"""
    # 开着两个面板的时候各有一条线程在看，锁住了才不会一起启动。
    with filelock.locked(_starts_path(root)):
        if running(root):
            return False
        before = starts(root, now.date())
        if not force and not _may_retry(failed_starts(root, now), now):
            return False
        day_state.write_json(_starts_path(root), {
            "day": now.date().isoformat(),
            "at": [at.isoformat(timespec="seconds") for at in (*before, now)]})
        log = log_path(root, now.date())
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{now:%H:%M:%S} {why}\n")
        _spawn(root, log)
    return True


def tick(root: Path, now: datetime) -> bool:
    return wanted(root, now) and start(root, now)


def stop(root: Path, now: datetime) -> None:
    """盯盘程序每一圈都看这个记号，看到就退出；面板今天也不再启动它。"""
    hold.put(root, now)


def resume(root: Path, now: datetime) -> bool:
    hold.lift(root)
    return start(root, now, ASKED, force=True)


def last_words(root: Path, day: date) -> str:
    try:
        lines = log_path(root, day).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return next((line.strip() for line in reversed(lines) if line.strip()), "")


def alive() -> bool:
    return any(thread.name == THREAD and thread.is_alive() for thread in threading.enumerate())


def _work(root: Path, *, clock: Callable[[], datetime] | None = None,
          sleep: Callable[[float], None] = stopwatch.sleep, turns: int | None = None) -> None:
    trouble = ""
    while turns is None or turns > 0:
        try:
            # 钟每一圈现取，不能写成参数的默认值：默认值在加载这个文件的那一刻就定死了，测试里换过的假钟会一直留在这条线程里。
            tick(root, (clock or watch.now)())
            trouble = ""
        except Exception as e:
            # 这条线程不能死：死了面板还开着，却再没人启动盯盘程序。同一个错只说一次。
            said = f"{type(e).__name__}: {e}"
            if said != trouble:
                traceback.print_exc()
                trouble = said
        sleep(EVERY_S)
        turns = None if turns is None else turns - 1


def keep(root: Path) -> bool:
    """起一条后台线程，面板进程在它就在。一个进程里只起一条。"""
    if alive():
        return False
    threading.Thread(target=_work, args=(root,), name=THREAD, daemon=True).start()
    return True
