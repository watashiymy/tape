"""“信号池”页：每只票在各个策略下现在是持有还是空仓。"""
import importlib.util
import json
import re
import sys
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest
import yaml
from streamlit.testing.v1 import AppTest

from quant.config import AtrStopCfg, OverlaysCfg, TrendFilterCfg, load_settings
from quant.data.cache import BarCache
from quant.data.pipeline import LastClose
from quant.report import fmt, palette
from quant.signal.state import State
from tests.conftest import click_row_button, copy_app, goto_page, make_bars

ROOT = Path(__file__).resolve().parent.parent
START = "2016-01-01"
END = date(2026, 9, 24)  # 测试里冻结的“今天”
MA, MOM = "双均线交叉", "时序动量"
# 1 日线在 2 日线上面，就是今天比昨天涨了；动量回看 3 天。叠加层全关，状态一眼就能从收盘价看出来。
RULES = {"ma_cross": {"fast": 1, "slow": 2}, "tsmom": {"lookback": 3}}

spec = importlib.util.spec_from_file_location("qd_pool_states_probe", ROOT / "app" / "pool.py")
pool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pool
spec.loader.exec_module(pool)


def _config(tmp_path: Path, universe, strategies=RULES) -> Path:
    raw = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"))
    raw |= {"universe": list(universe), "strategies": strategies}
    raw.pop("overlays")
    path = tmp_path / "config" / "settings.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def _bars(closes, end: date = END, suspended: int = 0) -> pd.DataFrame:
    """最后一根在 end；suspended 是末尾停牌几天，那几行的收盘价沿用停牌前的。"""
    closes = [*closes, *[closes[-1]] * suspended]
    days = pd.bdate_range(end=end, periods=len(closes))
    trading = [1] * (len(closes) - suspended) + [0] * suspended
    return make_bars([dict(date=d, open=c, high=c, low=c, close=c, amount=c * 1000,
                           volume=1000 * t, trade_status=t) for d, c, t in zip(days, closes, trading)])


def _save(tmp_path: Path, symbol: str, bars: pd.DataFrame, covered: str | None = START) -> None:
    cache = BarCache(tmp_path / "data" / "cache")
    cache.save(symbol, bars)
    if covered:
        cache.save_meta(symbol, {"covered_start": covered})


def _at(tmp_path: Path) -> AppTest:
    at = goto_page(AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), "信号池")
    assert not at.exception, at.exception
    return at


def _table(at: AppTest) -> pd.DataFrame:
    value = at.get("dataframe")[0].value
    return getattr(value, "data", value)


def _heading(at: AppTest) -> str:
    [head] = [e.proto.body for e in at.get("html")
              if 'class="qd-section"' in e.proto.body and "当前信号池" in e.proto.body
              and not e.proto.body.lstrip().startswith("<style>")]
    return head


def _captions(at: AppTest) -> str:
    return "\n".join(c.value for c in at.main.caption)


def _cell_colors(at: AppTest) -> dict[tuple[int, str], str]:
    """页面上真正发给表格的颜色，按（第几行, 列名）；没有写颜色的格子不在里面。"""
    columns = list(_table(at).columns)
    css = at.get("dataframe")[0].proto.arrow_data.styler.styles
    return {(int(row), columns[int(col)]): color
            for cells, color in re.findall(r"([^{}]+){ color: (#\w+) }", css)
            for row, col in re.findall(r"_row(\d+)_col(\d+)", cells)}


UP_SINCE_TUESDAY = [10, 9, 8, 7, 8, 9, 10]    # 最后三天在涨：9 月 22 日转为持有
DOWN_TODAY = [10, 11, 12, 13, 14, 15, 14.5]   # 今天跌了，但比三天前高


