from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

import autorun_ui
import guide
import pool
import stops_ui
import theme
import ui
from quant.report import fmt
from quant.runner import jobs, process, progress, steps, view
from quant.strategy import strategy_label


def _param_widgets(job: jobs.Job) -> dict:
    values: dict = {}
    for spec in job.params:
        if not spec.on_console:
            continue
        key = f"{job.name}_{spec.name}"
        tip = guide.PARAM_HELP[(job.name, spec.name)]
        if spec.kind == "int":
            values[spec.name] = st.number_input(
                spec.label, min_value=1, max_value=spec.max_value, value=None,
                step=1, key=key, help=tip,
                placeholder=guide.CONSOLE_PARAM_PLACEHOLDER.get((job.name, spec.name)))
        elif spec.kind == "date":
            values[spec.name] = st.date_input(spec.label, value=None, key=key,
                                              help=tip)
        elif spec.kind == "choice":
            picked = st.selectbox(spec.label, ("全部", *spec.choices), key=key,
                                  format_func=strategy_label, help=tip)
            values[spec.name] = None if picked == "全部" else picked
        elif spec.kind == "flag":
            values[spec.name] = st.checkbox(spec.label, value=False, key=key,
                                            help=tip)
        else:
            raise ValueError(f"控制台不会画 {spec.kind!r} 类型的参数（{job.name}.{spec.name}）")
    return values


def _result_table(path_str: str, config: dict, color_columns: tuple[str, ...],
                  prepare) -> None:
    try:
        df = pd.read_csv(ui.resolve(path_str), dtype={"symbol": str})
    except (ValueError, OSError):
        st.warning("结果暂时读不出来，可能还在写入；稍后刷新试试。")
        return
    ui.data_table(prepare(df), config, "当次无新信号",
                  color_columns=color_columns)


def _result_scan(path_str: str) -> None:
    st.html(theme.section("本次扫描结果", ui.scan_scope_pill(ui.resolve(path_str)),
                          help=guide.TABLE_HINTS["scan"]))
    _result_table(path_str, fmt.scan_column_config(), ui.SCAN_COLOR_COLUMNS,
                  lambda df: fmt.scan_display(fmt.merge_strategies(df)))


def _result_signal(path_str: str) -> None:
    names = ui.symbol_names()
    _result_table(path_str, fmt.signal_column_config(), ui.SIGNAL_COLOR_COLUMNS,
                  lambda df: fmt.for_display(fmt.with_names(df, names)))
    for row in stops_ui.breach_rows():
        ui.notice_row(*row)


def _result_metrics(dir_str: str) -> None:
    try:
        metrics = json.loads((ui.resolve(dir_str) / "metrics.json").read_text(encoding="utf-8"))
        if not isinstance(metrics, dict):
            raise ValueError("指标文件不是一组指标")
    except (ValueError, OSError):
        st.warning("结果暂时读不出来，可能还在写入；稍后刷新试试。")
        return
    run = ui.resolve(dir_str)
    runs = ui.list_runs()
    st.caption(ui.run_titles(runs if run in runs else [run, *runs])[run])
    ui.metric_grid(metrics)


_RESULT_RENDERERS = {"scan_csv": _result_scan, "signal_csv": _result_signal,
                     "backtest_run": _result_metrics}


def _card_title(job: jobs.Job, pill_html: str = "") -> None:
    st.html(theme.task_head(job.label, pill_html, help=guide.JOB_HELP[job.name],
                            help_wide=True))


def _log_tail(text: str) -> None:
    # st.code 自己定高时从头显示；套一层定高的 autoscroll 容器才会停在最后一行，最新进度和报错的结论都在那里。
    with st.container(height=ui.LOG_BOX_HEIGHT, autoscroll=True, border=False):
        st.code(text or guide.CONSOLE_LOG_EMPTY, language="text", height="content")


def _log_full(text: str) -> None:
    st.code(text or guide.CONSOLE_LOG_EMPTY, language="text", height=ui.LOG_BOX_HEIGHT)


