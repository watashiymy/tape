"""面板起进程只认这里的白名单。不能把 --config 加进来：那等于开放任意路径读取。"""
from __future__ import annotations

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from quant.runner import progress
from quant.strategy import REGISTRY

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LIMIT_MAX = 10000
TRIAL_LIMIT = 300


@dataclass(frozen=True)
class Param:
    name: str
    flag: str
    kind: str
    label: str
    choices: tuple[str, ...] = ()
    max_value: int | None = None


@dataclass(frozen=True)
class Job:
    name: str
    label: str
    script: str
    params: tuple[Param, ...]
    parser: Callable[..., progress.Progress]
    result_kind: str


def _bad(spec: Param, value, why: str) -> ValueError:
    return ValueError(f"{spec.label}（{spec.flag}）非法: {value!r} —— {why}")


def _as_int(spec: Param, value) -> str:
    # bool 也是 int：不挡的话 True 会变成 --limit 1。
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad(spec, value, "必须是整数")
    if isinstance(value, float) and not value.is_integer():
        raise _bad(spec, value, "必须是整数")
    n = int(value)
    if n < 1:
        raise _bad(spec, value, "必须是正整数")
    if spec.max_value is not None and n > spec.max_value:
        raise _bad(spec, value, f"不得超过 {spec.max_value}")
    return str(n)


def _as_date(spec: Param, value) -> str:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        value = value.isoformat()
    if not isinstance(value, str):
        raise _bad(spec, value, "必须是 YYYY-MM-DD 字符串或 date")
    if not _DATE_RE.fullmatch(value):
        raise _bad(spec, value, "必须形如 YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as e:
        raise _bad(spec, value, f"不是合法日期（{e}）") from e
    return value


def _as_choice(spec: Param, value) -> str:
    if not isinstance(value, str) or value not in spec.choices:
        raise _bad(spec, value, f"只能取 {list(spec.choices)}")
    return value


def _as_flag(spec: Param, value) -> bool:
    if not isinstance(value, bool):
        raise _bad(spec, value, "只能是 True/False")
    return value


_VALIDATORS = {"int": _as_int, "date": _as_date, "choice": _as_choice}

# 键名不能改：状态文件 runs/<键>.json 和日志都用它命名，改了就找不到上一次的运行记录。
JOBS: dict[str, Job] = {
    "market_scan": Job(
        name="market_scan", label="全市场扫描",
        script=str(SCRIPTS / "run_market_scan.py"),
        params=(
            Param("limit", "--limit", "int", "只扫前 N 只", max_value=LIMIT_MAX),
            Param("date", "--date", "date", "基准交易日"),
        ),
        parser=progress.parse_market_scan, result_kind="scan_csv"),
    "daily_signal": Job(
        name="daily_signal", label="信号跟踪",
        script=str(SCRIPTS / "run_daily_signal.py"),
        params=(
            Param("date", "--date", "date", "基准交易日"),
        ),
        parser=progress.parse_daily_signal, result_kind="signal_csv"),
    "backtest": Job(
        name="backtest", label="回测",
        script=str(SCRIPTS / "run_backtest.py"),
        params=(
            Param("strategy", "--strategy", "choice", "策略",
                  choices=tuple(REGISTRY)),
            Param("refresh", "--refresh", "flag", "重新下载全部行情"),
        ),
        parser=progress.parse_backtest, result_kind="backtest_run"),
    "market_breadth": Job(
        name="market_breadth", label="更新收盘数据",
        script=str(SCRIPTS / "run_market_breadth.py"),
        params=(),
        parser=progress.parse_market_breadth, result_kind="market_breadth"),
}


def build_argv(job_name: str, params: dict | None = None) -> list[str]:
    job = JOBS.get(job_name)
    if job is None:
        raise ValueError(f"未知任务: {job_name!r}，只能是 {list(JOBS)}")
    given = dict(params or {})
    specs = {p.name: p for p in job.params}
    unknown = sorted(set(given) - set(specs))
    if unknown:
        raise ValueError(
            f"{job.label}不接受这些参数: {unknown}（允许的只有 {list(specs) or '无'}）")
    argv = _head(job)
    for spec in job.params:
        if spec.name not in given or given[spec.name] is None:
            continue
        value = given[spec.name]
        if spec.kind == "flag":
            if _as_flag(spec, value):
                argv.append(spec.flag)
            continue
        argv += [spec.flag, _VALIDATORS[spec.kind](spec, value)]
    return argv


def _head(job: Job) -> list[str]:
    # -u 不能省：输出写进文件时是块缓冲，面板上的日志会一直空白。
    return [sys.executable, "-u", job.script]


def parse_argv(job_name: str, argv: list[str]) -> dict:
    """重跑必须走 build_argv(parse_argv(...))：状态文件手工改得动，把里面的 argv 直接交给 Popen 就绕过了白名单。"""
    job = JOBS.get(job_name)
    if job is None:
        raise ValueError(f"未知任务: {job_name!r}，只能是 {list(JOBS)}")
    if not isinstance(argv, (list, tuple)):
        raise ValueError(f"argv 不是列表（是 {type(argv).__name__}），拒绝重跑")
    argv = list(argv)
    head = _head(job)
    if argv[:3] != head:
        raise ValueError(f"argv 头部与本任务不符（期望 {head}，实际 {argv[:3]}），拒绝重跑")
    by_flag = {p.flag: p for p in job.params}
    out: dict = {}
    i = 3
    while i < len(argv):
        spec = by_flag.get(argv[i])
        if spec is None:
            raise ValueError(f"argv 里有不在白名单的开关: {argv[i]!r}，拒绝重跑")
        if spec.kind == "flag":
            out[spec.name] = True
            i += 1
            continue
        if i + 1 >= len(argv):
            raise ValueError(f"{spec.flag} 缺少取值，拒绝重跑")
        raw = argv[i + 1]
        out[spec.name] = _to_int_or_raw(raw) if spec.kind == "int" else raw
        i += 2
    return out


def _to_int_or_raw(raw: str):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return raw
