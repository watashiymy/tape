import re
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant import market
from quant.config import Costs, StampTaxRule
from quant.journal import schema, store
from quant.market.store import MarketStore
from quant.report import palette
from quant.signal import scan_meta
from tests.conftest import copy_app, goto_page, make_bars

COSTS = Costs(commission_rate=0.00025, commission_min=5.0, slippage=0.001,
              stamp_tax=(StampTaxRule(rate=0.0005),))
MIDEA, MOUTAI, CMB = ("000333", "美的集团"), ("600519", "贵州茅台"), ("600036", "招商银行")
TITLE = "我的持仓与信号"


def _today() -> date:
    return market.now().date()


def _weekday(back: int) -> date:
    return pd.bdate_range(end=_today(), periods=back + 1)[0].date()


def _trade(root: Path, stock, day: date, **over) -> None:
    row = dict(date=day, symbol=stock[0], name=stock[1], kind="buy", shares=100.0, price=75.0,
               source="discretionary") | over
    store.append_trade(schema.apply_defaults(row, costs=COSTS), root / store.TRADES_PATH)


def _prices(root: Path, stock, *closes: float, until: date | None = None) -> None:
    cache = root / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    days = pd.bdate_range(end=until or _today(), periods=len(closes))
    make_bars([{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1000, "amount": 1e7}
               for d, c in zip(days, closes)]).to_parquet(cache / f"{stock[0]}.parquet")


def _calendar(root: Path) -> None:
    days = [d.date() for d in pd.date_range(_today() - timedelta(days=120), _today() + timedelta(days=30))]
    MarketStore(root / "data" / "market").save_calendar(days, [d for d in days if d.weekday() < 5])


def _signals(root: Path, day: date, *rows: tuple[str, str]) -> Path:
    path = root / "output" / "signals" / f"{day}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([(day, s, "ma_cross", a, 10.0) for s, a in rows],
                 columns=["date", "symbol", "strategy", "action", "close"]).to_csv(path, index=False)
    return path


def _scan(root: Path, day: date, *stocks: tuple[str, str]) -> Path:
    path = scan_meta.scan_csv_path(day, None, root / "output" / "scan")
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([(day, s, n, "ma_cross") for s, n in stocks],
                 columns=["date", "symbol", "name", "strategy"]).to_csv(path, index=False)
    return path


def _breadth(root: Path, day: date) -> None:
    MarketStore(root / "data" / "market").save_breadth(pd.DataFrame({
        "date": [day], "above20": [1], "n20": [2], "above60": [1], "n60": [2], "above200": [1], "n200": [2],
        "new_high": [3], "new_low": [4], "n_hl": [9]}))


def _open(root: Path) -> AppTest:
    at = goto_page(AppTest.from_file(str(copy_app(root)), default_timeout=30), "市场概览")
    assert not at.exception, at.exception
    return at


def _htmls(at: AppTest) -> list[str]:
    return [b for e in at.get("html") if not (b := e.proto.body).lstrip().startswith("<style>")]


def _rows(at: AppTest) -> dict[str, str]:
    rows = [h for h in _htmls(at) if h.startswith('<div class="qd-facts')]
    return {re.search(r'qd-facts-title">([^<]*)<', h).group(1): h for h in rows}


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _links(at: AppTest) -> dict[str, str]:
    return {el.proto.label: el.proto.page for el in at.main.get("page_link")}


def _trend(at: AppTest) -> tuple[str, list[str]]:
    [head] = [h for h in _htmls(at) if 'class="qd-section">趋势宽度' in h]
    return head, [h for h in _htmls(at) if '<div class="qd-card-label">站上 ' in h or "52 周新高 / 新低" in h]


def test_nothing_of_your_own_takes_no_room(tmp_path):
    at = _open(tmp_path)
    assert _rows(at) == {} and not [h for h in _htmls(at) if TITLE in h]


