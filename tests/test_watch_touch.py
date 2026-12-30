from dataclasses import replace
from datetime import date, datetime

from quant.market.sources import StockQuote
from quant.watch import touch, words
from quant.watch.watchlist import Holding

PREV = date(2026, 12, 29)
HELD = Holding(symbol="000333", name="美的集团", stop=75.00, ref_close=76.00, ref_day=PREV)


def _quote(price, *, low=None, prev=76.00, at="10:32:07", halted=False, opened=True,
           limit_down=68.40) -> StockQuote:
    return StockQuote(symbol="000333", name="美的集团", price=price, prev_close=prev,
                      open=prev if opened else 0.0, high=max(price, prev),
                      low=price if low is None else low, volume=1e6, amount=1e8,
                      ts=datetime.fromisoformat(f"2026-12-30T{at}"), halted=halted,
                      limit_up=83.60, limit_down=limit_down, source="tencent")


def test_a_holding_without_a_planned_stop_has_no_level():
    assert touch.levels(replace(HELD, stop=None), _quote(74.0), PREV) == []


def test_the_stop_is_used_as_is_on_an_ordinary_day():
    assert touch.levels(HELD, _quote(74.0), PREV) == [touch.Level(75.00)]


def test_an_ex_dividend_day_scales_the_stop_with_the_previous_close():
    [at] = touch.levels(HELD, _quote(68.0, prev=68.40), PREV)
    assert at == touch.Level(67.50, was=75.00)
    assert not touch.hit(_quote(68.0, prev=68.40), at)


def test_stale_local_bars_cannot_tell_an_ex_dividend_day_so_the_stop_stays_and_says_so():
    stale = replace(HELD, ref_day=date(2026, 12, 25))
    assert touch.levels(stale, _quote(68.0, prev=68.40), PREV) == [touch.Level(75.00, unchecked=True)]
    never = replace(HELD, ref_day=None, ref_close=None)
    assert [at.unchecked for at in touch.levels(never, _quote(74.0), PREV)] == [True]
    assert [at.unchecked for at in touch.levels(HELD, _quote(74.0), None)] == [True]


TODAYS = replace(HELD, stop=None, stop_today=75.00, ref_day=None, ref_close=None,
                 bought_today=True, all_today=True)


def test_a_stop_typed_in_today_for_todays_purchase_needs_no_checking():
    assert touch.levels(TODAYS, _quote(74.0), PREV) == [touch.Level(75.00, today=True)]


def test_a_stop_typed_in_today_is_not_scaled_on_an_ex_dividend_day():
    fresh = replace(HELD, stop=None, stop_today=66.00, bought_today=True, all_today=True)
    assert touch.levels(fresh, _quote(68.0, prev=68.40), PREV) == [touch.Level(66.00, today=True)]


def test_a_higher_stop_on_todays_purchase_is_watched_next_to_the_earlier_one():
    ex = _quote(68.0, prev=68.40)
    both = replace(HELD, bought_today=True)
    earlier = touch.Level(67.50, was=75.00)
    assert touch.levels(replace(both, stop_today=70.00), ex, PREV) == [earlier, touch.Level(70.00, today=True)]
    assert touch.levels(replace(both, stop_today=67.00), ex, PREV) == [earlier]
    assert touch.levels(replace(both, stop_today=67.50), ex, PREV) == [earlier]
    stale = replace(both, ref_day=date(2026, 12, 25))
    assert touch.levels(replace(stale, stop_today=75.00), _quote(74.0), PREV) == \
        [touch.Level(75.00, unchecked=True)]
    assert touch.levels(replace(stale, stop_today=76.00), _quote(74.0), PREV) == \
        [touch.Level(75.00, unchecked=True), touch.Level(76.00, today=True)]


def test_each_level_of_a_stock_is_remembered_under_its_own_name():
    assert touch.key("000333", False) == "touch:000333"
    assert touch.key("000333", True) == "touch:000333:today"


AT = touch.Level(75.00)
AT_TODAY = touch.Level(75.00, today=True)


def test_reaching_the_stop_counts_and_so_does_having_been_there_earlier_today():
    assert touch.hit(_quote(75.00), AT)
    assert touch.hit(_quote(74.99), AT)
    assert not touch.hit(_quote(75.01), AT)
    assert touch.hit(_quote(75.60, low=74.90), AT)


def test_for_shares_bought_today_the_days_low_does_not_count_only_the_price_now():
    assert not touch.hit(_quote(75.60, low=74.90), AT_TODAY)
    assert touch.hit(_quote(75.00, low=74.90), AT_TODAY)
    assert touch.hit(_quote(74.99), AT_TODAY)


def test_a_stock_that_is_not_trading_never_touches():
    for at in (AT, AT_TODAY):
        assert not touch.hit(_quote(74.0, halted=True), at)
        assert not touch.hit(_quote(74.0, opened=False), at)


def test_only_a_close_under_the_stop_is_a_breach():
    assert touch.below(_quote(74.99), 75.00)
    assert not touch.below(_quote(75.00), 75.00)
    assert not touch.below(_quote(74.0, halted=True), 75.00)


def _text(holding=HELD, quote=None, at=None, **kwargs) -> str:
    quote = quote or _quote(74.70, low=74.60)
    kwargs.setdefault("other", None)
    return touch.describe(holding, at or touch.levels(holding, quote, PREV)[0], quote, **kwargs)


