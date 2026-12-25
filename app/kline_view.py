"""个股K线画在自己的 iframe 组件里：st.plotly_chart 在缩放中途反复重画整图，触控板双指缩放时画面会抽动。"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import streamlit.components.v1 as components

from quant.report import kline

COMPONENT_DIR = Path(__file__).resolve().parent / "kline_component"

_declared = None


def _component():
    global _declared
    if _declared is None:
        # 要在脚本运行期声明：没有 ScriptRunContext 时 streamlit 不登记组件，也不报错。
        _declared = components.declare_component("tape_kline", path=str(COMPONENT_DIR))
    return _declared


def render(spec: dict, *, reserve: int = 0, key: str = "kline", flip: Sequence[str] = ()) -> None:
    """reserve：图的下面要给别的东西留多少像素，图占满窗口里剩下的高度。

    flip：上一只、下一只两个按钮的 key。页面上有表格时要给，点过表格之后 ← → 才还能翻。
    """
    # key 固定：同一个 key 的 iframe 跨重跑复用，缩放到的位置才不会丢。
    _component()(spec=spec, theme=kline.theme(), reserve=reserve, flip=list(flip), key=key, default=None)
