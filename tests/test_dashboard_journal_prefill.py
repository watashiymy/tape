"""从信号点「＋ 记一笔」之后：日期与股数预填成什么，说明怎么写，保存下来是什么。"""
from datetime import date, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from quant.config import load_settings
from quant.journal import schema, store
from quant.market.session import Calendar
from quant.market.store import MarketStore
from tests.conftest import app_module, click_row_button, copy_app, goto_page

ROOT = Path(__file__).resolve().parent.parent
COSTS = load_settings(ROOT / "config" / "settings.yaml").costs
TODAY = date.today()
FRI, MON = date(2026, 8, 21), date(2026, 8, 24)


@pytest.fixture
def root(tmp_path) -> Path:
    config = tmp_path / "config" / "settings.yaml"
    config.parent.mkdir()
    config.write_bytes((ROOT / "config" / "settings.yaml").read_bytes())
    return tmp_path


def _calendar(root: Path, first: date, last: date, *, closed: tuple[date, ...] = ()) -> None:
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    MarketStore(root / "data" / "market").save_calendar(
        days, [d for d in days if d.weekday() < 5 and d not in closed])


def _signal(root: Path, day: date, action: str = "buy") -> None:
    out = root / "output" / "signals"
    out.mkdir(parents=True)
    (out / f"{day}.csv").write_text(
        f"date,symbol,strategy,action,close\n{day},000333,ma_cross,{action},71.5\n", encoding="utf-8")


def _trade(root: Path, kind: str, shares: float, day: date) -> None:
    row = dict(date=day, symbol="000333", name="美的集团", kind=kind, shares=shares, price=70.0,
               source="ma_cross")
    store.append_trade(schema.apply_defaults(row, costs=COSTS), root / store.TRADES_PATH)


def _record(root: Path) -> AppTest:
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    at = click_row_button(goto_page(at, "信号"), "记账", 0, "＋ 记一笔")
    # 跳页是应用自己做的，AppTest 不知道换了页，下一次 run 会回到「信号」页。
    at = goto_page(at, "记账")
    assert not at.exception, at.exception
    return at


def _values(at: AppTest) -> tuple:
    return at.date_input(key="journal_date").value, at.number_input(key="journal_shares").value


def _note(at: AppTest) -> str:
    return "".join(c.value for c in at.main.caption if c.value.startswith("已按「"))


def test_next_trading_day_skips_days_off_and_admits_what_it_does_not_know(root):
    AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    jui = app_module("journal_ui")
    cal = Calendar(first=FRI, last=date(2026, 8, 25), trading=frozenset({FRI, date(2026, 8, 25)}))
    assert jui.next_trading_day(FRI, cal) == date(2026, 8, 25)
    assert jui.next_trading_day(date(2026, 8, 25), cal) is None, "日历到头了"
    assert jui.next_trading_day(FRI - timedelta(days=5), cal) is None, "日历开头之前的不知道"
    assert jui.next_trading_day(FRI, None) is None


def test_a_friday_signal_prefills_monday(root):
    _calendar(root, FRI, date(2026, 8, 31))
    _signal(root, FRI)
    at = _record(root)
    assert _values(at) == (MON, None)
    assert _note(at).endswith("日期是信号日的下一个交易日。与实际不符的请改掉。")


def test_the_date_stays_empty_while_the_next_trading_day_is_still_ahead(root):
    ahead = TODAY + timedelta(days=3)
    days = [TODAY + timedelta(days=n) for n in range(4)]
    MarketStore(root / "data" / "market").save_calendar(days, [TODAY, ahead])
    _signal(root, TODAY)
    at = _record(root)
    assert _values(at)[0] is None
    assert f"最早 {ahead} 才能成交" in _note(at), _note(at)

    at.number_input(key="journal_price").set_value(71.5)
    at.number_input(key="journal_shares").set_value(100.0)
    at = at.run()
    assert _values(at)[0] is None, "填了别的格子，留空的日期自己变回今天了"
    assert "None" not in "".join(e.proto.body for e in at.get("html"))
    assert f"最早 {ahead} 才能成交" in _note(at), "填了别的格子，说明就不见了"

    at = at.button(key="journal_submit").click().run()
    assert "缺少成交日期" in "".join(e.value for e in at.error)
    assert not (root / store.TRADES_PATH).exists()

    at.date_input(key="journal_date").set_value(TODAY)
    at = at.run().run()
    assert _values(at)[0] == TODAY, "自己选的日期要留得住"