def _folded(state: process.RunState) -> bool:
    """成功的，和不是今天的：只留一行「上次运行」，日志收起来。"""
    return state.status == process.SUCCESS or not (
        state.status == process.RUNNING or view.finished_on(state, date.today()))


def _last_run(state: process.RunState, *parts: str) -> None:
    said = "，".join(x for x in (view.started_text(state, date.today()), *parts) if x)
    st.caption(guide.CONSOLE_LAST_RUN.format(summary=said))


def _run_panel(job: jobs.Job, state: process.RunState, log: str,
               prog: progress.Progress) -> None:
    lost = view.no_output_note(prog, status=state.status, job_name=job.name)
    folded = _folded(state)
    if folded and lost:
        prog = replace(prog, extras={})
    head, detail = view.progress_lines(prog, view.elapsed_seconds(state),
                                       status=state.status)
    ratio = view.progress_ratio(prog)
    found = view.failure_of(state, log)
    if folded:
        _last_run(state, head, detail, guide.CONSOLE_NOT_SAVED if lost else "")
        if found:
            st.html(theme.notice(found.text))
        return
    if state.status == process.RUNNING:
        detail = ui.running_row(state, prog, stop_key=f"stop_{job.name}")
        if detail:
            st.caption(detail)
    else:
        if found:
            st.html(theme.notice(found.text))
        if ratio is not None:
            st.progress(ratio, text=head)
            _last_run(state, detail)
        else:
            _last_run(state, head, detail)
        if lost:
            st.caption(lost)
        if not log:
            return
    if not (found and found.recognised):
        _log_tail(progress.tail(log, ui.LOG_TAIL_LINES))
    with st.expander(guide.CONSOLE_FULL_LOG, type="compact"):
        _log_full(log)


def _render_card(job_name: str) -> str | None:
    with st.container(border=True):
        return _card_body(jobs.JOBS[job_name])


def _rerun_row(name: str, state: process.RunState | None, disabled: bool) -> None:
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        st.caption(view.rerun_hint(name, state.argv) if state is not None
                   else guide.CONSOLE_RERUN_NEVER)
        rerun = st.button(guide.CONSOLE_RERUN, key=f"rerun_{name}", type="tertiary",
                          icon=":material/replay:", disabled=disabled or state is None)
    if rerun:
        ui.rerun_job(name, state)


def _card_body(job: jobs.Job) -> str | None:
    name = job.name
    try:
        state = process.read_state(name, ui.RUNS_DIR)
        busy = process.any_running(ui.RUNS_DIR)
    except RuntimeError as e:
        _card_title(job)
        st.error(str(e))
        return ui.BUSY_UNKNOWN
    running = state is not None and state.status == process.RUNNING
    disabled, notice = view.start_button_state(busy, name)

    title_col, action_col = st.columns([1, 1], vertical_alignment="center")
    with title_col:
        _card_title(job, theme.pill(*view.status_pill(state)))
    trial = False
    with action_col.container(horizontal=True, horizontal_alignment="right"):
        if name == "market_scan":
            trial = st.button(guide.CONSOLE_TRIAL_LABEL, key=f"trial_{name}",
                              disabled=disabled, help=guide.CONSOLE_TRIAL_HELP)
        start = st.button(guide.CONSOLE_START[name], key=f"start_{name}", type="primary",
                          icon=":material/play_arrow:", disabled=disabled,
                          help=guide.CONSOLE_START_HELP[name])

    status_text = ""
    try:
        status_text = ui.step_text(name)
    except RuntimeError as e:
        st.warning(str(e))
    if status_text:
        st.html(theme.task_meta("", guide.CONSOLE_STATUS_KEY, status_text))
    if notice and not running:
        st.caption(notice)

    # 先占好位置、后填内容：点击要在参数一到手就处理。等整张卡片渲染完再处理的话，
    # 中间任何一处出错，这次点击就悄悄丢了。
    notes = st.container()
    panel = st.container()
    params: dict = {}
    # 没有参数的任务不画「更多选项」：里面只剩一个和「开始」一样的重跑。
    if job.params:
        options = st.expander(guide.CONSOLE_OPTIONS, type="compact")
        with options:
            params = _param_widgets(job)

    with notes:
        if summary := view.params_summary(name, params):
            st.caption(guide.CONSOLE_PARAMS_SET.format(summary=summary))
        if start:
            ui.start_job(name, params)
        if trial:
            ui.start_job(name, {**params, "limit": jobs.TRIAL_LIMIT})

    if job.params:
        with options:
            _rerun_row(name, state, disabled)

    if state is None:
        return busy
    log = process.read_log(state)
    prog = job.parser(log)
    with panel:
        _run_panel(job, state, log, prog)
    if log and _folded(state):
        # 失败原因里让人去看「完整日志」，名字要对得上。
        failed = state.status == process.FAILED
        with st.expander(guide.CONSOLE_FULL_LOG if failed else guide.CONSOLE_LOG, type="compact"):
            _log_full(log)
    if state.status == process.SUCCESS and prog.outputs:
        with st.expander(guide.CONSOLE_RESULT, type="compact",
                         expanded=view.finished_on(state, date.today())):
            for out in prog.outputs:
                _RESULT_RENDERERS[job.result_kind](out)
    return busy


