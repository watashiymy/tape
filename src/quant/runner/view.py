from __future__ import annotations

from datetime import date, datetime

from quant.runner import failure, jobs, process
from quant.runner.jobs import JOBS
from quant.runner.process import FAILED, RUNNING, STOPPED, SUCCESS, RunState
from quant.runner.progress import CRASHED, DONE, ERROR, Progress
from quant.strategy import strategy_label

# 对应 app/theme.py 里的 .qd-pill-* 类名：对不上的 theme.pill 会当成 idle 显示成灰色，不报错。
PILL_RUNNING, PILL_SUCCESS, PILL_FAILED, PILL_IDLE = (
    "running", "success", "failed", "idle")
IDLE_TEXT = "空闲"
UNKNOWN_TEXT = "任务状态未知"
_PILLS = {RUNNING: ("运行中", PILL_RUNNING), SUCCESS: ("成功", PILL_SUCCESS),
          FAILED: ("失败", PILL_FAILED), STOPPED: ("已停止", PILL_IDLE)}

# 拉清单、写回测报告都会正常地安静两三分钟，不能再小；也要小于 process.LOG_STALE_S，
# 否则面板重启过的话，任务会先被改判成失败，这句提示永远轮不到出场。
NO_PROGRESS_S = 300.0

_END_PHASES = {SUCCESS: DONE, FAILED: "失败", STOPPED: "已停止"}
_LOG_TERMINAL = (DONE, CRASHED)


def status_pill(state: RunState | None) -> tuple[str, str]:
    if state is None:
        return IDLE_TEXT, PILL_IDLE
    text, kind = _PILLS.get(state.status, (state.status, PILL_IDLE))
    if state.status == FAILED and state.exit_code is not None:
        text += f"（退出码 {state.exit_code}）"
    return text, kind


def human_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    total = max(0, round(seconds))
    if total < 60:
        return f"{total} 秒"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {sec} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours:,} 小时 {minutes} 分"


def human_eta(seconds: float | None) -> str:
    if not seconds or seconds < 0:
        return ""
    if round(seconds) < 60:
        return "不到 1 分钟"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"约 {minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    return f"约 {hours} 小时 {minutes} 分钟"


def progress_ratio(p: Progress) -> float | None:
    if p.current is None or not p.total or p.total < 0:
        return None
    return min(1.0, max(0.0, p.current / p.total))


def _phase(p: Progress, status: str) -> str:
    """任务结束后不能再用日志解析出的阶段：被停掉的扫描会一直停在「扫描中」。"""
    if status == RUNNING or p.phase in _LOG_TERMINAL:
        return p.phase
    return _END_PHASES.get(status, p.phase)


def progress_lines(p: Progress, elapsed_s: float | None = None, *,
                   status: str) -> tuple[str, str]:
    """elapsed_s 是从启动算起的总时长，不能传 p.elapsed_s：那是日志里的耗时，不含拉清单的几分钟。"""
    head = [_phase(p, status)]
    ratio = progress_ratio(p)
    if ratio is not None:
        head.append(f"{p.current:,}/{p.total:,}（{ratio:.0%}）")
    detail: list[str] = []
    if elapsed_s is not None:
        detail.append(f"已用 {human_duration(elapsed_s)}")
    eta = human_eta(p.eta_s) if status == RUNNING else ""
    if eta:
        detail.append(f"预计剩余{eta}")
    detail += [f"{k} {v}" for k, v in p.extras.items() if k != ERROR]
    return "，".join(head), "，".join(detail)


def elapsed_seconds(state: RunState, now: datetime | None = None) -> float | None:
    try:
        start = datetime.fromisoformat(state.started_at)
    except (TypeError, ValueError):
        return None
    end = None
    if state.status != RUNNING and state.finished_at:
        try:
            end = datetime.fromisoformat(state.finished_at)
        except (TypeError, ValueError):
            end = None
    # finished_at 是面板发现任务结束的时刻，隔了很久才发现的会多算；任务最后一次写日志不会晚于它真正结束。
    # 手动停的不算在内：停的时刻是准的，而停之前日志可能已经安静了几分钟。
    if end is not None and state.status != STOPPED:
        last = process.last_output_at(state)
        if last is not None:
            end = min(end, last)
    return max(0.0, ((end or now or datetime.now()) - start).total_seconds())