@pytest.mark.parametrize("last", [None, FRI], ids=["没有日历", "日历到信号日为止"])
def test_without_calendar_coverage_the_date_is_left_to_the_user(root, last):
    if last:
        _calendar(root, FRI - timedelta(days=10), last)
    _signal(root, FRI)
    at = _record(root)
    assert _values(at)[0] is None
    assert _note(at).endswith("日期先空着。"), "什么都没替他填，就不说「请改掉」"


def test_a_sell_signal_prefills_the_shares_held_now_and_can_be_saved(root):
    _calendar(root, FRI, date(2026, 8, 31))
    _signal(root, FRI, "sell")
    _trade(root, "buy", 1000.0, date(2026, 8, 3))
    _trade(root, "sell", 400.0, date(2026, 8, 10))
    at = _record(root)
    assert _values(at) == (MON, 600.0)
    assert "现在持有的 600 股" in _note(at)

    at.number_input(key="journal_price").set_value(75.0)
    at = at.run()
    at = at.button(key="journal_submit").click().run()
    assert not at.exception and not at.error
    assert not any("超过" in w.value for w in at.warning), "按现有股数卖出，不该说卖超"
    saved = store.load_trades(root / store.TRADES_PATH).iloc[-1]
    assert (saved["kind"], saved["shares"], str(saved["date"])[:10], saved["price"]) == \
        ("sell", 600.0, "2026-08-24", 75.0)
    assert _values(at)[1] is None and not _note(at), "记完之后股数与说明都该清掉"


@pytest.mark.parametrize("sold", [None, 1000.0, 1200.0], ids=["从没买过", "已经卖完", "卖得比买的多"])
def test_a_sell_signal_without_a_holding_leaves_the_shares_empty(root, sold):
    _calendar(root, FRI, date(2026, 8, 31))
    _signal(root, FRI, "sell")
    if sold:
        _trade(root, "buy", 1000.0, date(2026, 8, 3))
        _trade(root, "sell", sold, date(2026, 8, 10))
    at = _record(root)
    assert _values(at) == (MON, None)
    assert "账上没有它的持仓" in _note(at)


def test_a_buy_signal_never_prefills_shares(root):
    _calendar(root, FRI, date(2026, 8, 31))
    _signal(root, FRI)
    _trade(root, "buy", 1000.0, date(2026, 8, 3))
    at = _record(root)
    assert _values(at) == (MON, None)
    assert "持有的" not in _note(at)


def test_the_note_goes_away_once_the_code_is_changed(root):
    _calendar(root, FRI, date(2026, 8, 31))
    _signal(root, FRI)
    at = _record(root)
    at.text_input(key="journal_symbol").set_value("600519")
    at = at.run()
    assert not _note(at)
    at.text_input(key="journal_symbol").set_value("000333")
    assert not _note(at.run()), "说明作废之后不该又冒出来"


def _follow(root: Path, why: str, symbol: str = "000333") -> AppTest:
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    at.query_params["why"], at.query_params["symbol"] = why, symbol
    at = goto_page(at, "记账")
    assert not at.exception, at.exception
    return at


def _form(at: AppTest) -> tuple:
    return (at.text_input(key="journal_symbol").value, at.session_state["journal_kind"], *_values(at))


def _captions(at: AppTest) -> str:
    return "".join(c.value for c in at.main.caption)


