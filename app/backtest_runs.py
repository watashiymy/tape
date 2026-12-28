from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st

import guide
import theme
import ui
from quant.report import charts, fmt
from quant.report.metrics import round_trips

SHOWN_KEY = "bt_shown"
_TABLE, _NAMES, _NEWEST, _TOUCHED, _MARKS = "bt_runs", "bt_run_names", "bt_newest", "bt_touched", "bt_marks"
_VISIBLE_ROWS = 6
_ROW_HEIGHT = 35
# 多露出半行，看得出下面还有。
_TABLE_HEIGHT = int(_ROW_HEIGHT * (_VISIBLE_ROWS + 1.5))

Marks = tuple[list[str], list[tuple[str, str]]]  # 表上勾着的行，和选中的那一格（行、列）


def choose(shown: Sequence[str], before: Marks, now: Marks) -> tuple[list[str], Marks]:
    """返回要看的一次或两次，和表上该留的勾与格子。

    点一行就只看那一行。勾选最多留两行，先勾的不动，再勾别的就换掉后一行；勾全去掉时，报告留在原来那次。
    """
    ticked, cells = now
    # 勾没变才算点了那一行：勾选时浏览器会把之前点过的格子一起发来，勾全去掉时还会自己选中第一格。
    if cells and set(ticked) == set(before[0]):
        return [cells[0][0]], ([cells[0][0]], cells)
    kept = [name for name in shown if name in ticked]
    picked = [*kept, *(name for name in ticked if name not in kept)]
    if len(picked) > 2:
        picked = [picked[0], picked[-1]]
    return picked or list(shown[:1]), (picked, [])


def _on_select() -> None:
    names, picked = st.session_state[_NAMES], st.session_state[_TABLE]["selection"]
    now = [names[i] for i in picked["rows"]], [(names[i], column) for i, column in picked["cells"]]
    st.session_state[SHOWN_KEY], st.session_state[_MARKS] = choose(
        st.session_state.get(SHOWN_KEY, ()), st.session_state.get(_MARKS, ([], [])), now)
    st.session_state[_TOUCHED] = True


def pick(runs: list[Path]) -> list[Path]:
    """画出总览表，返回要看的一次或两次。新跑完一次，就自动换成看它。"""
    names = [run.name for run in runs]
    touched = st.session_state.pop(_TOUCHED, False)
    shown = [name for name in st.session_state.get(SHOWN_KEY, ()) if name in names]
    ticked, cells = st.session_state.get(_MARKS, ([], []))
    on_screen = (st.session_state.get(_TABLE) or {}).get("selection")
    if not shown or (st.session_state.get(_NEWEST, names[0]) != names[0] and not touched):
        shown, on_screen = names[:1], None
    if on_screen is None:
        ticked, cells = shown, []
    ticked, cells = [name for name in ticked if name in names], [cell for cell in cells if cell[0] in names]
    st.session_state[SHOWN_KEY], st.session_state[_MARKS] = shown, (ticked, cells)
    st.session_state[_NEWEST], st.session_state[_NAMES] = names[0], names

    wanted = {"rows": sorted(map(names.index, ticked)), "columns": [],
              "cells": [(names.index(name), column) for name, column in cells]}
    if dict(on_screen or {}) != wanted:
        st.session_state[_TABLE] = {"selection": wanted}
    st.html(theme.help_line(guide.RUNS_TABLE_TITLE.format(n=len(runs)), guide.TABLE_HINTS["runs"], wide=True))
    st.dataframe(ui.runs_overview(runs), key=_TABLE, on_select=_on_select,
                 selection_mode=("multi-row", "single-cell"), width="stretch", hide_index=True,
                 height=_TABLE_HEIGHT if len(runs) > _VISIBLE_ROWS else "content",
                 row_height=_ROW_HEIGHT, column_config=fmt.runs_column_config(), placeholder=fmt.MISSING)
    return [runs[names.index(name)] for name in shown]


@dataclass(frozen=True)
class Run:
    path: Path
    metrics: dict
    period: tuple[str, ...]  # 头尾两个交易日；净值表也没有时是空的
    trips: pd.DataFrame
    equity: pd.Series | None
    hold: pd.Series | None  # 同期等权买入持有的净值，较早的回测没有存
    lines: dict[str, pd.Series]  # 净值图上的基准线：图例名 → 净值
    skipped: pd.DataFrame | None


def load(path: Path) -> Run:
    metrics = json.loads((path / "metrics.json").read_text(encoding="utf-8"))
    period = ui.run_period(path, metrics)
    trades = pd.read_csv(path / "trades.csv", dtype={"symbol": str})
    equity, curves = _curves(path / "equity.csv"), _curves(path / "benchmarks.csv")
    lines = (_drawn_lines(path / "report.html") if curves is None else
             {label: curves[key] for key, label in charts.BENCHMARK_LINES.items() if key in curves})
    return Run(path, metrics, period,
               round_trips(trades, _optional(path / "open_trades.csv"), period[1] if period else ""),
               None if equity is None else equity["equity"], None if curves is None else curves["hold"],
               lines, _optional(path / "skipped.csv"))


def _optional(path: Path) -> pd.DataFrame | None:
    return pd.read_csv(path, dtype={"symbol": str}) if path.exists() else None


def _curves(path: Path) -> pd.DataFrame | None:
    return pd.read_csv(path, index_col=0, parse_dates=True) if path.exists() else None


def _drawn_lines(page: Path) -> dict[str, pd.Series]:
    """较早的回测没有另存基准的净值，只画在当时存下的那张图里，从图的数据里取回来。取不出来就不画基准线。"""
    try:
        html = page.read_text(encoding="utf-8")
        traces, _ = json.JSONDecoder().raw_decode(html, html.index("[", html.rindex("Plotly.newPlot(")))
        return {t["name"]: pd.Series(_numbers(t["y"]), index=pd.to_datetime(t["x"]))
                for t in traces if t.get("name") in charts.BENCHMARK_LINES.values()}
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return {}


def _numbers(saved) -> Sequence[float]:
    # plotly 把数存成一段编码过的字节，较早的版本是普通的列表。
    if isinstance(saved, dict):
        return np.frombuffer(base64.b64decode(saved["bdata"]), dtype=np.dtype(saved["dtype"]).newbyteorder("<"))
    return saved
