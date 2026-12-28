"""“持仓与盈亏”页：先看到自己的票，平仓笔数少的时候不写百分比。"""
import json
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from quant.config import load_settings
from quant.journal import analytics, schema, store
from quant.report.charts import source_compare_chart
from tests.conftest import app_module, copy_app, goto_page

ROOT = Path(__file__).resolve().parent.parent
COSTS = load_settings(ROOT / "config" / "settings.yaml").costs


def _page(root: Path, wins: int, losses: int, *, holding: bool = False) -> AppTest:
    config = root / "config" / "settings.yaml"
    config.parent.mkdir()
    config.write_bytes((ROOT / "config" / "settings.yaml").read_bytes())
    rows = []
    for n in range(wins + losses):
        code = f"60{n:04d}"
        rows += [dict(date=date(2026, 8, 3), symbol=code, kind="buy", shares=100.0, price=10.0),
                 dict(date=date(2026, 8, 24), symbol=code, kind="sell", shares=100.0,
                      price=20.0 if n < wins else 5.0)]
    if holding:
        rows.append(dict(date=date(2026, 8, 3), symbol="000333", name="美的集团", kind="buy",
                         shares=100.0, price=70.0, stop_plan=65.0))
    for row in rows:
        store.append_trade(schema.apply_defaults(row | {"source": "ma_cross"}, costs=COSTS),
                           root / store.TRADES_PATH)
    at = goto_page(AppTest.from_file(str(copy_app(root)), default_timeout=30).run(), "持仓与盈亏")
    assert not at.exception, at.exception
    return at


def _html(at: AppTest) -> list[str]:
    return [e.proto.body for e in at.get("html")]


def _source_row(at: AppTest):
    return next(t.value for t in at.get("dataframe") if "胜率" in t.value.columns).iloc[0]


def _note(at: AppTest) -> str:
    spec = json.loads(at.get("plotly_chart")[-1].proto.spec)
    return spec["data"][0]["customdata"][0]


def test_holdings_come_before_every_total_and_chart(tmp_path):
    at = _page(tmp_path, 1, 0, holding=True)
    seen = []

    def walk(node):
        for child in getattr(node, "children", {}).values():
            body = getattr(getattr(child, "proto", None), "body", "") or ""
            if any(child is t for t in at.get("dataframe")):
                seen.append("表 " + child.value.columns[0])
            elif 'class="qd-section">' in body:
                seen.append(body.split('class="qd-section">', 1)[1].split("<", 1)[0])
            elif getattr(child, "type", "") == "plotly_chart":
                seen.append("图")
            walk(child)
    walk(at.main)
    assert seen == ["当前持仓", "表 代码", "仪表盘", "图", "表 卖出日", "图", "表 来源"], seen
    held = at.get("dataframe")[0].value
    assert held["计划止损"].tolist() == ["65.00"]
    assert list(held.columns[:7]) == ["代码", "名称", "最新价", "浮动盈亏", "盈亏%", "涨跌", "离止损%"], \
        "窄窗口里只看得全前七列"


@pytest.mark.parametrize("wins, losses", [(1, 0), (0, 1), (12, 7)])
def test_few_closed_trades_are_counted_not_turned_into_a_percentage(tmp_path, wins, losses):
    at = _page(tmp_path, wins, losses)
    said = f"{wins} 胜 {losses} 负"
    cards = [b for b in _html(at) if 'class="qd-metric"' in b]
    assert sum(said in b for b in cards) == 1 and not any("%" in b.split(">", 1)[1] for b in cards), cards
    assert sum("笔数太少" in b for b in cards) == 1, "盈亏比也不算"
    row = _source_row(at)
    assert (row["胜率"], row["盈亏比"]) == (said, "笔数太少")
    assert said in _note(at) and "%" not in _note(at), _note(at)


def test_enough_closed_trades_bring_the_rates_back(tmp_path):
    at = _page(tmp_path, 12, 8)
    row = _source_row(at)
    assert row["胜率"] == "60.00%" and float(row["盈亏比"]) > 1, row
    assert any(">60.00%</div>" in b for b in _html(at))
    assert "胜率 60.00%" in _note(at), _note(at)


def test_a_draw_counts_as_a_loss_and_no_trade_is_not_few(tmp_path):
    assert analytics.wins_and_losses({"n_trades": 3, "win_rate": 1 / 3}) == (1, 2)
    assert not analytics.too_few_closed({"n_trades": 0, "win_rate": None})
    assert not analytics.too_few_closed({})
    _page(tmp_path, 0, 0)
    jui = app_module("journal_ui")
    assert jui.source_win_note({"n_trades": 0, "win_rate": None}) == "胜率 —"


def test_the_threshold_is_written_once_in_the_dashboard_dot(tmp_path):
    _page(tmp_path, 0, 0)
    guide = app_module("guide")
    line = f"不满 {analytics.MIN_CLOSED_FOR_RATES} 笔"
    assert line in guide.JOURNAL_PNL_HINT and line not in guide.TABLE_HINTS["by_source"]


def test_the_comparison_chart_keeps_its_own_wording_when_not_told_otherwise():
    fig = source_compare_chart({"ma_cross": {"total_realized": 10.0, "win_rate": 0.5}})
    assert fig.data[0].customdata[0] == "+10 元 · 胜率 50%"
