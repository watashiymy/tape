"""收盘后自动跑：定时项的安装与检查、该跑哪个交易日、运行记录、有没有要提醒的事。"""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time as _time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from quant.data.cache import BarCache
from quant.data.pipeline import last_close
from quant.journal import pnl, stops, store
from quant.market.session import Calendar
from quant.runner import jobs, process
from quant.signal import scan_meta

LABEL = "local.tape.after-close"
RUN_AT = time(18, 30)
JOB_NAMES = ("daily_signal", "market_scan")
# 比 RUN_AT 晚这么多才启动的，是电脑睡醒后补的那一次。
ON_TIME = timedelta(minutes=10)
STATE_DIR = Path("output") / "autorun"

MISSING, UNREADABLE, MOVED, ELSEWHERE, NO_PYTHON, CHANGED, NOT_LOADED = (
    "missing", "unreadable", "moved", "elsewhere", "no_python", "changed", "not_loaded")


def supported() -> bool:
    return sys.platform == "darwin"


def plist_path() -> Path:
    # TAPE_ 开头的几个环境变量给测试和预览用：换成临时目录和假命令，不碰这台电脑上真的定时项。
    folder = os.environ.get("TAPE_LAUNCH_AGENTS_DIR")
    return (Path(folder) if folder else Path.home() / "Library" / "LaunchAgents") / f"{LABEL}.plist"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    command = os.environ.get("TAPE_LAUNCHCTL") or "/bin/launchctl"
    return subprocess.run([command, *args], capture_output=True, text=True, timeout=20)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _loaded() -> bool:
    try:
        return _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def script_path(root: Path) -> Path:
    return root / "scripts" / "run_after_close.py"


def plist(root: Path, python: str) -> dict:
    log = str(root / STATE_DIR / "run.log")
    return {"Label": LABEL,
            "ProgramArguments": [python, "-u", str(script_path(root))],
            "WorkingDirectory": str(root),
            "StartCalendarInterval": {"Hour": RUN_AT.hour, "Minute": RUN_AT.minute},
            "StandardOutPath": log, "StandardErrorPath": log}


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_json(path: Path, doc: dict) -> None:
    _write(path, json.dumps(doc, ensure_ascii=False, indent=1).encode())


def _switch_path(root: Path) -> Path:
    return root / STATE_DIR / "switch.json"


