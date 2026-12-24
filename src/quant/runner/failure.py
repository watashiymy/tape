"""从日志里找出任务没成的原因，写成一句给使用者看的中文。"""
from __future__ import annotations

import errno
import re
from dataclasses import dataclass

TRACEBACK = "Traceback (most recent call last):"

SOURCE_DOWN = "连不上数据源，重连几次都没有成功。检查一下网络，过几分钟再重跑。"
SOURCE_REFUSED = "数据源没有给数据，它的说法是「{message}」。过几分钟再重跑。"
NOT_PUBLISHED = "{day} 的数据还没发布，收盘后约 17:30 才有，晚一点再重跑。"
NOT_TRADING_DAY = "{day}不是交易日，没有行情可算。换一个交易日，或者把基准交易日留空。"
MISSING_PACKAGE = ("缺少运行组件{name}，任务没法开始。在项目目录里运行 "
                   ".venv/bin/pip install -e . 装好，再重跑。")
CANNOT_WRITE = "文件写不进去{path}。检查磁盘空间和文件夹的写入权限，再重跑。"
STOPPED_EARLY = "连续 {n} 只股票取不到数据，已提前停下。{cause}"
NOTHING_FETCHED = "所有股票都没取到数据。{cause}"
UNKNOWN_ERROR = "程序出错了（{error}）。可以先重跑一次；还不行，看「完整日志」。"
KILLED = "任务被系统或别的程序中止了，没有跑完。重跑一次即可。"
VANISHED = "任务中途断了，没有留下原因，可能是电脑关机或重启过。重跑一次即可。"
NO_CLUE = "任务没有跑完，日志里也没写原因。可以先重跑一次。"
STOPPED_BY_USER = "任务是手动停止的，没有跑完。"

_ERROR_LINE = re.compile(r"^([A-Za-z_][\w.]*)(?:: (.*))?$")
_MISSING_MODULE = re.compile(r"No module named '([^'.]+)")
_ERRNO = re.compile(r"^\[Errno (\d+)\][^']*(?:'([^']*)')?")
_WRITE_ERRNOS = {errno.EACCES, errno.EPERM, errno.ENOSPC, errno.EROFS, errno.EDQUOT}
_SOURCE_DOWN = re.compile(r"baostock 错误 (?:1000200\d|1000100[137])\b")
_SOURCE_REFUSED = re.compile(r"baostock 错误 \d+: (.+?)。?$")
_NETWORK_ERRORS = {"ConnectionError", "ConnectionResetError", "ConnectionRefusedError",
                   "ConnectionAbortedError", "TimeoutError", "gaierror"}
_CHINESE = re.compile(r"[\u4e00-\u9fff]")

_BREADTH_FAILED = re.compile(r"^补数失败：(.*)$", re.M)
_STOPPED_EARLY = re.compile(r"^连续 (\d+) 只取数失败，提前停下.*?最后一次的原因：(.*)$", re.M)
_NOTHING_FETCHED = re.compile(r"^全部标的取数失败", re.M)
_LAST_FAILED_SYMBOL = re.compile(r"^  \d{6}: (.*)$", re.M)
_NOT_PUBLISHED = re.compile(
    r"^全部标的数据均未更新到 (\S+?)，|^全部 \d+ 只标的的数据都停在 (\S+) 之前"
    r"|^query_all_stock\((\S+)\) 返回空", re.M)
_NOT_TRADING_DAY = re.compile(r"^(\d{4}-\d{2}-\d{2}（周.）)不是交易日", re.M)


@dataclass(frozen=True)
class Failure:
    text: str
    # 假表示只能把原文转述一遍，这时页面还要把日志摊开给人看。
    recognised: bool = True


def _last_nonempty(text: str) -> str:
    for line in reversed(text.splitlines()):
        if line.strip():
            return line.strip()
    return ""


def _from_error(error: str) -> Failure:
    """error 是「异常类名: 消息」这种写法的一行。"""
    if _SOURCE_DOWN.search(error):
        return Failure(SOURCE_DOWN)
    found = _ERROR_LINE.match(error)
    kind = found.group(1).rsplit(".", 1)[-1] if found else ""
    message = (found.group(2) or "").strip() if found else ""
    if kind in _NETWORK_ERRORS:
        return Failure(SOURCE_DOWN)
    if refused := _SOURCE_REFUSED.search(error):
        return Failure(SOURCE_REFUSED.format(message=refused.group(1)))
    if kind in ("ModuleNotFoundError", "ImportError"):
        module = _MISSING_MODULE.search(message)
        return Failure(MISSING_PACKAGE.format(name=f" {module.group(1)}" if module else ""))
    os_error = _ERRNO.match(message)
    if os_error and int(os_error.group(1)) in _WRITE_ERRNOS:
        path = os_error.group(2)
        return Failure(CANNOT_WRITE.format(path=f"（{path}）" if path else ""))
    if kind in ("ValueError", "RuntimeError") and _CHINESE.search(message):
        error = message
    return Failure(UNKNOWN_ERROR.format(error=error), recognised=False)


def crash(log: str) -> Failure | None:
    """出现 traceback 就算崩溃，不和收尾行比先后：输出有缓冲时，先打的收尾行可能落在 traceback 后面。"""
    if TRACEBACK not in log:
        return None
    for line in log[log.rindex(TRACEBACK) + len(TRACEBACK):].splitlines():
        if re.match(r"^[A-Za-z_][\w.]*(Error|Exception|Interrupt|Unavailable|Invalid|Lost)\b", line):
            return _from_error(line.strip())
    return _from_error(_last_nonempty(log))


def diagnose(log: str, exit_code: int | None) -> Failure:
    if found := crash(log):
        return found
    if found := _BREADTH_FAILED.search(log):
        return Failure(found.group(1))
    if found := _STOPPED_EARLY.search(log):
        cause = _from_error(found.group(2))
        return Failure(STOPPED_EARLY.format(n=found.group(1), cause=cause.text), cause.recognised)
    if _NOTHING_FETCHED.search(log):
        symbols = _LAST_FAILED_SYMBOL.findall(log)
        cause = _from_error(symbols[-1]) if symbols else Failure(NO_CLUE, recognised=False)
        return Failure(NOTHING_FETCHED.format(cause=cause.text), cause.recognised)
    if found := _NOT_PUBLISHED.search(log):
        return Failure(NOT_PUBLISHED.format(day=next(filter(None, found.groups()))))
    if found := _NOT_TRADING_DAY.search(log):
        return Failure(NOT_TRADING_DAY.format(day=found.group(1)))
    if exit_code is None:
        return Failure(VANISHED)
    if exit_code < 0:
        return Failure(KILLED)
    # sys.exit("…") 的话总在最后一行；进度行也含中文，但那不是原因。
    last = _last_nonempty(log)
    if _CHINESE.search(last) and not last.startswith("["):
        return Failure(last, recognised=False)
    return Failure(NO_CLUE, recognised=False)
