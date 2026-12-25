"""依次更新信号、扫描和收盘数据：到点自动跑，或者点「更新」马上跑，跑的是同一个脚本。
这里管的是：定时项的安装与检查、该跑哪个交易日、各自更新到哪天、开始与停止、运行记录、有没有要提醒的事。
"""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import threading
import time as _time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path

import pandas as pd

from quant import market
from quant.config import LOCAL_UNIVERSE_NAME, load_settings
from quant.data.cache import BarCache
from quant.data.pipeline import last_close
from quant.journal import pnl, stop_seen, stops, store
from quant.market import trend
from quant.market.session import Calendar, guess_closed_day, last_closed_day, weekdays_between
from quant.market.store import MarketStore
from quant.runner import failure, jobs, process
from quant.signal import latest, scan_meta

LABEL = "local.tape.after-close"
RUN_AT = time(18, 30)
# 信号跟踪只要十几秒，排第一，先出结果。
JOB_NAMES = ("daily_signal", "market_scan", "market_breadth")
# 比 RUN_AT 晚这么多才启动的，是电脑睡醒后补的那一次。
ON_TIME = timedelta(minutes=10)
STATE_DIR = Path("output") / "autorun"
# 到点自动跑的和手动点「更新」的分开记：前者还用来判断有没有哪天到了点却没启动。
LAST, MANUAL = "last.json", "manual.json"
START_WAIT_S = 20.0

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


def _log_path(root: Path) -> Path:
    return root / STATE_DIR / "run.log"


def _runs_dir(root: Path) -> Path:
    return root / "output" / "runs"


def plist(root: Path, python: str) -> dict:
    log = str(_log_path(root))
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


def target_day(now: datetime, calendar: Calendar | None) -> date:
    """最近一个应该有数据的交易日。"""
    return (last_closed_day(now, calendar, market.BREADTH_READY)
            or guess_closed_day(now, market.BREADTH_READY))


@dataclass(frozen=True)
class Closes:
    """收盘数据补到哪了。missing 是到那天为止还差几天，没有够用的日历时按工作日估计。"""
    last: date | None
    missing: int


def closes(root: Path, day: date) -> Closes:
    data = MarketStore(root / "data" / "market")
    table, calendar = data.load_breadth(), data.load_calendar()
    counted = set() if table is None else {pd.Timestamp(d).date() for d in table["date"]}
    last, window = max(counted, default=None), market.WINDOW_TRADING_DAYS
    if calendar is None or not calendar.covers(day):
        return Closes(last, window if last is None else weekdays_between(last, day))
    # 中途停过的话，有几天存下了、还没算进趋势宽度，也要再跑一次。
    have = counted & set(data.snapshot_dates())
    return Closes(last, len(trend.missing_days(day, have, calendar, data.permanent_gaps(), window)))


def result_day(root: Path, job_name: str) -> date | None:
    """信号跟踪和全市场扫描最新的结果是哪天的，试跑不算。"""
    folder = "signals" if job_name == "daily_signal" else "scan"
    path = latest.signal_file(root / "output" / folder)
    return None if path is None else date.fromisoformat(path.stem)


def has_result(root: Path, job_name: str, day: date, limit: int | None = None) -> bool:
    if job_name == "market_breadth":
        return not closes(root, day).missing
    if limit and scan_meta.scan_csv_path(day, limit, root / scan_meta.SCAN_DIR).is_file():
        return True
    got = result_day(root, job_name)
    return got is not None and got >= day


def _mtimes(*paths: Path) -> tuple[int, ...]:
    return tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in paths)


# 每次画右上角都要问，只在文件变过之后才重新读。mtimes 只当缓存的键。
@lru_cache(maxsize=4096)
def _reach(folder: Path, symbol: str, mtimes: tuple[int, ...]) -> tuple[date, date]:
    """本地的行情从哪天拉起、到哪天为止。"""
    cache = BarCache(folder)
    bars = cache.load(symbol)
    if bars is None or bars.empty:
        return date.max, date.min
    return (date.fromisoformat(cache.load_meta(symbol).get("covered_start", str(date.max))),
            bars.index.max().date())