def turned_on_at(root: Path) -> datetime | None:
    try:
        return datetime.fromisoformat(_read_json(_switch_path(root))["on_since"])
    except (KeyError, TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Status:
    on: bool
    problem: str = ""  # 上面 MISSING 那一组里的一个；有值就说明到点不会在这里跑
    where: str = ""


def status(root: Path) -> Status:
    path = plist_path()
    try:
        installed = plistlib.loads(path.read_bytes())
        python, *_, script = installed["ProgramArguments"]
    except FileNotFoundError:
        return Status(False, MISSING if turned_on_at(root) else "")
    except Exception:
        return Status(False, UNREADABLE)
    if Path(script) != script_path(root):
        there = Path(script)
        return Status(False, ELSEWHERE if there.exists() else MOVED, str(there.parent.parent))
    if not Path(python).exists():
        return Status(False, NO_PYTHON, python)
    if installed != plist(root, python):
        return Status(False, CHANGED)
    if not _loaded():
        return Status(False, NOT_LOADED)
    return Status(True)


def _unload() -> None:
    if not _loaded():
        return
    result = _launchctl("bootout", f"{_domain()}/{LABEL}")
    # bootout 返回时可能还没卸完，接着加载会报错，所以要等到真的查不到为止。
    for _ in range(20):
        if not _loaded():
            return
        _time.sleep(0.25)
    raise RuntimeError(_said(result))


def _said(result: subprocess.CompletedProcess) -> str:
    return (result.stderr or result.stdout).strip() or f"退出码 {result.returncode}"


def enable(root: Path) -> None:
    path = plist_path()
    try:
        # 日志文件夹要先建好，定时项启动时不会替我们建。
        (root / STATE_DIR).mkdir(parents=True, exist_ok=True)
        _unload()
        _write(path, plistlib.dumps(plist(root, sys.executable)))
        result = _launchctl("bootstrap", _domain(), str(path))
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(str(e)) from e
    if result.returncode != 0:
        path.unlink(missing_ok=True)
        _switch_path(root).unlink(missing_ok=True)
        raise RuntimeError(_said(result))
    _write_json(_switch_path(root), {"on_since": _stamp(datetime.now())})


def disable(root: Path) -> None:
    try:
        _unload()
        plist_path().unlink(missing_ok=True)
        _switch_path(root).unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(str(e)) from e


def calendar_is_enough(now: datetime, calendar: Calendar | None) -> bool:
    if calendar is None:
        return False
    day = now.date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return calendar.covers(day)


def due_day(now: datetime, calendar: Calendar) -> date | None:
    """这次启动该跑哪个交易日。非交易日准点启动的返回 None。
    睡醒后补的那一次可能已经是第二天早上，也可能隔了周末，都算到最近一个过了 RUN_AT 的交易日头上。
    """
    today = now.date()
    if now.time() >= RUN_AT:
        if calendar.is_trading(today):
            return today
        if now - datetime.combine(today, RUN_AT) < ON_TIME:
            return None
    return calendar.previous_trading_day(today)


def next_run(now: datetime, calendar: Calendar | None) -> tuple[date, bool]:
    """第二项为假：日历还没排到那天，只是按工作日猜的。"""
    day = now.date() + timedelta(days=now.time() >= RUN_AT)
    while True:
        known = calendar is not None and calendar.covers(day)
        if calendar.is_trading(day) if known else day.weekday() < 5:
            return day, known
        day += timedelta(days=1)


def missed_day(now: datetime, calendar: Calendar | None, since: datetime | None,
               checked: datetime | None) -> date | None:
    """最近一个到了点却没有启动的交易日。"""
    if since is None or not calendar_is_enough(now, calendar):
        return None
    day = now.date()
    if not calendar.is_trading(day) or now < datetime.combine(day, RUN_AT) + ON_TIME:
        day = calendar.previous_trading_day(day)
    at = datetime.combine(day, RUN_AT)
    return day if since <= at and (checked is None or checked < at) else None


def has_result(root: Path, job_name: str, day: date, limit: int | None = None) -> bool:
    if job_name == "daily_signal":
        return (root / "output" / "signals" / f"{day}.csv").is_file()
    scans = root / scan_meta.SCAN_DIR
    return any(scan_meta.scan_csv_path(day, n, scans).is_file() for n in {None, limit})


@dataclass(frozen=True)
class Found:
    """breached 与 unchecked 是持仓的名字，只能进通知和日志，不能写进运行记录。"""
    breached: tuple[str, ...] = ()
    unchecked: tuple[str, ...] = ()
    buys: int = 0
    sells: int = 0
    ledger_unreadable: bool = False


def look(root: Path, day: date) -> Found:
    signals = pd.read_csv(root / "output" / "signals" / f"{day}.csv")["action"].tolist()
    buys, sells = signals.count("BUY"), signals.count("SELL")
    try:
        positions = pnl.compute_pnl(store.load_trades(root / store.TRADES_PATH)).positions
    except RuntimeError:
        return Found(buys=buys, sells=sells, ledger_unreadable=True)
    breached, unchecked = [], []
    cache = BarCache(root / "data" / "cache")
    for position in positions:
        if position.shares <= 0 or not position.stop_plans:
            continue
        name = position.name or position.symbol
        try:
            bars = cache.load(position.symbol)
        except RuntimeError:
            bars = None
        if bars is not None:
            bars = bars[bars.index <= pd.Timestamp(day)]
        if last_close(bars).updated != day:
            unchecked.append(name)
            continue
        check = stops.check(position, bars)
        # 停牌的那几天价格没变，跌破那天已经提醒过。
        if check.days_below and check.day == day:
            breached.append(name)
    return Found(tuple(breached), tuple(unchecked), buys, sells)


@dataclass(frozen=True)
class Failure:
    job: str
    why: str


def _labels(names: Iterable[str]) -> str:
    return "和".join(jobs.JOBS[n].label for n in names)


def failure_lines(failures: Sequence[Failure]) -> list[str]:
    by_reason: dict[str, list[str]] = {}
    for failure in failures:
        by_reason.setdefault(failure.why, []).append(failure.job)
    return [f"{_labels(names)}没跑成：{why}" for why, names in by_reason.items()]


def message(found: Found, failures: Sequence[Failure]) -> str:
    """没有要提醒的事就返回空串。"""
    news = []
    if found.breached:
        names = "、".join(found.breached[:2])
        if len(found.breached) > 2:
            names += f"等 {len(found.breached)} 只持仓"
        news.append(f"{names}收盘跌破计划止损价")
    if signals := signals_text(found.buys, found.sells):
        news.append(f"信号池新出现 {signals}")
    out = "，".join(news) + "。" if news else ""
    if found.ledger_unreadable:
        out += "交易记录读不出来，没法核对计划止损价。"
    elif found.unchecked:
        out += f"{len(found.unchecked)} 只持仓的收盘价没更新，没法核对计划止损价。"
    if failures and out:
        names = dict.fromkeys(f.job for f in failures)
        return out + f"另外，{_labels(names)}没跑成，原因见任务控制台。"
    return out + "".join(failure_lines(failures))


def signals_text(buys: int, sells: int) -> str:
    return "、".join(f"{n} 条{side}信号" for n, side in ((buys, "买入"), (sells, "卖出")) if n)


_NOTIFY = ("on run argv", "display notification (item 1 of argv) with title (item 2 of argv)",
           "end run")


def notify(title: str, text: str) -> None:
    command = os.environ.get("TAPE_OSASCRIPT") or "/usr/bin/osascript"
    # 文字作为参数传：拼进脚本的话，里面的引号会被当成代码。
    script = [part for line in _NOTIFY for part in ("-e", line)]
    subprocess.run([command, *script, text, title], check=True, capture_output=True, timeout=30)


@dataclass(frozen=True)
class Run:
    day: str
    started_at: str
    status: str
    pid: int = 0
    finished_at: str = ""
    failures: tuple[Failure, ...] = ()
    breached: int = 0
    unchecked: int = 0
    buys: int = 0
    sells: int = 0
    ledger_unreadable: bool = False


@dataclass(frozen=True)
class Record:
    checked_at: datetime | None = None  # 最近一次启动，没有任务可跑的也算
    run: Run | None = None

    @property
    def interrupted(self) -> bool:
        return (self.run is not None and self.run.status == process.RUNNING
                and not process.is_alive(self.run.pid))


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _record_path(root: Path) -> Path:
    return root / STATE_DIR / "last.json"


def load_record(root: Path) -> Record:
    doc = _read_json(_record_path(root))
    try:
        run = doc.get("run")
        if run is not None:
            run = Run(**run | {"failures": tuple(Failure(**f) for f in run["failures"])})
        return Record(datetime.fromisoformat(doc["checked_at"]), run)
    except (KeyError, TypeError, ValueError):
        return Record()


def save_record(root: Path, checked_at: datetime, run: Run | None) -> None:
    _write_json(_record_path(root), {"checked_at": _stamp(checked_at),
                                     "run": None if run is None else asdict(run)})