@st.fragment(run_every=ui.AUTO_REFRESH_S)
def _card_live(job_name: str, was_busy: str) -> None:
    if ui.busy_changed(_render_card(job_name), was_busy):
        st.rerun()


@st.fragment
def _card_idle(job_name: str, was_busy: str) -> None:
    _render_card(job_name)


def _card_for(busy: str | None):
    return _card_live if busy else _card_idle


_PIPELINE = ("market_scan", "daily_signal")
_MARKET = ("market_breadth",)
_TOOLS = ("backtest",)


def _check_roster() -> None:
    placed = set(_PIPELINE) | set(_MARKET) | set(_TOOLS)
    if placed != set(jobs.JOBS):
        raise RuntimeError(
            f"控制台排班与 jobs.JOBS 对不上：漏了 {sorted(set(jobs.JOBS) - placed)}，"
            f"多了 {sorted(placed - set(jobs.JOBS))}")


def _first_run_callout() -> None:
    if process.has_ever_run(ui.RUNS_DIR, _PIPELINE + _TOOLS):
        return
    tip, link = st.columns([4, 1], vertical_alignment="center")
    tip.html(theme.callout(guide.CONSOLE_FIRST_RUN))
    with link.container(horizontal=True, horizontal_alignment="right"):
        st.page_link(ui.page_ref("guide"), label=guide.CONSOLE_FIRST_RUN_LINK,
                     icon=":material/menu_book:")


def _manual_step_strip() -> None:
    try:
        symbols = pool.current(ui.CONFIG_PATH)
    except pool.CONFIG_ERRORS:
        symbols = None
    status = steps.pool_status(symbols)
    text, links = st.columns([3, 2], vertical_alignment="center")
    text.html(theme.manual_row("人工步骤", f"加进信号池：{status.text}"))
    with links.container(horizontal=True, horizontal_alignment="right"):
        st.page_link(ui.page_ref("signals"), label="去看扫描结果",
                     icon=":material/notifications:", help="到「信号」页看最近一次扫描的结果")
        st.page_link(ui.page_ref("universe"), label="去增删信号池",
                     icon=":material/list:", help=guide.PIPELINE_MANUAL_HELP)


def page_console() -> None:
    _check_roster()
    ui.page_head("任务控制台")
    try:
        busy = process.any_running(ui.RUNS_DIR)
    except RuntimeError as e:
        st.error(str(e))
        busy = None
    card = _card_for(busy)
    _first_run_callout()

    st.html(theme.section("每日流水线"))
    autorun_ui.card()
    card(_PIPELINE[0], busy or "")
    st.html(theme.rail())
    _manual_step_strip()
    st.html(theme.rail())
    card(_PIPELINE[1], busy or "")
    for name in _MARKET:
        card(name, busy or "")

    st.html(theme.section("研究工具"))
    for name in _TOOLS:
        card(name, busy or "")
