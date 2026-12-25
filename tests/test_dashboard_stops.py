from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qsl

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant import market
from quant.config import Costs, StampTaxRule
from quant.config_edit import write_local_universe
from quant.journal import schema, store
from quant.market.store import MarketStore
from quant.report import fmt
from quant.runner import process
from tests.conftest import (action_button_keys, copy_app, goto_page, make_bars, path_to_element,
                            sits_on_the_right)

ROOT = Path(__file__).resolve().parent.parent
HOME, REPORT, SIGNALS, CONSOLE = "市场概览", "持仓与盈亏", "信号", "任务控制台"
OWN_LINKS = ("持仓明细", "信号明细", "扫描明细", "去运行")  # 首页「我的持仓与信号」那几行自己的链接
COSTS = Costs(commission_rate=0.00025, commission_min=5.0, slippage=0.001,
              stamp_tax=(StampTaxRule(rate=0.0005),))
MIDEA, MOUTAI, CMB = ("000333", "美的集团"), ("600519", "贵州茅台"), ("600036", "招商银行")


@pytest.fixture
def root(tmp_path) -> Path:
    config = tmp_path / "config" / "settings.yaml"
    config.parent.mkdir()
    config.write_bytes((ROOT / "config" / "settings.yaml").read_bytes())
    write_local_universe(config, ("000333", "600519", "600036"))
    return tmp_path


def _today() -> date:
    return market.now().date()


def _weekday(back: int) -> date:
    """back = 0 是今天（冻结的那天，工作日收盘后），1 是上一个工作日。"""
    return pd.bdate_range(end=_today(), periods=back + 1)[0].date()


def _trade(root: Path, stock: tuple[str, str], day: date, **over) -> None:
    row = dict(date=day, symbol=stock[0], name=stock[1], kind="buy", shares=100.0, price=75.0,
               source="discretionary") | over
    store.append_trade(schema.apply_defaults(row, costs=COSTS), root / store.TRADES_PATH)


def _prices(root: Path, stock: tuple[str, str], *closes: float, until: date | None = None,
            factors: tuple[float, ...] | None = None) -> None:
    days = pd.bdate_range(end=until or _today(), periods=len(closes))
    cache = root / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    make_bars([{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1000, "amount": 1e7,
                "adj_factor": f}
               for d, c, f in zip(days, closes, factors or (1.0,) * len(closes))]
              ).to_parquet(cache / f"{stock[0]}.parquet")


def _calendar(root: Path) -> None:
    days = [d.date() for d in pd.date_range(_today() - timedelta(days=60), _today() + timedelta(days=30))]
    MarketStore(root / "data" / "market").save_calendar(days, [d for d in days if d.weekday() < 5])


def _open(root: Path, page: str = HOME) -> AppTest:
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    if page != HOME:
        at = goto_page(at, page)
    assert not at.exception, at.exception
    return at


def _notices(at: AppTest) -> list[str]:
    return [b for e in at.get("html") if (b := e.proto.body).startswith('<div class="qd-notice">')]


def _links(at: AppTest) -> dict[str, str]:
    return {el.proto.label: el.proto.page for el in at.main.get("page_link")}


def _buttons(at: AppTest) -> list[str]:
    """止损提醒那几行上的按钮。"""
    return [key for key in action_button_keys(at) if key.startswith("stop_")]


def _table(at: AppTest) -> pd.DataFrame:
    [frame] = [f.value for f in at.get("dataframe") if "计划止损" in f.value.columns]
    return frame.set_index("代码")


def _below(root: Path) -> None:
    _trade(root, MIDEA, _weekday(2), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 72.0, 71.5)


def test_home_names_the_holding_that_closed_below_its_planned_stop(root):
    _below(root)
    at = _open(root)
    [notice] = _notices(at)
    assert "<b>美的集团（000333）跌破了计划止损价</b>" in notice, notice
    assert f"{fmt.cn_month_day(_today())}收盘 71.50，止损价 73.00，已连续 2 个交易日。" in notice, notice


@pytest.mark.parametrize("page", [HOME, SIGNALS, REPORT])
def test_a_breach_can_be_dealt_with_on_the_spot(root, page):
    _below(root)
    at = _open(root, page)
    assert _buttons(at) == ["stop_seen_000333", "stop_change_000333"]
    assert [at.button(key=key).label for key in _buttons(at)] == ["知道了", "改止损"]
    assert all(sits_on_the_right(at, key) for key in _buttons(at))
    [link] = [el for el in at.main.get("page_link") if el.proto.label == "去记账"]
    assert link.proto.page == "journal"
    assert dict(parse_qsl(link.proto.query_string)) == {"why": "stop", "symbol": "000333"}
    beside = list(path_to_element(at, link)[-1].children.values())
    assert [getattr(el, "key", None) for el in beside[:-1]] == _buttons(at) and beside[-1] is link


def test_the_first_day_below_is_called_the_first_day(root):
    _trade(root, MIDEA, _weekday(1), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 72.0)
    [notice] = _notices(_open(root))
    assert "当天刚跌破" in notice, notice