def test_each_strategy_gets_a_column_that_says_held_since_when_or_flat(tmp_path):
    _config(tmp_path, ("600519", "000333"))
    _save(tmp_path, "600519", _bars(UP_SINCE_TUESDAY))
    _save(tmp_path, "000333", _bars(DOWN_TODAY))

    at = _at(tmp_path)

    table = _table(at)
    assert list(table.columns) == [pool.ACTION_COLUMN, "代码", "名称", MA, MOM, "最新价", "价格日期"]
    assert list(table[MA]) == ["持有 · 09-22 起", "空仓"]
    assert list(table[MOM]) == ["持有 · 09-23 起", "持有 · 09-21 起"]
    assert "状态算到 2026-09-24</span>" in _heading(at)
    assert "还没有状态" not in _captions(at), "都有状态时不该再提示"


@pytest.mark.parametrize(("state", "text"), [
    (State("s", True, date(2026, 9, 2), END), "持有 · 09-02 起"),
    (State("s", True, date(2025, 12, 3), END), "持有 · 2025-12-03 起"),
    (State("s", True, None, END), "持有"),
    (State("s", False, date(2026, 9, 2), END), "空仓"),
    (State("s", False, date(2025, 12, 3), END), "空仓"),
    (State("s", False, None, END), "空仓"),
])
def test_the_year_is_written_out_only_when_it_is_not_this_year(state, text):
    assert pool.state_text(state, END) == text


def test_this_year_means_the_year_on_the_calendar_not_the_year_of_the_last_bar():
    held = State("s", True, date(2026, 12, 3), as_of=date(2026, 12, 31))
    assert pool.state_text(held, date(2027, 1, 4)) == "持有 · 2026-12-03 起"


def test_the_table_uses_the_panels_clock(tmp_path, monkeypatch):
    from quant import market
    monkeypatch.setattr(market, "now", lambda: datetime(2031, 1, 9, 19, 30))
    _config(tmp_path, ("600519",))
    _save(tmp_path, "600519", _bars(UP_SINCE_TUESDAY, end=date(2031, 1, 9)))
    assert list(_table(_at(tmp_path))[MA]) == ["持有 · 01-07 起"], "2031 年就是今年，不用写年份"


def test_stocks_without_a_full_history_show_a_dash_and_are_named_once(tmp_path):
    """历史没拉全的，“信号跟踪”会先补齐再算；拿半截历史算出来的会和信号对不上。"""
    _config(tmp_path, ("600519", "000333", "601318", "600036"))
    _save(tmp_path, "600519", _bars(UP_SINCE_TUESDAY))
    _save(tmp_path, "000333", _bars(UP_SINCE_TUESDAY), covered="2025-08-20")
    _save(tmp_path, "601318", _bars(UP_SINCE_TUESDAY), covered=None)

    at = _at(tmp_path)

    table = _table(at)
    assert list(table[MA]) == ["持有 · 09-22 起"] + [fmt.MISSING] * 3
    assert list(table[MOM]) == ["持有 · 09-23 起"] + [fmt.MISSING] * 3
    assert list(table["最新价"]) == ["10.00", "10.00", "10.00", fmt.MISSING], "有行情的，价格照常显示"
    assert "还没有状态：000333、601318、600036。点右上角的“更新”就有了。" in _captions(at)
    assert "状态算到 2026-09-24" in _heading(at)


def test_a_long_list_of_stocks_without_a_state_is_cut_short(tmp_path):
    _config(tmp_path, ("600519", "000333", "601318", "600036"))
    at = _at(tmp_path)
    assert "还没有状态：600519、000333、601318等 4 只。" in _captions(at)
    assert "状态算到" not in _heading(at), "一只都没算出来，没有哪天可说"


def test_rows_with_older_bars_are_counted_in_the_heading_and_turn_gray(tmp_path):
    _config(tmp_path, ("600519", "000333", "601318"))
    _save(tmp_path, "600519", _bars(UP_SINCE_TUESDAY))
    _save(tmp_path, "000333", _bars(UP_SINCE_TUESDAY, end=date(2026, 9, 18)))
    _save(tmp_path, "601318", _bars(UP_SINCE_TUESDAY, suspended=4))

    at = _at(tmp_path)

    assert list(_table(at)["价格日期"]) == ["2026-09-24", "2026-09-18", "2026-09-18"]
    assert "状态算到 2026-09-24，灰色的 1 只更早" in _heading(at), "停牌的那只行情是最新的，不算旧"
    gray = dict.fromkeys(("代码", "名称", MA, MOM, "最新价", "价格日期"), palette.NEUTRAL)
    colors = _cell_colors(at)
    assert [{col: c for (row, col), c in colors.items() if row == n} for n in range(3)] == [
        {MA: palette.PRIMARY, MOM: palette.PRIMARY},
        gray,  # 按钮不在里面：灰了看着像不能点
        {MA: palette.PRIMARY, MOM: palette.PRIMARY},
    ]