def test_the_three_rows_say_what_you_hold_and_what_was_reported(tmp_path):
    _calendar(tmp_path)
    _trade(tmp_path, MIDEA, _weekday(3))
    _trade(tmp_path, CMB, _weekday(3), price=42.0)
    _prices(tmp_path, MIDEA, 75.0, 80.0)
    _prices(tmp_path, CMB, 42.0, 41.0)
    _signals(tmp_path, _today(), ("600519", "BUY"), ("000651", "BUY"), ("000333", "SELL"))
    _scan(tmp_path, _today(), MOUTAI, CMB, MOUTAI)
    at = _open(tmp_path)
    rows = _rows(at)
    assert list(rows) == ["持仓", "信号跟踪", "全市场扫描"]
    assert _text(rows["持仓"]) == f"持仓 2 只 市值 12,100.00 浮动盈亏 390.00 价格截至 {_today()}"
    assert _text(rows["信号跟踪"]) == f"信号跟踪 买入 2 只 贵州茅台、000651 卖出 1 只 美的集团 {_today()}"
    assert _text(rows["全市场扫描"]) == f"全市场扫描 报出 2 只 范围未知 {_today()}"
    assert f"color: {palette.UP}" in rows["持仓"]
    links = _links(at)
    assert (links["持仓明细"], links["信号明细"], links["扫描明细"]) == ("positions", "signals", "signals")
    asked = {el.proto.label: el.proto.query_string for el in at.main.get("page_link")}
    assert (asked["信号明细"], asked["扫描明细"]) == ("view=track", "view=scan"), "要直接打开对应的那一份"


def test_the_holdings_row_repeats_the_report_pages_numbers(tmp_path):
    for stock, price in ((MIDEA, 75.0), (MOUTAI, 1450.0), (CMB, 42.0)):
        _trade(tmp_path, stock, _weekday(5), price=price)
    _trade(tmp_path, MIDEA, _weekday(2), kind="sell", shares=40.0, price=78.0)
    _prices(tmp_path, MIDEA, 75.0, 71.33)
    _prices(tmp_path, MOUTAI, 1450.0, 1402.5)
    at = _open(tmp_path)
    row = _text(_rows(at)["持仓"])
    assert "3 只" in row and "另有 1 只还没有行情，没有算进去" in row, row
    report = {m.group(1): m.group(2) for h in _htmls(goto_page(at, "持仓与盈亏"))
              if (m := re.search(r'qd-metric-label">([^<]*)</div><div class="qd-metric-value"[^>]*>([^<]*)<', h))}
    assert f"市值 {report['当前持仓市值']} 浮动盈亏 {report['浮动盈亏']}" in row, (row, report)


def test_your_own_block_comes_after_the_notices_and_before_the_market(tmp_path):
    _trade(tmp_path, MIDEA, _weekday(2), stop_plan=73.0)
    _prices(tmp_path, MIDEA, 75.0, 72.0, 71.5)
    body = "".join(_htmls(_open(tmp_path)))
    assert body.index("跌破了计划止损价") < body.index(f">{TITLE}<") < body.index(">指数行情<")


def test_old_numbers_lose_their_colour_and_say_how_far_behind(tmp_path):
    _calendar(tmp_path)
    _trade(tmp_path, MIDEA, _weekday(30))
    _prices(tmp_path, MIDEA, 75.0, 80.0, until=_weekday(20))
    _signals(tmp_path, _weekday(1), ("600519", "BUY"))
    _scan(tmp_path, _weekday(40), MOUTAI)
    rows = _rows(_open(tmp_path))
    for title, n in (("持仓", 20), ("信号跟踪", 1), ("全市场扫描", 40)):
        assert _text(rows[title]).endswith(f"落后 {n} 个交易日"), rows[title]
        assert "qd-stale" in rows[title] and "color:" not in rows[title], rows[title]


def test_only_some_prices_behind_counts_them_and_keeps_the_colour(tmp_path):
    _calendar(tmp_path)
    for stock in (MIDEA, MOUTAI, CMB):
        _trade(tmp_path, stock, _weekday(30))
    _prices(tmp_path, MIDEA, 75.0, 80.0)
    _prices(tmp_path, MOUTAI, 75.0, 80.0, until=_weekday(3))
    _prices(tmp_path, CMB, 75.0, 80.0, until=_weekday(20))
    row = _rows(_open(tmp_path))["持仓"]
    assert _text(row).endswith(f"价格截至 {_today()}，有的更早 2 只最多落后 20 个交易日"), row
    assert "qd-facts qd-stale" not in row and f"color: {palette.UP}" in row


