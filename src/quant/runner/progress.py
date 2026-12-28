"""下面的正则逐字对着 scripts/run_*.py 里的 print 写：脚本改了措辞这里不会报错，只是解析不出来。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from quant.runner import failure
from quant.strategy import strategy_label

STARTING = "启动中"
DONE = "完成"
CRASHED = "异常退出"
# 首页按这个键取失败原因，不能改名。
ERROR = "错误"

TRACEBACK = failure.TRACEBACK

# data/baostock_provider.py，四个脚本都会打
_CONNECTING = "正在连接数据源…"
_RECONNECTING = re.compile(r"^与数据源的连接中断（.*?），\d+ 秒后重连（(第 \d+/\d+ 次)）$")
_LIBRARY_NOISE = ("login failed!", "timed out", "接收数据异常", "数据源断开了连接", "[Errno")
# run_market_scan.py
_SCAN_HEADER = re.compile(r"^基准日 \S+，扫描池 (\d+) 只", re.M)
_SCAN_PROGRESS = re.compile(
    r"^\[(\d+)/(\d+)\] 信号 (\d+) 条，失败 (\d+) 只，耗时 (\d+)s$", re.M)
# 三处打印（首次 / 过期 / --refresh-symbols）都以这几个字结尾，所以不锚定行首。
_FETCH_LISTING = re.compile(r"拉取全市场清单…$", re.M)
_GOT_LISTING = re.compile(r"^已拉取全市场清单", re.M)
# run_daily_signal.py
_STALE = re.compile(r"^全部标的数据均未更新到 (\S+?)，", re.M)
_SIGNAL_HEADER = re.compile(r"^===== \S+ 信号 =====", re.M)
# run_backtest.py
_DATA_LINE = re.compile(r"^\[data\] \S+: \d+ 根K线", re.M)
_STRATEGY_HEADER = re.compile(r"^===== (\S+) =====$", re.M)
# 每个策略打一行，不能当完成标记：第一行出现时后面的策略还没算。
_REPORT_DIR = re.compile(r"^\s*报告目录: (\S+)$", re.M)
_ALL_DONE = re.compile(r"^全部完成: \d+ 个策略$", re.M)
# run_market_scan.py 与 run_daily_signal.py
_SAVED = re.compile(r"^已保存: (\S+)$", re.M)
# run_market_breadth.py
_BREADTH_HEADER = re.compile(r"^待补 (\d+) 天$", re.M)
_BREADTH_ROW = re.compile(
    r"^\[(\d+)/(\d+)\] (\d{4}-\d{2}-\d{2}) (?:(\d+) 行 用时 ([\d.]+)s|跳过：(.*))$", re.M)
_BREADTH_DONE = re.compile(r"^全部完成: ", re.M)
_BREADTH_FAILED = re.compile(r"^补数失败：(.*)$", re.M)
ETA_WINDOW = 10


@dataclass(frozen=True)
class Progress:
    """extras 原样显示给使用者，outputs 是给页面读的产物路径：路径不要放进 extras。"""
    current: int | None = None
    total: int | None = None
    elapsed_s: float | None = None
    eta_s: float | None = None
    phase: str = STARTING
    extras: dict[str, str] = field(default_factory=dict)
    outputs: tuple[str, ...] = ()


def _eta(current: int | None, total: int | None, elapsed: float | None) -> float | None:
    if not current or total is None or elapsed is None or total < current:
        return None
    return elapsed / current * (total - current)


def _crash(text: str) -> dict | None:
    found = failure.crash(text)
    return {ERROR: found.text} if found else None


def _connection_phase(text: str) -> str:
    """只在日志停在连接这一步时才有值；baostock 自己打的那几句不算新进展。"""
    for line in reversed(text.splitlines()):
        if found := _RECONNECTING.match(line):
            return f"与数据源的连接中断，正在重连（{found.group(1)}）"
        if line == _CONNECTING:
            return "连接数据源中"
        if line.strip() and not line.startswith(_LIBRARY_NOISE):
            return ""
    return ""


def _saved_terminal(text: str, phase: str,
                    extras: dict[str, str]) -> tuple[str, dict[str, str], tuple[str, ...]]:
    outputs: tuple[str, ...] = ()
    saved = _SAVED.search(text)
    if saved:
        phase, outputs = DONE, (saved.group(1),)
    crash = _crash(text)
    if crash:
        phase = CRASHED
        extras |= crash
    return phase, extras, outputs


def parse_market_scan(log_text: str) -> Progress:
    total = current = elapsed = None
    extras: dict[str, str] = {}
    header = _SCAN_HEADER.search(log_text)
    if header:
        total = int(header.group(1))
    lines = _SCAN_PROGRESS.findall(log_text)
    if lines:
        cur, tot, sigs, fails, secs = lines[-1]
        current, total, elapsed = int(cur), int(tot), float(secs)
        extras = {"信号": f"{int(sigs):,} 条", "失败": f"{int(fails):,} 只"}
    phase = "扫描中" if (total is not None or current is not None) else STARTING
    if _FETCH_LISTING.search(log_text) and not _GOT_LISTING.search(log_text):
        phase = "拉取全市场清单（第一次或清单过期时才需要，比扫描本身慢）"
    phase = _connection_phase(log_text) or phase
    phase, extras, outputs = _saved_terminal(log_text, phase, extras)
    return Progress(current=current, total=total, elapsed_s=elapsed,
                    eta_s=_eta(current, total, elapsed), phase=phase, extras=extras,
                    outputs=outputs)


def parse_daily_signal(log_text: str) -> Progress:
    current = len(_DATA_LINE.findall(log_text)) or None
    phase = STARTING
    if log_text.strip():
        phase = "获取数据中"
    if _SIGNAL_HEADER.search(log_text):
        phase = "汇总信号"
    stale = _STALE.search(log_text)
    if stale:
        phase = (f"指定的 {stale.group(1)} 还没有数据（收盘后 17:30 起才有当日数据；"
                 f"留空基准日会自动用数据最新的那一天）")
    phase = _connection_phase(log_text) or phase
    phase, extras, outputs = _saved_terminal(log_text, phase, {})
    return Progress(current=current, phase=phase, extras=extras, outputs=outputs)


def parse_backtest(log_text: str, total: int | None = None) -> Progress:
    current = len(_DATA_LINE.findall(log_text)) or None
    phase = STARTING
    if log_text.strip():
        phase = "获取数据中"
    strat = _STRATEGY_HEADER.findall(log_text)
    if strat:
        phase = f"回测中: {strategy_label(strat[-1])}"
    phase = _connection_phase(log_text) or phase
    extras: dict[str, str] = {}
    outputs = tuple(_REPORT_DIR.findall(log_text))
    if _ALL_DONE.search(log_text):
        phase = DONE
    crash = _crash(log_text)
    if crash:
        phase = CRASHED
        extras |= crash
    return Progress(current=current, total=total, phase=phase, extras=extras,
                    outputs=outputs)


def parse_market_breadth(log_text: str) -> Progress:
    total = None
    header = _BREADTH_HEADER.search(log_text)
    if header:
        total = int(header.group(1))
    rows = _BREADTH_ROW.findall(log_text)
    current = int(rows[-1][0]) if rows else None
    if rows:
        total = int(rows[-1][1])
    saved = [float(r[4]) for r in rows if r[4]]
    skipped = sum(1 for r in rows if r[5])
    extras: dict[str, str] = {}
    if rows:
        extras = {"已补": f"{len(saved)} 天", "跳过": f"{skipped} 天"}
    eta = None
    if saved and total is not None and current is not None and total > current:
        recent = saved[-ETA_WINDOW:]
        eta = sum(recent) / len(recent) * (total - current)
    phase = "补数中" if log_text.strip() else STARTING
    phase = _connection_phase(log_text) or phase
    if _BREADTH_DONE.search(log_text):
        phase, eta = DONE, None
    failed = _BREADTH_FAILED.search(log_text)
    if failed:
        phase, eta = "失败", None
        extras[ERROR] = failed.group(1)
    crash = _crash(log_text)
    if crash:
        phase, eta = CRASHED, None
        extras |= crash
    return Progress(current=current, total=total, eta_s=eta, phase=phase, extras=extras)


def tail(log_text: str, n: int = 30) -> str:
    if not log_text or n <= 0:
        return ""
    return "\n".join(log_text.splitlines()[-n:])