def test_held_and_flat_are_told_apart_without_the_colors_for_up_and_down(tmp_path):
    _config(tmp_path, ("600519", "000333", "601318"))
    _save(tmp_path, "600519", _bars(DOWN_TODAY))
    _save(tmp_path, "000333", _bars(UP_SINCE_TUESDAY))
    at = _at(tmp_path)
    assert list(_table(at)[MA]) == ["空仓", "持有 · 09-22 起", fmt.MISSING]
    assert [_cell_colors(at)[row, MA] for row in range(3)] == [
        palette.NEUTRAL, palette.PRIMARY, palette.NEUTRAL]


def _stock(symbol: str, *holding: bool, updated: date = END) -> pool.Stock:
    return pool.Stock(symbol, LastClose(10.0, updated, updated),
                      tuple(State(key, h, updated, updated) for key, h in zip(RULES, holding)))


def test_a_newer_stock_without_a_state_does_not_make_the_others_look_old():
    """刚从扫描表加进来的票行情可能更新，但它还没有状态；“状态算到哪天”说的是有状态的那几只。"""
    rows = [_stock("600519", True, True, updated=date(2026, 9, 23)),
            pool.Stock("000333", LastClose(10.0, END, END))]
    assert pool.states_day(rows) == date(2026, 9, 23)
    assert pool.lagging(rows) == []


def _column_config(at: AppTest) -> dict:
    return json.loads(at.get("dataframe")[0].proto.columns)


def test_the_remove_button_comes_first_and_stays_put_when_the_table_scrolls(tmp_path):
    _config(tmp_path, ("600519",))
    at = _at(tmp_path)
    assert _table(at).columns[0] == pool.ACTION_COLUMN, "1024 宽的窗口里排在末尾就看不见也点不到"
    assert _column_config(at)[pool.ACTION_COLUMN]["pinned"] is True


def test_a_column_is_wide_enough_for_its_longest_text(tmp_path):
    """一列里只有一格是“持有 · …”时，表格自己量出来的宽度放不下它。"""
    _config(tmp_path, ("600519", "000333", "601318", "600036", "600276", "601088"))
    for symbol in ("000333", "601318", "600036", "600276", "601088"):
        _save(tmp_path, symbol, _bars(DOWN_TODAY))
    _save(tmp_path, "600519", _bars(UP_SINCE_TUESDAY))
    widths = {label: column["width"] for label, column in _column_config(_at(tmp_path)).items()
              if label in (MA, MOM)}
    assert widths == {MA: pool.state_width(["持有 · 09-22 起"]), MOM: pool.state_width(["持有 · 09-22 起"])}
    assert pool.state_width(["空仓", "持有 · 2025-12-03 起"]) > pool.state_width(["空仓", "持有 · 12-03 起"])


def test_removing_a_row_removes_the_stock_shown_on_it(tmp_path):
    path = _config(tmp_path, ("600519", "000333", "601318"))
    _save(tmp_path, "601318", _bars(UP_SINCE_TUESDAY))
    at = _at(tmp_path)
    row = list(_table(at)[MA]).index("持有 · 09-22 起")

    at = click_row_button(at, pool.ACTION_COLUMN, row, pool.REMOVE_LABEL)

    assert load_settings(path).universe == ("600519", "000333")
    assert list(_table(at)["代码"]) == ["600519", "000333"]