def test_coming_from_a_breach_the_form_is_filled_as_a_sell_of_everything_held(root):
    _trade(root, "buy", 1000.0, date(2026, 8, 3))
    _trade(root, "sell", 400.0, date(2026, 8, 10))
    at = _follow(root, "stop")
    assert _form(at) == ("000333", "sell", TODAY, 600.0)
    assert "跌破止损" in _captions(at) and "现在持有的 600 股" in _captions(at), _captions(at)
    assert "美的集团" in "".join(e.proto.body for e in at.get("html")), "账上有名称，核对那一行要带出来"

    at.number_input(key="journal_shares").set_value(200.0)
    at.number_input(key="journal_price").set_value(68.5)
    at = at.run()
    assert _form(at)[3] == 200.0, "改过的股数又被预填冲掉了"
    at = at.button(key="journal_submit").click().run()
    assert not at.exception and not at.error, [e.value for e in at.error]
    saved = store.load_trades(root / store.TRADES_PATH).iloc[-1]
    assert (saved["kind"], saved["symbol"], saved["name"], saved["shares"]) == ("sell", "000333", "美的集团", 200.0)
    assert "跌破止损" not in _captions(at) and _form(at)[0] == "", "记完之后不该又填回来"


def test_a_missed_buy_leaves_the_date_to_the_user_and_mentions_bonus_shares(root):
    _trade(root, "sell", 400.0, date(2026, 8, 10))
    at = _follow(root, "missed")
    assert _form(at) == ("000333", "buy", None, None)
    assert "早于那笔卖出" in _captions(at) and "送股、转增" in _captions(at), _captions(at)
    assert at.text_input(key="journal_other_symbol").value == "000333", "改记送股时不用再敲一遍代码"


def test_records_that_need_fixing_are_the_only_ones_listed(root):
    _trade(root, "buy", 1000.0, date(2026, 8, 3))
    store.append_trade(schema.apply_defaults(dict(date=date(2026, 8, 3), symbol="600519", kind="buy", shares=100.0,
                                                  price=1400.0), costs=COSTS), root / store.TRADES_PATH)
    at = _follow(root, "records")
    assert at.multiselect(key="journal_filter_symbols").value == ["000333"]
    assert "筛出 1 / 2 条" in _captions(at), _captions(at)
    assert any("000333" in t.value and "清除筛选" in t.value for t in at.toast), [t.value for t in at.toast]
    assert _form(at)[0] == "", "只是去看记录，上面的表单不该跟着动"
    at = at.button(key="journal_filter_clear").click().run()
    assert "筛出" not in _captions(at), "清除之后又被筛回来了"

    at.date_input(key="journal_filter_start").set_value(TODAY)
    at = at.run()
    assert "筛出 0 / 2 条" in _captions(at), "前提：之前筛过别的"
    at.query_params["why"], at.query_params["symbol"] = "records", "000333"
    assert "筛出 1 / 2 条" in _captions(at.run()), "之前筛的没清掉，要看的那条出不来"


@pytest.mark.parametrize("why, symbol", [("records", "999999"), ("stop", ""), ("别的", "000333")],
                         ids=["账上没有这只", "没带代码", "不认识的来由"])
def test_a_link_that_does_not_fit_the_ledger_changes_nothing_harmful(root, why, symbol):
    _trade(root, "buy", 1000.0, date(2026, 8, 3))
    at = _follow(root, why, symbol)
    assert _form(at)[0] == "" and at.multiselect(key="journal_filter_symbols").value == []
    assert not at.toast, [t.value for t in at.toast]


def test_coming_from_the_chart_does_not_bring_back_an_old_note(root):
    _calendar(root, FRI, date(2026, 8, 31))
    _signal(root, FRI)
    at = _record(root)
    assert _note(at)
    at.session_state["journal_prefill"] = {"symbol": "000333", "why": "chart"}
    at = at.run()
    assert _form(at)[:3] == ("000333", "buy", TODAY)
    assert not _note(at), "这次是从图上过来的，说明却还写着按信号预填"
