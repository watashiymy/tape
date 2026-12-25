from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import streamlit as st

import guide
import theme
import ui
from quant.report import fmt
from quant.report.metrics import round_trips

SHOWN_KEY = "bt_shown"
_TABLE, _NAMES, _NEWEST, _TOUCHED = "bt_runs", "bt_run_names", "bt_newest", "bt_touched"
_VISIBLE_ROWS = 6
_ROW_HEIGHT = 35
# 多露出半行，看得出下面还有。
_TABLE_HEIGHT = int(_ROW_HEIGHT * (_VISIBLE_ROWS + 1.5))


def choose(before: Sequence[str], ticked: Sequence[str], clicked: Sequence[str]) -> list[str]:
    """点哪一行就只看哪一行；勾选最多留两行，先勾的那一行不动，再勾别的就换掉后一行。"""
    if clicked:
        return [clicked[0]]
    kept = [name for name in before if name in ticked]
    now = [*kept, *(name for name in ticked if name not in kept)]
    if not now:
        return list(before[:1])
    return now if len(now) <= 2 else [now[0], now[-1]]


def _on_select() -> None:
    names, picked = st.session_state[_NAMES], st.session_state[_TABLE]["selection"]
    st.session_state[SHOWN_KEY] = choose(st.session_state.get(SHOWN_KEY, ()), [names[i] for i in picked["rows"]],
                                         [names[row] for row, _ in picked["cells"]])
    st.session_state[_TOUCHED] = True


def pick(runs: list[Path]) -> list[Path]:
    """画出总览表，返回要看的一次或两次。新跑完一次，就自动换成看它。"""
    names = [run.name for run in runs]
    touched = st.session_state.pop(_TOUCHED, False)
    shown = [name for name in st.session_state.get(SHOWN_KEY, ()) if name in names]
    if not shown or (st.session_state.get(_NEWEST, names[0]) != names[0] and not touched):
        shown = names[:1]
    st.session_state[SHOWN_KEY], st.session_state[_NEWEST], st.session_state[_NAMES] = shown, names[0], names

    wanted = {"rows": sorted(map(names.index, shown)), "columns": [], "cells": []}
    if dict((st.session_state.get(_TABLE) or {}).get("selection") or {}) != wanted:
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
    skipped: pd.DataFrame | None


def load(path: Path) -> Run:
    metrics = json.loads((path / "metrics.json").read_text(encoding="utf-8"))
    period = ui.run_period(path, metrics)
    trades = pd.read_csv(path / "trades.csv", dtype={"symbol": str})
    return Run(path, metrics, period,
               round_trips(trades, _optional(path / "open_trades.csv"), period[1] if period else ""),
               _curve(path / "equity.csv", "equity"), _curve(path / "benchmarks.csv", "hold"),
               _optional(path / "skipped.csv"))


def _optional(path: Path) -> pd.DataFrame | None:
    return pd.read_csv(path, dtype={"symbol": str}) if path.exists() else None


def _curve(path: Path, column: str) -> pd.Series | None:
    return pd.read_csv(path, index_col=0, parse_dates=True)[column] if path.exists() else None