QUIET = {
    "没有持仓": lambda root: None,
    "没跌破": lambda root: (_trade(root, MIDEA, _weekday(1), stop_plan=73.0),
                         _prices(root, MIDEA, 75.0, 73.0)),
    "没填止损": lambda root: (_trade(root, MIDEA, _weekday(1)),
                          _prices(root, MIDEA, 75.0, 60.0, until=_weekday(30))),
    "已经卖出": lambda root: (_trade(root, MIDEA, _weekday(2), stop_plan=73.0),
                          _trade(root, MIDEA, _weekday(0), kind="sell", price=71.5),
                          _prices(root, MIDEA, 75.0, 72.0, 71.5)),
}


@pytest.mark.parametrize("state", list(QUIET))
def test_home_stays_quiet_when_there_is_nothing_to_act_on(root, state):
    QUIET[state](root)
    at = _open(root)
    assert _notices(at) == [] and _buttons(at) == []


def test_several_breaches_get_a_row_each_and_one_explanation(root):
    _trade(root, MOUTAI, _weekday(1), stop_plan=1400.0, price=1450.0)
    _prices(root, MOUTAI, 1450.0, 1388.0)
    _below(root)
    at = _open(root)
    deeper, other = _notices(at)
    assert "美的集团（000333）跌破了计划止损价" in deeper, "跌破得更多的那只该排在前面"
    assert "贵州茅台（600519）跌破了计划止损价" in other and "收盘 1,388.00，止损价 1,400.00" in other, other
    assert [b.count('class="qd-help-tip"') for b in (deeper, other)] == [0, 1]
    assert _buttons(at) == ["stop_seen_000333", "stop_change_000333", "stop_seen_600519", "stop_change_600519"]


def test_a_stop_is_shown_in_todays_price_after_an_ex_rights_day(root):
    _trade(root, MIDEA, _weekday(2), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 35.0, 34.0, factors=(1.0, 2.0, 2.0))
    at = _open(root)
    [notice] = _notices(at)
    assert "收盘 34.00，止损价 36.50（已按除权折算），已连续 2 个交易日" in notice, notice
    assert _table(_open(root, REPORT)).loc["000333", "计划止损"] == "36.50"


def test_old_prices_are_called_old_instead_of_passing_as_checked(root):
    _trade(root, MIDEA, _weekday(30), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 74.0, until=_weekday(20))
    at = _open(root)
    [notice] = _notices(at)
    assert (f"持仓的价格只更新到 {fmt.cn_month_day(_weekday(20))}，之后有没有跌破计划止损价还没核对。"
            in notice), notice
    assert "点右上角的「更新」补上。" in notice, notice
    assert "signals" not in {page for label, page in _links(at).items() if label not in OWN_LINKS}, _links(at)
    assert _buttons(at) == []


@pytest.mark.parametrize("known, expected", [(True, 1), (False, 0)], ids=["有日历", "没有日历"])
def test_one_missed_trading_day_is_only_reported_when_the_calendar_proves_it(root, known, expected):
    _trade(root, MIDEA, _weekday(5), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 74.0, until=_weekday(1))
    if known:
        _calendar(root)
    assert len(_notices(_open(root))) == expected


def test_only_the_late_ones_are_named_when_others_are_up_to_date(root):
    for stock in (MIDEA, MOUTAI):
        _trade(root, stock, _weekday(30), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 74.0)
    _prices(root, MOUTAI, 75.0, 74.0, until=_weekday(20))
    [notice] = _notices(_open(root))
    assert "贵州茅台（600519）的价格只更新到" in notice and "美的集团" not in notice, notice


def test_a_planned_stop_without_any_prices_says_it_cannot_be_checked(root):
    _trade(root, MIDEA, _weekday(1), stop_plan=73.0)
    [notice] = _notices(_open(root))
    assert "美的集团（000333）还没有行情，没法核对计划止损价。" in notice, notice


def test_a_day_in_another_year_carries_its_year(root, monkeypatch):
    now = market.now()
    _trade(root, MIDEA, _weekday(2), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 72.0, 71.5)
    monkeypatch.setattr(market, "now", lambda: now.replace(year=now.year + 1, month=1, day=4))
    [breach, behind] = _notices(_open(root))
    day = f"{now.year} 年 {fmt.cn_month_day(now.date())}"
    assert f"{day}收盘 71.50" in breach and f"只更新到 {day}，" in behind, (breach, behind)


def _broken_ledger(root: Path) -> None:
    path = root / store.TRADES_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("这不是账本\n", encoding="utf-8")


def test_an_unreadable_ledger_is_said_on_home_and_the_rest_still_renders(root):
    _broken_ledger(root)
    at = _open(root)
    [notice] = _notices(at)
    assert "交易记录读不出来" in notice, notice
    assert _links(at)["看原因"] == "positions"
    assert any("上证指数" in e.proto.body for e in at.get("html"))


