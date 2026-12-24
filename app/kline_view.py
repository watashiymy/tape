"""个股K线画在自己的 iframe 组件里，不用 st.plotly_chart：它在缩放中途反复重画整图，
触控板双指缩放时画面会抽动、缩放位置被冲回去。
"""
from __future__ import annotations

import json
from pathlib import Path

import plotly
import streamlit.components.v1 as components

COMPONENT_DIR = Path(__file__).resolve().parent / "kline_component"
PLOTLY_DATA_DIR = Path(plotly.__file__).resolve().parent / "package_data"
PLOTLY_JS_NAME = "plotly.min.js"

DEFAULT_HEIGHT = 550

_declared: dict | None = None


def _components() -> dict:
    global _declared
    if _declared is None:
        # 要在脚本运行期声明：没有 ScriptRunContext 时 streamlit 不登记组件，也不报错。
        kline = components.declare_component("tape_kline", path=str(COMPONENT_DIR))
        # 这个组件不渲染东西，只借它把 plotly 包目录挂成静态路径，供 index.html 加载 plotly.min.js。
        plotlyjs = components.declare_component("tape_plotlyjs", path=str(PLOTLY_DATA_DIR))
        _declared = {"kline": kline, "plotly_js": plotly_js_url(plotlyjs.name)}
    return _declared


def plotly_js_url(plotlyjs_component_name: str) -> str:
    return f"../{plotlyjs_component_name}/{PLOTLY_JS_NAME}"


def spec(fig) -> dict:
    return json.loads(fig.to_json())


def render(fig, *, config: dict, bg: str, key: str = "kline") -> None:
    height = int(fig.layout.height or DEFAULT_HEIGHT)
    parts = _components()
    # key 固定：同一个 key 的 iframe 跨重跑复用，缩放到的位置才不会丢。
    parts["kline"](spec=spec(fig), config=dict(config), plotly_js=parts["plotly_js"],
                   height=height, bg=bg, key=key, default=None)