def test_the_alert_says_price_stop_gap_low_and_the_quotes_own_time():
    assert _text() == ("美的集团 000333 现价 74.70，计划止损价 75.00，低 0.4%；今天最低 74.60，"
                       "行情时间 10:32:07。收盘仍低于 75.00 才算跌破。")


def test_landing_exactly_on_the_stop_is_worded_as_touching_it():
    assert "现价 75.00，计划止损价 75.00，正好碰到；" in _text(quote=_quote(75.00))


def test_a_tiny_gap_is_not_rounded_to_zero():
    assert "低 0.04%；" in _text(quote=_quote(74.97))


def test_a_price_back_above_the_stop_is_reported_as_touched_earlier():
    text = _text(quote=_quote(75.60, low=74.90))
    assert text.startswith("美的集团 000333 今天最低 74.90，碰过计划止损价 75.00；现价 75.60 已经回到上方，")


def test_before_the_open_the_price_is_called_the_opening_price():
    assert "开盘价 74.70，" in _text(quote=_quote(74.70, at="09:25:03"))


def test_notes_for_limit_down_and_for_shares_bought_today():
    assert _text(quote=_quote(68.40)).endswith("已跌停，可能卖不出。")
    assert "已跌停" not in _text(quote=_quote(68.40, limit_down=None))
    assert _text(TODAYS).endswith("今天买入，明天才能卖。")
    mixed = replace(HELD, stop=70.00, stop_today=75.00, bought_today=True)
    assert _text(mixed, at=touch.Level(70.00)).endswith("其中今天买入的部分明天才能卖。")
    assert _text(mixed, at=AT_TODAY).endswith("这是今天买入那部分的止损价，这部分明天才能卖。")


def test_notes_for_an_ex_dividend_day_and_for_unchecked_bars():
    scaled = _text(quote=_quote(67.0, prev=68.40))
    assert "计划止损价 67.50" in scaled
    assert scaled.endswith("今天除权，止损价按比例折算过，原来是 75.00。")
    stale = _text(replace(HELD, ref_day=date(2026, 12, 25)))
    assert stale.endswith("本地行情没更新到上一个交易日，没法核对今天有没有除权。")


def test_notes_for_a_single_source_and_for_two_that_disagree():
    assert _text(alone="腾讯").endswith("只取到腾讯一家的行情，没能和第二家核对。")
    assert _text(other=_quote(75.10, low=75.05)).endswith("两家行情对不上：另一家今天最低 75.05。")
    assert _text(TODAYS, other=_quote(75.10, low=74.00)).endswith("两家行情对不上：另一家现价 75.10。")


def test_the_closing_line_separates_a_breach_from_a_touch_that_recovered():
    assert touch.close_line(HELD, AT, _quote(74.36), True) == \
        "止损：美的集团 000333 收 74.36，跌破计划止损价 75.00。"
    assert touch.close_line(HELD, AT, _quote(74.36), False).endswith("跌破计划止损价 75.00。")
    assert touch.close_line(HELD, AT, _quote(75.40), True) == \
        "止损：美的集团 000333 盘中碰过计划止损价 75.00，收 75.40，没有跌破。"
    assert touch.close_line(HELD, AT, _quote(75.40), False) is None


def test_the_closing_line_owns_up_to_a_touch_that_was_never_reported():
    assert touch.close_line(HELD, AT, _quote(75.40, low=74.90), False) == \
        "止损：美的集团 000333 今天最低 74.90，碰过计划止损价 75.00，盘中没报；收 75.40，没有跌破。"
    assert touch.close_line(HELD, AT, _quote(75.00), False).endswith("盘中没报；收 75.00，没有跌破。")
    assert touch.close_line(HELD, AT, _quote(75.40, low=75.01), False) is None


def test_the_closing_line_for_todays_purchase_never_goes_by_the_days_low():
    mixed = replace(HELD, stop=70.00, stop_today=75.00, bought_today=True)
    assert touch.close_line(mixed, AT_TODAY, _quote(75.40, low=74.90), False) is None
    assert touch.close_line(mixed, AT_TODAY, _quote(75.00), False) is None
    assert touch.close_line(mixed, AT_TODAY, _quote(75.40, low=74.90), True) == \
        "止损：美的集团 000333 盘中碰过今天买入那部分的计划止损价 75.00，收 75.40，没有跌破。"
    assert touch.close_line(mixed, AT_TODAY, _quote(74.36), False) == \
        "止损：美的集团 000333 收 74.36，跌破今天买入那部分的计划止损价 75.00。"
    assert touch.close_line(TODAYS, AT_TODAY, _quote(74.36), False) == \
        "止损：美的集团 000333 收 74.36，跌破计划止损价 75.00。"


def test_wording_helpers():
    assert words.price(1568) == "1568.00"
    assert (words.pct(0.004), words.pct(-0.025), words.pct(0.0004), words.pct(0)) == \
        ("0.4%", "2.5%", "0.04%", "0.0%")
    assert (words.money(8e7), words.money(1.234e8), words.money(3.2e11)) == \
        ("8,000 万元", "1.23 亿元", "3,200.00 亿元")
    assert (words.span(0), words.span(59.6), words.span(130), words.span(3600), words.span(5415)) == \
        ("0 秒", "1 分", "2 分 10 秒", "1 小时", "1 小时 30 分 15 秒")
    assert words.month_day(date(2026, 12, 29)) == "12 月 29 日"
    assert words.names(["甲", "乙", "丙"]) == "甲、乙、丙"
    assert words.names(["甲", "乙", "丙", "丁"]) == "甲、乙、丙 等 4 只"