@pytest.mark.parametrize("strategies", [
    {"ma_corss": {"fast": 1, "slow": 2}},
    {"ma_cross": {"fast": 60, "slow": 20}},
    {"ma_cross": {"fasst": 20}},
], ids=["认不出的策略", "参数不合理", "参数名写错"])
def test_broken_strategy_settings_leave_the_pool_editable(tmp_path, strategies):
    path = _config(tmp_path, ("600519", "000333"), strategies)
    _save(tmp_path, "600519", _bars(UP_SINCE_TUESDAY))

    at = _at(tmp_path)

    assert list(_table(at).columns) == [pool.ACTION_COLUMN, "代码", "名称", "最新价", "价格日期"]
    [warning] = [w.value for w in at.main.warning]
    assert "读不到策略参数" in warning
    assert "还没有状态" not in _captions(at), "问题在设置，不在行情，更新了也没有用"
    click_row_button(at, pool.ACTION_COLUMN, 1, pool.REMOVE_LABEL)
    assert load_settings(path).universe == ("600519",)


def test_the_hint_says_it_is_not_your_own_position(tmp_path):
    _config(tmp_path, ("600519",))
    at = _at(tmp_path)
    tip = _heading(at).split('class="qd-help-tip">', 1)[1]
    assert "不是你自己的持仓" in tip and "不是叫你现在去买" in tip and "显示 — 的" in tip, tip
    assert not _column_config(at)[MA].get("help"), "同一句话在小标题的“？”里说一遍就够，不在每一列上重复"


@pytest.fixture
def reads(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = BarCache.load
    monkeypatch.setattr(BarCache, "load", lambda self, symbol: seen.append(symbol) or real(self, symbol))
    return seen


def _states(tmp_path: Path, settings) -> dict[str, list[str]]:
    return {s.symbol: [pool.state_text(x, END) for x in s.states]
            for s in pool.stocks(settings, tmp_path / "data" / "cache")}


def test_an_unchanged_stock_is_not_read_again(tmp_path, reads):
    settings = load_settings(_config(tmp_path, ("600519", "000333")))
    _save(tmp_path, "600519", _bars(UP_SINCE_TUESDAY))
    _save(tmp_path, "000333", _bars(DOWN_TODAY))

    first = _states(tmp_path, settings)
    assert reads == ["600519", "000333"]
    assert _states(tmp_path, settings) == first
    assert reads == ["600519", "000333"], "没有变化也重新算了一遍"

    _save(tmp_path, "000333", _bars(UP_SINCE_TUESDAY))
    assert _states(tmp_path, settings)["000333"] == ["持有 · 09-22 起", "持有 · 09-23 起"], "行情变了，页面还是旧的"
    assert reads == ["600519", "000333", "000333"], "只该重算变了的那只"


def test_a_history_completed_later_shows_up_without_a_restart(tmp_path):
    settings = load_settings(_config(tmp_path, ("600519",)))
    _save(tmp_path, "600519", _bars(UP_SINCE_TUESDAY), covered="2025-08-20")
    assert _states(tmp_path, settings) == {"600519": []}
    BarCache(tmp_path / "data" / "cache").save_meta("600519", {"covered_start": START})
    assert _states(tmp_path, settings) == {"600519": ["持有 · 09-22 起", "持有 · 09-23 起"]}


@pytest.mark.parametrize("changed", [
    dict(strategies={"ma_cross": {"fast": 1, "slow": 4}, "tsmom": {"lookback": 3}}),
    dict(overlays=OverlaysCfg(trend_filter=TrendFilterCfg(enabled=True, n=7))),
    dict(overlays=OverlaysCfg(atr_stop=AtrStopCfg(enabled=True, n=2, k=0.1))),
    dict(start=date(2015, 1, 1)),
], ids=["策略参数", "趋势过滤", "ATR 止损", "起始日"])
def test_changing_a_setting_recomputes_the_states(tmp_path, changed):
    settings = load_settings(_config(tmp_path, ("600519",)))
    _save(tmp_path, "600519", _bars([10, 9, 8, 7, 8, 9, 8.5, 9]))
    before = _states(tmp_path, settings)
    assert _states(tmp_path, replace(settings, **changed)) != before
    assert _states(tmp_path, settings) == before