@pytest.mark.parametrize("back, says, old", [(0, "", False), (2, "不确定是不是最新", False), (30, "已过去", True)])
def test_without_a_calendar_the_age_is_given_in_days(tmp_path, back, says, old):
    _signals(tmp_path, _weekday(back), ("600519", "BUY"))
    row = _rows(_open(tmp_path))["信号跟踪"]
    days = (_today() - _weekday(back)).days
    tail = {0: f"{_today()}", 2: f"已过去 {days} 天，不确定是不是最新", 30: f"已过去 {days} 天"}[back]
    assert says in _text(row) and _text(row).endswith(tail), row
    assert ("qd-facts qd-stale" in row) is old


def test_empty_pieces_have_their_own_words_and_a_way_forward(tmp_path):
    _signals(tmp_path, _today())
    at = _open(tmp_path)
    rows = _rows(at)
    assert _text(rows["持仓"]) == "持仓 还没有交易记录" and _links(at)["去记账"] == "journal"
    assert _text(rows["信号跟踪"]) == f"信号跟踪 没有新信号 {_today()}"
    assert _text(rows["全市场扫描"]) == "全市场扫描 还没有结果" and _links(at)["去运行"] == "console"


def test_everything_sold_is_not_the_same_as_never_traded(tmp_path):
    _trade(tmp_path, MIDEA, _weekday(5))
    _trade(tmp_path, MIDEA, _weekday(2), kind="sell")
    assert _text(_rows(_open(tmp_path))["持仓"]) == "持仓 目前没有持仓"


def test_holdings_without_any_price_do_not_show_a_zero(tmp_path):
    _trade(tmp_path, MIDEA, _weekday(5))
    assert _text(_rows(_open(tmp_path))["持仓"]) == "持仓 1 只 还没有行情，算不出市值与浮动盈亏"


def test_broken_files_are_named_as_unreadable_and_the_market_still_renders(tmp_path):
    ledger = tmp_path / store.TRADES_PATH
    ledger.parent.mkdir(parents=True)
    ledger.write_text("这不是账本\n", encoding="utf-8")
    _signals(tmp_path, _today()).write_text("", encoding="utf-8")
    _scan(tmp_path, _today()).write_text("x\n1\n", encoding="utf-8")
    at = _open(tmp_path)
    rows = _rows(at)
    assert _text(rows["持仓"]) == "持仓 交易记录读不出来，算不出持仓"
    for title in ("信号跟踪", "全市场扫描"):
        assert _text(rows[title]) == f"{title} 这一份结果读不出来 {_today()}"
    assert any("上证指数" in h for h in _htmls(at))


def test_more_than_three_names_are_cut_short_but_still_counted(tmp_path):
    _signals(tmp_path, _today(), *((s, "BUY") for s in ("000333", "600519", "600036", "000651")))
    assert "买入 4 只 000333、600519、600036 等" in _text(_rows(_open(tmp_path))["信号跟踪"])


def test_the_ledger_is_read_once_per_page_not_on_every_refresh(tmp_path, monkeypatch):
    _trade(tmp_path, MIDEA, _weekday(5))
    _prices(tmp_path, MIDEA, 75.0)
    calls = []
    real = store.load_trades
    monkeypatch.setattr(store, "load_trades", lambda *a, **k: calls.append(1) or real(*a, **k))
    at = _open(tmp_path)
    import pages_home
    assert _rows(at) and len(calls) == 1, calls
    for name in ("_render_live", "_live_30", "_live_60"):
        assert "mine_ui" not in getattr(pages_home, name).__code__.co_names, name


def test_trend_numbers_behind_the_market_are_greyed_and_counted(tmp_path):
    _calendar(tmp_path)
    _breadth(tmp_path, _weekday(45))
    head, cards = _trend(_open(tmp_path))
    assert f"收盘数据截至 {_weekday(45)}" in head and "落后 45 个交易日" in head, head
    assert len(cards) == 4 and all(c.startswith('<div class="qd-stale">') for c in cards), cards


def test_trend_numbers_of_the_last_closed_day_look_normal(tmp_path):
    _calendar(tmp_path)
    _breadth(tmp_path, _today())
    head, cards = _trend(_open(tmp_path))
    assert "qd-pill-stale" not in head and len(cards) == 4 and not [c for c in cards if "qd-stale" in c]


def test_trend_without_a_calendar_says_how_old_it_is(tmp_path):
    _breadth(tmp_path, _weekday(45))
    head, cards = _trend(_open(tmp_path))
    assert f"已过去 {(_today() - _weekday(45)).days} 天" in head and "个交易日</span>" not in head, head
    assert all("qd-stale" in c for c in cards)
