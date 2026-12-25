from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import streamlit as st

import guide
import pool
import theme
import ui
from quant.config import AtrStopCfg, Settings, TrendFilterCfg, load_default_universe, load_settings
from quant.data import symbols as listing
from quant.report import fmt
from quant.runner import jobs, process, view
from quant.strategy import REGISTRY, param_defaults, param_label, strategy_label
from quant.universe import SYMBOL_RE

_KEY = "bt_form"
_ALL = "all"
_OVERLAY_LABELS = {"trend_filter.n": "趋势过滤的均线天数", "atr_stop.n": "ATR 止损的天数",
                   "atr_stop.k": "ATR 止损的倍数"}
# 沪深300 从 2005 年才有。不给下限的话，date_input 只能选到十年前。
_EARLIEST = date(2005, 1, 1)


@st.fragment
def render() -> None:
    with st.expander(guide.RUNS_FORM_TITLE, key=_KEY):
        try:
            settings = load_settings(ui.CONFIG_PATH)
            default_pool = load_default_universe(ui.CONFIG_PATH)
        except pool.CONFIG_ERRORS:
            st.warning(guide.RUNS_FORM_NO_CONFIG)
            return
        _form(settings, default_pool)


def _key(name: str) -> str:
    return f"{_KEY}_{name}"


def _config_params(settings: Settings, strategy: str) -> dict:
    return {**param_defaults(strategy), **settings.strategies[strategy]}


def _editable(params: dict) -> bool:
    return bool(params) and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                for v in params.values())


def _initial(settings: Settings) -> dict:
    trend, atr = settings.overlays.trend_filter, settings.overlays.atr_stop
    values = {"strategy": next(iter(settings.strategies), _ALL), "pool": "pool", "symbols": "",
              "from": None, "to": None,
              "trend_on": trend.enabled, "trend_n": trend.n,
              "atr_on": atr.enabled, "atr_n": atr.n, "atr_k": float(atr.k)}
    for strategy in settings.strategies:
        params = _config_params(settings, strategy)
        if _editable(params):
            for name, value in params.items():
                is_float = isinstance(value, float) or isinstance(param_defaults(strategy)[name], float)
                values[f"{strategy}_{name}"] = float(value) if is_float else value
    return values


def _reset(values: dict) -> None:
    for name, value in values.items():
        st.session_state[_key(name)] = value


def _number(name: str, label: str, *, disabled: bool = False) -> int | float:
    is_float = isinstance(st.session_state[_key(name)], float)
    # 不能写 value=None：那会多出一个清除按钮，1024 宽下把两位数挤得只剩一位。
    value = st.number_input(label, key=_key(name), step=0.1 if is_float else 1,
                            format="%.2f" if is_float else "%d", disabled=disabled,
                            persist_state="session")
    return round(value, 6) if isinstance(value, float) else value


