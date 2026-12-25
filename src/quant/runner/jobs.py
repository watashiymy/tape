"""面板起进程只认这里的白名单。不能把 --config 加进来：那等于开放任意路径读取。"""
from __future__ import annotations

import math
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from quant.config import AtrStopCfg, TrendFilterCfg
from quant.runner import progress
from quant.strategy import REGISTRY, param_defaults, param_label, strategy_label
from quant.universe import normalize_universe

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LIMIT_MAX = 10000
TRIAL_LIMIT = 300
SYMBOLS_MAX = 50
OFF = "off"

_NAME_RE = re.compile(r"\A[a-z][a-z0-9_]*\Z")
_INT_RE = re.compile(r"\A-?[0-9]{1,9}\Z")
_NUMBER_RE = re.compile(r"\A-?[0-9]{1,9}(\.[0-9]{1,6})?\Z")
_MAINBOARD_RE = re.compile(r"\A(60|00)[0-9]{4}\Z")


@dataclass(frozen=True)
class Param:
    name: str
    flag: str
    kind: str
    label: str
    choices: tuple[str, ...] = ()
    max_value: int | None = None
    on_console: bool = True


@dataclass(frozen=True)
class Job:
    name: str
    label: str
    script: str
    params: tuple[Param, ...]
    parser: Callable[..., progress.Progress]
    result_kind: str
    check: Callable[[dict], None] | None = None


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


def _number_text(spec: Param, value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _bad(spec, value, "必须是数字")
    text = str(value)
    if not _NUMBER_RE.match(text):
        raise _bad(spec, value, "整数部分最多 9 位、小数最多 6 位")
    return text


def _number(text: str) -> int | float:
    if not _NUMBER_RE.match(text):
        raise ValueError(f"不是数字: {text!r}")
    return int(text) if _INT_RE.match(text) else float(text)


def _as_strategy_params(spec: Param, value) -> str:
    if not isinstance(value, dict) or not value:
        raise _bad(spec, value, "必须是一组「名称: 数值」")
    for name in value:
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise _bad(spec, name, "参数名不合法")
    return ",".join(f"{name}={_number_text(spec, v)}" for name, v in value.items())


def parse_strategy_params(text: str) -> dict:
    out: dict = {}
    for part in text.split(","):
        name, eq, raw = part.partition("=")
        if not eq or not _NAME_RE.match(name) or name in out:
            raise ValueError(f"策略参数写法不对: {part!r}，应形如 fast=10,slow=60")
        out[name] = _number(raw)
    return out


def _as_trend_filter(spec: Param, value) -> str:
    if not isinstance(value, TrendFilterCfg):
        raise _bad(spec, value, "只能是趋势过滤的设置")
    return _number_text(spec, value.n) if value.enabled else OFF


def parse_trend_filter(text: str) -> TrendFilterCfg:
    if text == OFF:
        return TrendFilterCfg(enabled=False)
    return TrendFilterCfg(enabled=True, n=_number(text))


def _as_atr_stop(spec: Param, value) -> str:
    if not isinstance(value, AtrStopCfg):
        raise _bad(spec, value, "只能是 ATR 止损的设置")
    if not value.enabled:
        return OFF
    return f"{_number_text(spec, value.n)},{_number_text(spec, value.k)}"


def parse_atr_stop(text: str) -> AtrStopCfg:
    if text == OFF:
        return AtrStopCfg(enabled=False)
    n, comma, k = text.partition(",")
    if not comma:
        raise ValueError(f"ATR 止损写法不对: {text!r}，应形如 20,3.0 或 {OFF}")
    return AtrStopCfg(enabled=True, n=_number(n), k=_number(k))


def _as_symbols(spec: Param, value) -> str:
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise _bad(spec, value, "必须是一组股票代码")
    try:
        symbols = normalize_universe(value)
    except (TypeError, ValueError) as e:
        raise _bad(spec, value, str(e)) from e
    outside = [s for s in symbols if not _MAINBOARD_RE.match(s)]
    if outside:
        raise _bad(spec, outside, "只支持沪深主板（60 或 00 开头）")
    if len(symbols) > SYMBOLS_MAX:
        raise _bad(spec, f"{len(symbols)} 只", f"最多 {SYMBOLS_MAX} 只")
    return ",".join(symbols)


def parse_symbols(text: str) -> tuple[str, ...]:
    return tuple(text.split(","))


def check_backtest(given: dict) -> None:
    if given.get("default_pool") and given.get("symbols") is not None:
        raise ValueError("「默认池子」和「股票」只能选一个")
    start, end = (str(given[k]) if given.get(k) else None for k in ("start", "end"))
    if start and start > date.today().isoformat():
        raise ValueError(f"起始日 {start} 还没有到")
    if start and end and start >= end:
        raise ValueError(f"起始日 {start} 要早于截止日 {end}")
    params = given.get("params")
    if params is None:
        return
    strategy = given.get("strategy")
    if strategy is None:
        raise ValueError("改策略参数时要指定是哪个策略")
    names = param_defaults(strategy)
    if set(params) != set(names):
        raise ValueError(f"{strategy_label(strategy)}的参数要写全，且只能是 {list(names)}，"
                         f"实际是 {list(params)}")
    REGISTRY[strategy](**params)


def strategy_params_text(params: dict) -> str:
    return "、".join(f"{param_label(name)} {value}" for name, value in params.items())


def trend_filter_text(cfg: TrendFilterCfg) -> str:
    return f"{cfg.n} 日" if cfg.enabled else "关"


def atr_stop_text(cfg: AtrStopCfg) -> str:
    return f"{cfg.n} 日 × {cfg.k:g}" if cfg.enabled else "关"


_TEXTS = {"strategy_params": strategy_params_text, "trend_filter": trend_filter_text,
          "atr_stop": atr_stop_text, "symbols": "、".join}


def param_text(spec: Param, value) -> str:
    return _TEXTS.get(spec.kind, str)(value)


_VALIDATORS = {"int": _as_int, "date": _as_date, "choice": _as_choice,
               "strategy_params": _as_strategy_params, "trend_filter": _as_trend_filter,
               "atr_stop": _as_atr_stop, "symbols": _as_symbols}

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
            Param("params", "--params", "strategy_params", "参数", on_console=False),
            Param("trend_filter", "--trend-filter", "trend_filter", "趋势过滤", on_console=False),
            Param("atr_stop", "--atr-stop", "atr_stop", "ATR 止损", on_console=False),
            Param("default_pool", "--default-pool", "flag", "默认池子", on_console=False),
            Param("symbols", "--symbols", "symbols", "股票", on_console=False),
            Param("start", "--start", "date", "起始日", on_console=False),
            Param("end", "--end", "date", "截止日", on_console=False),
        ),
        parser=progress.parse_backtest, result_kind="backtest_run", check=check_backtest),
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
    if job.check is not None:
        job.check(given)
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
    if not all(isinstance(a, str) for a in argv):
        raise ValueError("argv 里有不是文字的内容，拒绝重跑")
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
        out[spec.name] = _PARSERS[spec.kind](raw) if spec.kind in _PARSERS else raw
        i += 2
    return out


def _to_int_or_raw(raw: str):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return raw


_PARSERS = {"int": _to_int_or_raw, "strategy_params": parse_strategy_params,
            "trend_filter": parse_trend_filter, "atr_stop": parse_atr_stop,
            "symbols": parse_symbols}
