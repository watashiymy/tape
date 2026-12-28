import base64
import json
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytest

from quant.report import charts
from tests.conftest import app_module
from tests.test_dashboard_backtest_compare import NEW, _curve, _open, _saved

INDEX, HOLD = charts.BENCHMARK_LINES["index"], charts.BENCHMARK_LINES["hold"]
FIRST, LAST = "2022-01-04", "2023-12-29"


def _lines() -> dict[str, pd.Series]:
    return {"index": _curve(FIRST, LAST, -0.2) / 100, "hold": _curve(FIRST, LAST, 0.4) / 500_000}


def _equity(run: Path) -> pd.Series:
    return pd.read_csv(run / "equity.csv", index_col=0, parse_dates=True)["equity"]


def _older_page(run: Path, *, as_lists: bool = False) -> None:
    """较早的回测：策略和两条基准画在同一行，下面是回撤；基准的净值没有另存，只在这张图里。"""
    equity, lines = _equity(run), _lines()
    drawn = {"策略": equity / equity.iloc[0], INDEX: lines["index"] / lines["index"].iloc[0],
             HOLD: lines["hold"] / lines["hold"].iloc[0], "回撤": equity / equity.cummax() - 1}
    fig = go.Figure([go.Scatter(x=y.index, y=list(y) if as_lists else y, name=name) for name, y in drawn.items()])
    (run / "report.html").write_text(fig.to_html(include_plotlyjs=False), encoding="utf-8")


def _todays_page(run: Path, **_) -> None:
    lines = _lines()
    fig = charts.equity_chart(_equity(run), {INDEX: lines["index"], HOLD: lines["hold"]})
    (run / "report.html").write_text(fig.to_html(include_plotlyjs=False), encoding="utf-8")


def _figure(at) -> dict:
    [chart] = at.get("plotly_chart")
    return json.loads(chart.proto.spec)


def _names(figure: dict) -> list[str]:
    return [trace["name"] for trace in figure["data"]]


def _drawn(figure: dict) -> dict[str, list[float]]:
    def numbers(y) -> list[float]:
        return list(np.frombuffer(base64.b64decode(y["bdata"]), dtype=y["dtype"]) if isinstance(y, dict) else y)

    return {trace["name"]: numbers(trace["y"]) for trace in figure["data"]}


def _expected(run: Path) -> dict:
    equity, lines = _equity(run), _lines()
    curves = {"策略": equity / equity.iloc[0], INDEX: lines["index"] / lines["index"].iloc[0],
              HOLD: lines["hold"] / lines["hold"].iloc[0], "回撤": equity / equity.cummax() - 1}
    return {name: pytest.approx(curve.tolist(), abs=1e-12) for name, curve in curves.items()}


def test_the_net_value_chart_is_drawn_from_the_saved_curves(tmp_path):
    _saved(tmp_path, NEW)
    run = tmp_path / "output" / NEW
    pd.DataFrame(_lines()).rename_axis("date").to_csv(run / "benchmarks.csv")
    at = _open(tmp_path)
    figure = _figure(at)
    assert _names(figure) == ["策略", "策略", INDEX, HOLD, "回撤"]
    assert _drawn(figure) == _expected(run)
    assert figure["layout"]["height"] == charts.EQUITY_HEIGHT and figure["layout"]["yaxis3"]["tickformat"] == ".0%"
    assert at.get("iframe") == [], "有净值表就现画，不再嵌当时存下的那张图"


@pytest.mark.parametrize("page, how", [(_older_page, {}), (_older_page, {"as_lists": True}), (_todays_page, {})])
def test_an_older_run_gets_its_benchmark_lines_back_from_the_page_it_saved(tmp_path, page, how):
    _saved(tmp_path, NEW, leave_out=("benchmarks.csv",))
    run = tmp_path / "output" / NEW
    page(run, **how)
    at = _open(tmp_path)
    figure = _figure(at)
    assert _names(figure) == ["策略", "策略", INDEX, HOLD, "回撤"], "较早的回测也是现在这三行"
    assert _drawn(figure) == _expected(run)
    assert at.get("iframe") == []


@pytest.mark.parametrize("saved_page", [
    "<html></html>", "", 'Plotly.newPlot("x", [{"name": "等权买入持有", "x": ["2022-01-04"], "y": [1.0, 2.0]}], {})',
    'Plotly.newPlot("x", [{"name": "等权买入持有", "x": ["2022-01-04"]', 'Plotly.newPlot("x", [3, 4], {})',
    'Plotly.newPlot("x", [{"name": "等权买入持有", "x": ["2022-01-04"], "y": {"dtype": "f8", "bdata": "AAAA"}}], {})',
])
def test_an_older_run_whose_page_cannot_be_read_still_gets_its_own_curve(tmp_path, saved_page):
    _saved(tmp_path, NEW, leave_out=("benchmarks.csv",))
    (tmp_path / "output" / NEW / "report.html").write_text(saved_page, encoding="utf-8")
    at = _open(tmp_path)
    assert _names(_figure(at)) == ["策略", "回撤"]
    assert at.get("iframe") == [] and not at.error


def test_only_the_two_benchmark_lines_are_taken_from_a_saved_page(tmp_path):
    _saved(tmp_path, NEW, leave_out=("benchmarks.csv",))
    run = tmp_path / "output" / NEW
    _older_page(run)
    _open(tmp_path)
    lines = app_module("backtest_runs").load(run).lines
    assert list(lines) == [INDEX, HOLD], "策略和回撤由净值表现算，不从图里取"
    assert all(isinstance(s.index, pd.DatetimeIndex) and len(s) == len(_equity(run)) for s in lines.values())


def test_a_run_without_its_net_values_shows_the_page_it_saved(tmp_path):
    _saved(tmp_path, NEW, leave_out=("equity.csv",))
    at = _open(tmp_path)
    assert len(at.get("iframe")) == 1 and at.get("plotly_chart") == []
    assert "分年度收益" not in "\n".join(e.proto.body for e in at.get("html"))


def test_the_script_names_its_benchmark_lines_the_way_the_panel_looks_for_them():
    script = (Path(__file__).resolve().parent.parent / "scripts" / "run_backtest.py").read_text(encoding="utf-8")
    assert "for key, label in BENCHMARK_LINES.items()" in script
    assert not any(label in script for label in charts.BENCHMARK_LINES.values()), "图例名只在一处写"
    assert json.dumps(list(charts.BENCHMARK_LINES)) == '["index", "hold"]', "次序就是颜色的次序"