def _form(settings: Settings, default_pool: tuple[str, ...]) -> None:
    initial = _initial(settings)
    for name, value in initial.items():
        st.session_state.setdefault(_key(name), value)

    st.html(theme.subhead(guide.RUNS_FORM_HEAD, help=guide.RUNS_FORM_HELP))
    left, right = st.columns([1, 2])
    strategy = left.selectbox(
        "策略", (*settings.strategies, _ALL), key=_key("strategy"), persist_state="session",
        format_func=lambda k: guide.RUNS_FORM_ALL if k == _ALL else strategy_label(k))
    counts = {"pool": len(settings.universe), "default": len(default_pool), "custom": 0}
    source = right.radio("股票", list(guide.RUNS_FORM_POOLS), key=_key("pool"), horizontal=True,
                         persist_state="session",
                         format_func=lambda k: guide.RUNS_FORM_POOLS[k].format(n=counts[k]))
    text = ""
    if source == "custom":
        text = st.text_area(guide.RUNS_FORM_SYMBOLS, key=_key("symbols"), height=68,
                            placeholder=guide.RUNS_FORM_SYMBOLS_PLACEHOLDER,
                            help=guide.RUNS_FORM_SYMBOLS_HELP, persist_state="session")

    errors: list[str] = []
    given: dict = {}
    _span(settings, given)
    if strategy != _ALL:
        given["strategy"] = strategy
        _strategy_params(settings, strategy, given, errors)
    _overlays(settings, given, errors)
    picked = ""
    if source == "default":
        given["default_pool"] = True
    elif source == "custom":
        picked = _custom_symbols(text, {*settings.universe, *default_pool}, given, errors)
    if not errors:
        _check(lambda: jobs.build_argv("backtest", given), errors)

    disabled, notice = _start_state()
    with st.container(horizontal=True, horizontal_alignment="right"):
        st.button(guide.RUNS_FORM_RESET, key=_key("reset"), type="tertiary",
                  icon=":material/undo:", on_click=_reset, args=(initial,))
        start = st.button(guide.RUNS_FORM_START, key=_key("start"), type="primary",
                          icon=":material/play_arrow:", disabled=disabled,
                          help=guide.RUNS_FORM_START_HELP)
    # 提示都排在按钮下面：放上面的话，它们一出现就把按钮顶走。
    if start and errors:
        st.error("\n".join((guide.RUNS_FORM_FIX, *(f"- {e}" for e in errors))))
    elif errors:
        st.warning("\n".join(f"- {e}" for e in errors))
    elif start:
        ui.start_job("backtest", given)
    for line in (picked, notice):
        if line:
            st.caption(line)


def _start_state() -> tuple[bool, str | None]:
    try:
        return view.start_button_state(process.any_running(ui.RUNS_DIR), "backtest")
    except RuntimeError:
        return True, view.UNKNOWN_TEXT


def same_again(run: Path) -> dict | None:
    """按那次回测存下的设置拼出启动参数；没有存、或者现在已经不支持的，返回 None。"""
    snap, stamp = ui.run_snapshot(run), fmt.RUN_STAMP.search(run.name)
    strategy = run.name[:stamp.start()] if stamp else ""
    stocks = tuple(str(s) for s in snap.get("universe") or ())
    if strategy not in REGISTRY or not stocks:
        return None
    try:
        saved, overlays = snap.get("strategies") or {}, snap.get("overlays") or {}
        given = {"strategy": strategy,
                 "params": {**param_defaults(strategy), **(saved.get(strategy) or {})},
                 # 更早的回测没有存这两项，那时还没有它们，等于关着。
                 "trend_filter": TrendFilterCfg(**(overlays.get("trend_filter") or {})),
                 "atr_stop": AtrStopCfg(**(overlays.get("atr_stop") or {}))}
        if set(stocks) == set(load_default_universe(ui.CONFIG_PATH)):
            given["default_pool"] = True
        elif set(stocks) != set(load_settings(ui.CONFIG_PATH).universe):
            given["symbols"] = stocks
        given |= {name: day for name, day in (snap.get("range") or {}).items() if day}
        jobs.build_argv("backtest", given)
    except (*pool.CONFIG_ERRORS, TypeError, ValueError):
        return None
    return given


def again_button(given: dict | None) -> bool:
    return st.button(guide.RUNS_AGAIN, key=_key("again"), icon=":material/replay:",
                     disabled=given is None or _start_state()[0],
                     help=guide.RUNS_AGAIN_HELP if given else guide.RUNS_AGAIN_CANNOT)


def _plain(message: str) -> str:
    def label(name: str) -> str:
        return _OVERLAY_LABELS.get(name) or param_label(name)

    message = re.sub(r"参数 ([a-z_.0-9]+) ", lambda m: f"「{label(m.group(1))}」", message)
    return re.sub(r"[a-z][a-z_0-9]*", lambda m: param_label(m.group()), message) + "。"


def _check(build, errors: list[str]):
    try:
        return build()
    except (TypeError, ValueError) as e:
        errors.append(_plain(str(e)))
        return None