@lru_cache(maxsize=8)
def _held(ledger: Path, mtimes: tuple[int, ...]) -> tuple[str, ...]:
    return tuple(p.symbol for p in pnl.compute_pnl(store.load_trades(ledger)).positions if p.shares > 0)


def newcomers(root: Path, day: date) -> frozenset[str]:
    """信号跟踪跑过之后才加进信号池、记进账本，行情还没拉到那天的票。"""
    try:
        return _newcomers(root, day)
    except Exception:
        # 每一页都要画右上角。配置或账本读不出来时，用到它们的那一页会说原因。
        return frozenset()


def _newcomers(root: Path, day: date) -> frozenset[str]:
    result = latest.signal_file(root / "output" / "signals")
    if result is None:
        return frozenset()
    # 要和开始跑的时刻比：跑的那几秒里加进来的票，这一次没有算到。
    state = process.read_state("daily_signal", _runs_dir(root))
    ran = (datetime.fromisoformat(state.started_at).timestamp()
           if state is not None and state.status == process.SUCCESS else result.stat().st_mtime)
    pool, ledger = root / "config" / LOCAL_UNIVERSE_NAME, root / store.TRADES_PATH
    folder = root / "data" / "cache"

    def reach(symbol: str) -> tuple[date, date]:
        return _reach(folder, symbol, _mtimes(folder / f"{symbol}.parquet", folder / f"{symbol}.meta.json"))

    out: set[str] = set()
    # 只看跑过之后变过的：退市的票、数据源里没有的票，怎么跑都到不了那天，一直提醒没有用。
    if pool.exists() and pool.stat().st_mtime > ran:
        settings = load_settings(root / "config" / "settings.yaml")
        for symbol in settings.universe:
            first, last = reach(symbol)
            # 只被扫描拉过的票历史不够长，算不出信号。
            if first > settings.start or last < day:
                out.add(symbol)
    if ledger.exists() and ledger.stat().st_mtime > ran:
        out |= {symbol for symbol in _held(ledger, _mtimes(ledger)) if reach(symbol)[1] < day}
    return frozenset(out)


def needed(root: Path, job_name: str, day: date, limit: int | None = None) -> bool:
    return (not has_result(root, job_name, day, limit)
            or job_name == "daily_signal" and bool(newcomers(root, day)))


def todo(root: Path, day: date, limit: int | None = None) -> tuple[str, ...]:
    return tuple(name for name in JOB_NAMES if needed(root, name, day, limit))


@dataclass(frozen=True)
class Standing:
    """day 是最近一个应该有数据的交易日，days 是三件各自到了哪天，todo 是还要跑的，
    missing 是收盘数据还差几天，added 是信号跟踪跑过之后新加的、还没算到的有几只。
    """
    day: date
    days: dict[str, date | None]
    todo: tuple[str, ...]
    missing: int
    added: int = 0


def standing(root: Path, now: datetime) -> Standing:
    day = target_day(now, MarketStore(root / "data" / "market").load_calendar())
    found = closes(root, day)
    days = {name: result_day(root, name) for name in JOB_NAMES[:2]} | {JOB_NAMES[2]: found.last}
    behind = {name for name in JOB_NAMES[:2] if days[name] is None or days[name] < day}
    added = 0 if "daily_signal" in behind else len(newcomers(root, day))
    if added:
        behind.add("daily_signal")
    if found.missing:
        behind.add(JOB_NAMES[2])
    return Standing(day, days, tuple(name for name in JOB_NAMES if name in behind), found.missing, added)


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
    seen = stop_seen.load(root / stop_seen.SEEN_PATH)
    for position in positions:
        if not any(lot.stop_plan for lot in position.lots):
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
        known = stops.unchanged(seen.get(position.symbol), stops.situation(position, bars))
        # 停牌的那几天价格没变，跌破那天已经提醒过。
        if check.days_below and check.day == day and not known:
            breached.append(name)
    return Found(tuple(breached), tuple(unchecked), buys, sells)