def test_the_signals_page_repeats_the_breach_and_survives_a_broken_ledger(root):
    _below(root)
    at = _open(root, SIGNALS)
    [notice] = _notices(at)
    assert "跌破了计划止损价" in notice, notice
    _broken_ledger(root)
    assert _notices(_open(root, SIGNALS)) == []


def test_the_console_puts_the_breach_under_the_tracking_result(root):
    _below(root)
    out = root / "output" / "signals" / f"{_today()}.csv"
    out.parent.mkdir(parents=True)
    out.write_text("date,symbol,strategy,action,close\n", encoding="utf-8")
    runs = root / "output" / "runs"
    log = runs / "logs" / "daily_signal_1.log"
    log.parent.mkdir(parents=True)
    log.write_text(f"已保存: output/signals/{_today()}.csv\n", encoding="utf-8")
    process._write_state(process.RunState(
        script="daily_signal", run_id="daily_signal_1", pid=1, argv=("x",), log_path=str(log),
        started_at="2026-09-01T18:00:00", status=process.SUCCESS, exit_code=0,
        finished_at="2026-09-01T18:00:05"), runs)
    at = _open(root, CONSOLE)
    [notice] = _notices(at)
    assert "跌破了计划止损价" in notice, notice
    assert _buttons(at) == ["stop_seen_000333", "stop_change_000333"]


def test_the_report_page_links_the_breach_to_the_ledger_and_dates_its_prices(root):
    _below(root)
    at = _open(root, REPORT)
    assert "跌破了计划止损价" in _notices(at)[0]
    assert _links(at)["去记账"] == "journal"
    assert any(f"价格截至 {_today()}<" in e.proto.body for e in at.get("html"))
    row = _table(at).loc["000333"]
    assert (row["最新价"], row["计划止损"]) == (71.5, "73.00")


def test_each_breach_on_the_report_page_has_its_own_way_to_record_the_sell(root):
    _below(root)
    _trade(root, MOUTAI, _weekday(1), stop_plan=1400.0, price=1450.0)
    _prices(root, MOUTAI, 1450.0, 1388.0)
    at = _open(root, REPORT)
    first, second = _notices(at)
    assert "美的集团" in first and "贵州茅台" in second and "贵州茅台" not in first, (first, second)
    assert [b.count('class="qd-help-tip"') for b in (first, second)] == [0, 1], "同一段说明只跟在最后一行"
    links = [el.proto for el in at.main.get("page_link") if el.proto.label == "去记账"]
    assert [dict(parse_qsl(el.query_string)) for el in links] == \
        [{"why": "stop", "symbol": "000333"}, {"why": "stop", "symbol": "600519"}]


def test_the_report_page_says_which_prices_are_old_even_without_a_planned_stop(root):
    _trade(root, MIDEA, _weekday(30))
    _trade(root, CMB, _weekday(30))
    _prices(root, MIDEA, 75.0, 74.0)
    _prices(root, CMB, 42.0, 41.0, until=_weekday(20))
    at = _open(root, REPORT)
    [notice] = _notices(at)
    assert "招商银行（600036）的价格只更新到" in notice and "都按那天算" in notice, notice
    assert any(f"价格截至 {_today()}，有的更早" in e.proto.body for e in at.get("html"))
    assert set(_table(at)["计划止损"]) == {"没填"}
    assert _table(at).loc["600036", "价格日期"] == f"{_weekday(20)}"


def test_the_report_page_does_not_talk_about_stops_nobody_planned(root):
    _trade(root, MIDEA, _weekday(1))
    assert _notices(_open(root, REPORT)) == []


def test_an_oversold_leftover_of_zero_shares_is_not_treated_as_a_holding(root):
    _trade(root, MIDEA, _weekday(30), stop_plan=73.0)
    _trade(root, MIDEA, _weekday(29), kind="sell", shares=500.0)
    _prices(root, MIDEA, 75.0, 60.0, until=_weekday(20))
    at = _open(root, REPORT)
    [notice] = _notices(at)
    assert "卖出 500 股" in notice and "只更新到" not in notice, notice
    assert not [f for f in at.get("dataframe") if "计划止损" in f.value.columns], "0 股的一行还在当前持仓里"
    assert any("当前没有持仓" in m.value for m in at.main.markdown)


def test_a_suspended_stock_keeps_its_last_traded_day_and_is_not_called_out_of_date(root):
    _trade(root, MIDEA, _weekday(3), stop_plan=73.0)
    _prices(root, MIDEA, 75.0, 74.0, 74.0, 74.0)
    path = root / "data" / "cache" / "000333.parquet"
    bars = pd.read_parquet(path)
    bars.loc[bars.index[-2:], ["trade_status", "volume"]] = 0
    bars.to_parquet(path)
    _calendar(root)
    at = _open(root, REPORT)
    assert _notices(at) == []
    assert any(f"价格截至 {_weekday(2)}<" in e.proto.body for e in at.get("html"))