def _strategy_params(settings: Settings, strategy: str, given: dict, errors: list[str]) -> None:
    config = _config_params(settings, strategy)
    if not _editable(config):
        return
    columns = st.columns(4)
    params = {}
    for i, name in enumerate(config):
        with columns[i % 4]:
            params[name] = _number(f"{strategy}_{name}", param_label(name))
    if params != config:
        given["params"] = params
        _check(lambda: jobs.build_argv("backtest", {"strategy": strategy, "params": params}), errors)


def _span(settings: Settings, given: dict) -> None:
    # 比下面几行的格子宽：选了日期会多一个清除按钮，1024 宽下窄了就盖住「日」。
    a, b, _ = st.columns([3, 3, 2])
    limits = {"value": None, "min_value": _EARLIEST, "max_value": date.today(), "format": "YYYY-MM-DD",
              "persist_state": "session"}
    given["start"] = a.date_input(guide.RUNS_FORM_FROM, key=_key("from"),
                                  help=guide.RUNS_FORM_FROM_HELP.format(start=settings.start), **limits)
    given["end"] = b.date_input(guide.RUNS_FORM_TO, key=_key("to"), help=guide.RUNS_FORM_TO_HELP, **limits)


def _overlays(settings: Settings, given: dict, errors: list[str]) -> None:
    a, b, _, _ = st.columns(4, vertical_alignment="bottom")
    trend_on = a.toggle("趋势过滤", key=_key("trend_on"), persist_state="session")
    with b:
        trend_n = _number("trend_n", "均线天数", disabled=not trend_on)
    a, b, c, _ = st.columns(4, vertical_alignment="bottom")
    atr_on = a.toggle("ATR 止损", key=_key("atr_on"), persist_state="session")
    with b:
        atr_n = _number("atr_n", "波幅天数", disabled=not atr_on)
    with c:
        atr_k = _number("atr_k", "倍数", disabled=not atr_on)

    for name, on, build, current in (
            ("trend_filter", trend_on, lambda: TrendFilterCfg(True, trend_n), settings.overlays.trend_filter),
            ("atr_stop", atr_on, lambda: AtrStopCfg(True, atr_n, atr_k), settings.overlays.atr_stop)):
        if not on:
            if current.enabled:
                given[name] = type(current)(enabled=False)
        else:
            cfg = _check(build, errors)
            if cfg is not None and cfg != current:
                given[name] = cfg


def _custom_symbols(text: str, known: set[str], given: dict, errors: list[str]) -> str:
    codes = list(dict.fromkeys(c for c in re.split(r"[\s,，、;；]+", text or "") if c))
    if not codes:
        errors.append(guide.RUNS_FORM_NO_SYMBOLS)
        return ""
    before = len(errors)
    if bad := [c for c in codes if not SYMBOL_RE.match(c)]:
        errors.append(guide.RUNS_FORM_NOT_CODE.format(codes="、".join(bad)))
    good = [c for c in codes if c not in bad]
    if outside := [c for c in good if not c.startswith(("60", "00"))]:
        errors.append(guide.RUNS_FORM_NOT_MAINBOARD.format(codes="、".join(outside)))
    if (allowed := _listed()) is not None:
        missing = [c for c in good if c not in outside and c not in allowed | known]
        if missing:
            errors.append(guide.RUNS_FORM_NOT_LISTED.format(codes="、".join(missing)))
    if len(codes) > jobs.SYMBOLS_MAX:
        errors.append(guide.RUNS_FORM_TOO_MANY.format(n=len(codes), limit=jobs.SYMBOLS_MAX))
    if len(errors) > before:
        return ""
    given["symbols"] = tuple(codes)
    names = ui.symbol_names()
    return guide.RUNS_FORM_PICKED.format(
        n=len(codes), names="、".join(fmt.symbol_label(c, names.get(c)) for c in codes))


def _listed() -> set[str] | None:
    try:
        loaded = listing.load_symbols(ui.SYMBOLS_PATH)
    except RuntimeError:
        return None
    return None if loaded is None else {str(s) for s in loaded[0]["symbol"]}