@dataclass(frozen=True)
class Failure:
    job: str
    why: str


def labels(names: Iterable[str]) -> str:
    *head, last = (jobs.JOBS[n].label for n in names)
    return f"{'、'.join(head)}和{last}" if head else last


def failure_lines(failures: Sequence[Failure]) -> list[str]:
    by_reason: dict[str, list[str]] = {}
    for failure in failures:
        by_reason.setdefault(failure.why, []).append(failure.job)
    return [f"{labels(names)}没跑成：{why}" for why, names in by_reason.items()]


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
        return out + f"另外，{labels(names)}没跑成，原因见任务控制台。"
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
    interrupted: bool = False  # 记着在跑，其实已经不在了
    manual: bool = False


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def load_record(root: Path, name: str = LAST) -> Record:
    doc = _read_json(root / STATE_DIR / name)
    try:
        run = doc.get("run")
        if run is not None:
            run = Run(**run | {"failures": tuple(Failure(**f) for f in run["failures"])})
        checked_at = datetime.fromisoformat(doc["checked_at"])
    except (KeyError, TypeError, ValueError):
        return Record()
    return Record(checked_at, run, run is not None and _cut(root, run), name == MANUAL)


def _cut(root: Path, run: Run) -> bool:
    if run.status != process.RUNNING:
        return False
    chain = process.running_chain(_runs_dir(root))
    return chain is None or chain.pid != run.pid


def save_record(root: Path, checked_at: datetime, run: Run | None, name: str = LAST) -> None:
    _write_json(root / STATE_DIR / name, {"checked_at": _stamp(checked_at),
                                          "run": None if run is None else asdict(run)})


def latest_record(root: Path) -> Record:
    """自动跑的和手动点的里面，后开始的那一次。"""
    return max((load_record(root, name) for name in (LAST, MANUAL)),
               key=lambda r: r.run.started_at if r.run else "")


def start_now(root: Path) -> None:
    """点「更新」。返回时那一串已经占上位置（或者已经跑完），页面马上就认得出来。"""
    runs_dir, log = _runs_dir(root), _log_path(root)
    if process.running_chain(runs_dir) is not None:
        # 连点两下时，多起的那个要是赶上第一个被停掉，会自己再跑起来。
        return
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as out:
        begin = out.tell()
        proc = process.spawn([sys.executable, "-u", str(script_path(root)), "--now"], out, cwd=root)
    # 不等的话，它结束之后会一直留着一个僵尸进程。
    threading.Thread(target=proc.wait, daemon=True).start()
    deadline = _time.monotonic() + START_WAIT_S
    while _time.monotonic() < deadline:
        if process.running_chain(runs_dir) is not None:
            return
        if (code := proc.poll()) is not None:
            run = load_record(root, MANUAL).run
            if code and (run is None or run.pid != proc.pid):
                said = log.read_bytes()[begin:].decode("utf-8", errors="replace")
                raise RuntimeError(failure.diagnose(said, code).text)
            return
        _time.sleep(0.05)
    raise RuntimeError(f"等了 {START_WAIT_S:.0f} 秒还没有动静")


def stop_now(root: Path) -> None:
    """停掉这一串和正在跑的那一件，后面的不再跑。"""
    runs_dir = _runs_dir(root)
    chain = process.end_chain(runs_dir)
    if chain is None:
        return
    # 要赶在停任务之前记下：到点启动的那一次可能正等着轮到自己，它靠这个知道是手动停的，不接着跑。
    for name in (LAST, MANUAL):
        record = load_record(root, name)
        if record.interrupted and record.run.pid == chain.pid:
            save_record(root, record.checked_at, replace(
                record.run, status=process.STOPPED, finished_at=_stamp(market.now())), name)
    state = process.read_state(chain.job, runs_dir)
    if state is not None:
        process.stop(state, runs_dir)