def why_failed(state: RunState, log: str | None = None) -> str:
    """这次任务为什么没成，一句中文；还在跑或者已经成功时返回空串。log 不传就读状态里记的那份日志。"""
    if state.status == STOPPED:
        return failure.STOPPED_BY_USER
    found = failure_of(state, log)
    return found.text if found else ""


def failure_of(state: RunState, log: str | None = None) -> failure.Failure | None:
    if state.status != FAILED:
        return None
    return failure.diagnose(process.read_log(state) if log is None else log, state.exit_code)


def no_progress_note(state: RunState) -> str:
    if state.status != RUNNING:
        return ""
    quiet = process.quiet_seconds(state)
    if quiet < NO_PROGRESS_S:
        return ""
    return (f"已经 {int(quiet // 60)} 分钟没有新进展，可能卡住了。"
            f"再等几分钟还不动，就点「停止」重新开始。")


def started_text(state: RunState, today: date) -> str:
    try:
        at = datetime.fromisoformat(state.started_at)
    except (TypeError, ValueError):
        return ""
    return f"今天 {at:%H:%M}" if at.date() == today else f"{at:%Y-%m-%d %H:%M}"


def finished_on(state: RunState, day: date) -> bool:
    """finished_at 是面板第一次发现任务结束的时刻，不是进程退出的时刻：隔夜跑完、早上才打开的，算今天的。"""
    try:
        return datetime.fromisoformat(state.finished_at).date() == day
    except (TypeError, ValueError):
        return False


def job_label(name: str) -> str:
    if name == process.CHAIN:
        return "更新"
    return JOBS[name].label if name in JOBS else name


def start_button_state(busy: str | None, job_name: str) -> tuple[bool, str]:
    if busy is None:
        return False, ""
    return True, f"「{job_label(busy)}」正在运行，同时只能跑一个任务"


def bar_follow_up(busy: str | None, status: str | None) -> tuple[str, str] | None:
    if busy is not None:
        if status == RUNNING:
            return "console", "去「任务控制台」看实时日志"
        return "console", "去「任务控制台」看进度与日志"
    if status in (FAILED, STOPPED):
        return "console", "去「任务控制台」看上次的日志"
    return None


_NO_OUTPUT_NOTES = {
    "market_scan": ("本次**没有保存任何结果**：结果要整轮跑完才会写入文件，上面那些计数都没有保存下来。"
                    "「信号」页看到的仍是上一次的结果（注意清单左上角的日期）。"
                    "重跑会从第 1 只开始、不会接着跑，耗时与完整跑一遍相同。"),
    "daily_signal": "本次**没有保存任何结果**。「信号」页看到的仍是上一次的结果（注意清单左上角的日期）。",
    "backtest": "本次**没有保存任何结果**。「回测报告」里看到的仍是上一次的结果。",
}


def no_output_note(p: Progress, *, status: str, job_name: str) -> str:
    # 收盘数据是补一天存一天的，停在半路也不会丢。
    if status not in (STOPPED, FAILED) or p.outputs or job_name == "market_breadth":
        return ""
    return _NO_OUTPUT_NOTES.get(job_name, "本次**没有保存任何结果**。")


def _param_parts(job_name: str, values: dict) -> list[str]:
    parts = []
    for spec in JOBS[job_name].params:
        got = values.get(spec.name)
        if got is None or got is False:
            continue
        name = spec.label.split("（")[0].strip()
        if spec.kind == "flag":
            parts.append(name)
        elif spec.kind == "choice":
            parts.append(f"{name} = {strategy_label(got)}")
        else:
            parts.append(f"{name} = {jobs.param_text(spec, got)}")
    return parts


def params_summary(job_name: str, values: dict) -> str:
    return "、".join(_param_parts(job_name, values))


def rerun_hint(job_name: str, argv: list[str]) -> str:
    job = JOBS.get(job_name)
    if job is None:  # pragma: no cover
        return ""
    try:
        values = jobs.parse_argv(job_name, argv)
    except ValueError:
        return "上次那条命令行已被改坏（点下去会被拒绝）。用上面的控件重新起一次。"
    return "沿用上次参数：" + (params_summary(job_name, values) or "全部留空（默认）")
