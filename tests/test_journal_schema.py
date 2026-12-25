from datetime import date

import pandas as pd
import pytest

from quant.backtest.costs import commission, stamp_tax
from quant.config import Costs, StampTaxRule
from quant.journal import schema

CFG = Costs(
    commission_rate=0.00025, commission_min=5.0, slippage=0.001,
    stamp_tax=(StampTaxRule(rate=0.001, until=date(2023, 8, 27)),
               StampTaxRule(rate=0.0005, frm=date(2023, 8, 28))),
)

TODAY = date(2026, 8, 28)


def _buy(**over) -> dict:
    row = dict(date=date(2026, 8, 27), symbol="000333", kind="buy",
               shares=100.0, price=71.5, source="discretionary")
    row.update(over)
    return row


def _sell(**over) -> dict:
    return _buy(kind="sell", **over)


def codes(issues) -> set[str]:
    return {i.code for i in issues}


def test_four_kinds_exist():
    assert set(schema.KINDS) == {"buy", "sell", "adjust", "dividend"}


def test_columns_match_design_field_table():
    # 用户已有的 trades.csv 就是这些列：增删或改名之后，旧文件会因为列不匹配读不出来。
    assert schema.COLUMNS == (
        "trade_id", "date", "time", "symbol", "name", "kind",
        "shares", "price", "amount", "fee", "tax",
        "source", "stop_plan", "reason", "note",
    )


def test_sources_are_derived_from_the_strategy_registry():
    from quant.strategy import REGISTRY

    assert schema.SOURCES == tuple(REGISTRY) + ("discretionary", "other")
    for key in ("ma_cross", "donchian", "tsmom"):
        assert key in schema.SOURCES, f"SOURCES 缺 {key}"


def test_sources_follow_a_new_strategy_registration():
    import importlib

    from quant.strategy import REGISTRY
    from quant.strategy.base import Strategy

    class Fake(Strategy):
        name = "fake_v99"
        label = "假策略"

        def generate_positions(self, df):
            raise NotImplementedError

    REGISTRY["fake_v99"] = Fake
    try:
        # SOURCES 在 import 时求值，重新加载模块才看得到新注册的策略。
        reloaded = importlib.reload(schema)
        assert "fake_v99" in reloaded.SOURCES
        assert reloaded.SOURCES[-2:] == ("discretionary", "other")
    finally:
        del REGISTRY["fake_v99"]
        importlib.reload(schema)


def test_only_impossible_facts_block():
    assert schema.BLOCKING_CODES == frozenset({
        schema.MISSING, schema.BAD_KIND, schema.BAD_NUMBER,
        schema.BAD_DATE, schema.FUTURE_DATE,
    })
    for code in (schema.PRICE_OUT_OF_RANGE, schema.OVERSELL, schema.ODD_LOT,
                 schema.SYMBOL_UNKNOWN, schema.SYMBOL_FORMAT, schema.NON_TRADING_DAY):
        assert code not in schema.BLOCKING_CODES


def test_future_date_blocks():
    issues = schema.validate_trade(_buy(date=date(2026, 8, 29)), today=TODAY)

    assert schema.FUTURE_DATE in codes(issues)
    assert schema.has_blocking(issues)


def test_today_is_not_a_future_date():
    assert not schema.has_blocking(schema.validate_trade(_buy(date=TODAY), today=TODAY))


def test_price_far_outside_day_range_warns_but_never_blocks():
    ctx = schema.Context(price_range=(7.10, 7.30))

    issues = schema.validate_trade(_buy(symbol="601398", price=71.5), today=TODAY, context=ctx)

    assert schema.PRICE_OUT_OF_RANGE in codes(issues)
    assert not schema.has_blocking(issues)
    msg = next(i.message for i in issues if i.code == schema.PRICE_OUT_OF_RANGE)
    assert "7.10" in msg and "7.30" in msg


def test_price_inside_day_range_is_silent():
    ctx = schema.Context(price_range=(7.10, 7.30))
    assert codes(schema.validate_trade(_buy(price=7.15), today=TODAY, context=ctx)) == set()


def test_price_range_boundaries_are_inclusive():
    ctx = schema.Context(price_range=(7.10, 7.30))
    assert codes(schema.validate_trade(_buy(price=7.10), today=TODAY, context=ctx)) == set()
    assert codes(schema.validate_trade(_buy(price=7.30), today=TODAY, context=ctx)) == set()


def test_no_price_range_means_no_guess():
    assert codes(schema.validate_trade(_buy(price=999.0), today=TODAY)) == set()


def test_oversell_warns_but_never_blocks():
    ctx = schema.Context(position_shares=100.0)

    issues = schema.validate_trade(_sell(shares=500.0), today=TODAY, context=ctx)

    assert schema.OVERSELL in codes(issues)
    assert not schema.has_blocking(issues)
    assert "100" in next(i.message for i in issues if i.code == schema.OVERSELL)


def test_sell_within_position_is_silent():
    ctx = schema.Context(position_shares=500.0)
    assert codes(schema.validate_trade(_sell(shares=500.0), today=TODAY, context=ctx)) == set()


def test_unknown_position_means_no_oversell_check():
    assert codes(schema.validate_trade(_sell(shares=500.0), today=TODAY)) == set()


def test_odd_lot_buy_warns_but_never_blocks():
    issues = schema.validate_trade(_buy(shares=150.0), today=TODAY)

    assert schema.ODD_LOT in codes(issues)
    assert not schema.has_blocking(issues)


def test_odd_lot_rule_does_not_apply_to_sell():
    assert codes(schema.validate_trade(_sell(shares=150.0), today=TODAY)) == set()


def test_without_a_local_listing_nothing_is_said_about_the_symbol():
    issues = schema.validate_trade(_buy(symbol="000333"), today=TODAY,
                                   context=schema.Context(names={}))
    assert schema.SYMBOL_UNKNOWN not in codes(issues), "本地还没有清单，说不出它在不在里面"


def test_symbol_not_in_listing_warns_but_never_blocks():
    ctx = schema.Context(names={"600519": "贵州茅台"})

    issues = schema.validate_trade(_buy(symbol="000333"), today=TODAY, context=ctx)

    assert schema.SYMBOL_UNKNOWN in codes(issues)
    assert not schema.has_blocking(issues)


def test_symbol_in_listing_is_silent():
    ctx = schema.Context(names={"000333": "美的集团"})
    assert codes(schema.validate_trade(_buy(), today=TODAY, context=ctx)) == set()


def test_no_listing_means_no_symbol_warning():
    assert codes(schema.validate_trade(_buy(), today=TODAY)) == set()


def test_non_trading_day_warns_but_never_blocks():
    ctx = schema.Context(trading_days=frozenset({date(2026, 8, 27), date(2026, 8, 28)}))

    issues = schema.validate_trade(_buy(date=date(2026, 8, 22)), today=TODAY, context=ctx)

    assert schema.NON_TRADING_DAY in codes(issues)
    assert not schema.has_blocking(issues)


def test_unknown_calendar_means_no_trading_day_check():
    assert codes(schema.validate_trade(_buy(date=date(2026, 8, 22)), today=TODAY)) == set()


def test_six_digit_symbol_format_warns_but_never_blocks():
    issues = schema.validate_trade(_buy(symbol="333"), today=TODAY)

    assert schema.SYMBOL_FORMAT in codes(issues)
    assert not schema.has_blocking(issues)


def test_leading_zero_symbol_is_valid():
    assert codes(schema.validate_trade(_buy(symbol="000333"), today=TODAY)) == set()


def test_buy_without_shares_blocks():
    issues = schema.validate_trade(_buy(shares=None), today=TODAY)

    assert schema.MISSING in codes(issues)
    assert schema.has_blocking(issues)
    assert any(i.field == "shares" for i in issues)


def test_buy_without_price_blocks():
    issues = schema.validate_trade(_buy(price=None), today=TODAY)
    assert schema.has_blocking(issues) and any(i.field == "price" for i in issues)


def test_sell_requires_shares_and_price():
    issues = schema.validate_trade(_sell(shares=None, price=None), today=TODAY)
    assert {i.field for i in issues if i.blocking} == {"shares", "price"}


def test_adjust_requires_shares_and_allows_negative():
    assert codes(schema.validate_trade(
        dict(date=TODAY, symbol="000333", kind="adjust", shares=-100.0), today=TODAY)) == set()
    assert codes(schema.validate_trade(
        dict(date=TODAY, symbol="000333", kind="adjust", shares=300.0), today=TODAY)) == set()

    zero = schema.validate_trade(
        dict(date=TODAY, symbol="000333", kind="adjust", shares=0.0), today=TODAY)
    assert schema.BAD_NUMBER in codes(zero) and schema.has_blocking(zero)

    missing = schema.validate_trade(
        dict(date=TODAY, symbol="000333", kind="adjust"), today=TODAY)
    assert schema.MISSING in codes(missing)


def test_dividend_requires_amount_only():
    assert codes(schema.validate_trade(
        dict(date=TODAY, symbol="000333", kind="dividend", amount=328.0), today=TODAY)) == set()

    issues = schema.validate_trade(
        dict(date=TODAY, symbol="000333", kind="dividend"), today=TODAY)
    assert schema.has_blocking(issues) and any(i.field == "amount" for i in issues)


def test_dividend_ignores_odd_lot_and_price_range_rules():
    ctx = schema.Context(price_range=(7.10, 7.30))
    assert codes(schema.validate_trade(
        dict(date=TODAY, symbol="000333", kind="dividend", amount=328.0),
        today=TODAY, context=ctx)) == set()


def test_missing_date_or_symbol_blocks():
    assert schema.has_blocking(schema.validate_trade(_buy(date=None), today=TODAY))
    assert schema.has_blocking(schema.validate_trade(_buy(symbol=""), today=TODAY))


def test_unparsable_date_blocks_and_says_so():
    issues = schema.validate_trade(_buy(date="八月二十七"), today=TODAY)
    assert schema.BAD_DATE in codes(issues) and schema.has_blocking(issues)


def test_iso_string_date_is_accepted():
    assert codes(schema.validate_trade(_buy(date="2026-08-27"), today=TODAY)) == set()


def test_unknown_kind_blocks():
    issues = schema.validate_trade(_buy(kind="split"), today=TODAY)
    assert schema.BAD_KIND in codes(issues) and schema.has_blocking(issues)


def test_negative_price_and_shares_block():
    assert schema.BAD_NUMBER in codes(schema.validate_trade(_buy(price=-7.1), today=TODAY))
    assert schema.BAD_NUMBER in codes(schema.validate_trade(_buy(shares=-100.0), today=TODAY))


def test_all_issues_are_reported_not_just_the_first():
    ctx = schema.Context(position_shares=0.0, names={"600519": "贵州茅台"})
    issues = schema.validate_trade(
        _buy(date=date(2026, 9, 1), shares=150.0), today=TODAY, context=ctx)

    assert {schema.FUTURE_DATE, schema.ODD_LOT, schema.SYMBOL_UNKNOWN} <= codes(issues)


def test_warnings_survive_alongside_a_blocking_issue():
    ctx = schema.Context(position_shares=0.0)
    issues = schema.validate_trade(_sell(date=date(2026, 9, 1), shares=500.0),
                                   today=TODAY, context=ctx)

    assert schema.FUTURE_DATE in codes(issues) and schema.OVERSELL in codes(issues)


def test_a_complete_ordinary_row_produces_nothing():
    ctx = schema.Context(names={"000333": "美的集团"}, price_range=(70.0, 72.0),
                         position_shares=1000.0, trading_days=frozenset({date(2026, 8, 27)}))
    row = dict(date=date(2026, 8, 27), time="14:35", symbol="000333", name="美的集团",
               kind="sell", shares=100.0, price=71.5, amount=7150.0, fee=5.0, tax=3.58,
               source="ma_cross", stop_plan=68.0, reason="跌破 20 日均线", note="")

    assert schema.validate_trade(row, today=TODAY, context=ctx) == []


def test_buy_fee_uses_the_backtest_commission_model():
    d = schema.apply_defaults(_buy(), costs=CFG)

    assert d["amount"] == pytest.approx(7150.0)
    # 7,150 × 0.00025 = 1.79，不足最低佣金 5 元
    assert d["fee"] == pytest.approx(5.0)
    assert d["fee"] == pytest.approx(round(commission(7150.0, CFG), 2))
    assert d["tax"] == pytest.approx(0.0)


def test_commission_above_the_floor_is_rounded_to_cents():
    d = schema.apply_defaults(_buy(shares=1000.0), costs=CFG)

    assert d["amount"] == pytest.approx(71500.0)
    # 71,500 × 0.00025 = 17.875
    assert d["fee"] == pytest.approx(17.88)


def test_sell_adds_stamp_tax_at_the_rate_of_that_day():
    d = schema.apply_defaults(_sell(shares=1000.0, date=date(2026, 8, 27)), costs=CFG)

    assert d["fee"] == pytest.approx(17.88)
    assert d["tax"] == pytest.approx(35.75)
    assert d["tax"] == pytest.approx(round(stamp_tax(71500.0, date(2026, 8, 27), CFG), 2))


def test_stamp_tax_follows_the_trade_date_not_today():
    d = schema.apply_defaults(_sell(shares=1000.0, date=date(2023, 8, 25)), costs=CFG)
    # 71,500 × 0.001：税率到 2023-08-28 才降成 0.0005
    assert d["tax"] == pytest.approx(71.50)


def test_adjust_and_dividend_have_no_fees():
    adj = schema.apply_defaults(
        dict(date=TODAY, symbol="000333", kind="adjust", shares=300.0), costs=CFG)
    assert (adj["fee"], adj["tax"], adj["amount"]) == (0.0, 0.0, 0.0)

    div = schema.apply_defaults(
        dict(date=TODAY, symbol="000333", kind="dividend", amount=328.0), costs=CFG)
    assert (div["fee"], div["tax"]) == (0.0, 0.0)
    assert div["amount"] == pytest.approx(328.0)


def test_user_supplied_values_are_never_overwritten():
    d = schema.apply_defaults(_sell(shares=1000.0, fee=23.0, tax=35.0, amount=71499.0),
                              costs=CFG)

    assert (d["fee"], d["tax"], d["amount"]) == (23.0, 35.0, 71499.0)


def test_explicit_zero_fee_is_kept_not_treated_as_missing():
    assert schema.apply_defaults(_buy(fee=0.0), costs=CFG)["fee"] == 0.0


def test_name_is_filled_from_the_listing():
    d = schema.apply_defaults(_buy(), costs=CFG, names={"000333": "美的集团"})
    assert d["name"] == "美的集团"


def test_unknown_symbol_leaves_the_name_empty_rather_than_inventing_one():
    d = schema.apply_defaults(_buy(), costs=CFG, names={"600519": "贵州茅台"})
    assert d["name"] == ""


def test_user_supplied_name_wins_over_the_listing():
    d = schema.apply_defaults(_buy(name="美的集团(改名后)"), costs=CFG,
                              names={"000333": "美的集团"})
    assert d["name"] == "美的集团(改名后)"


def test_apply_defaults_returns_every_column_and_does_not_mutate_input():
    row = _buy()
    d = schema.apply_defaults(row, costs=CFG)

    assert set(d) == set(schema.COLUMNS)
    assert "fee" not in row


def test_apply_defaults_rejects_unknown_fields():
    with pytest.raises(ValueError, match="symbol_code"):
        schema.apply_defaults(_buy(symbol_code="000333"), costs=CFG)


def test_apply_defaults_leaves_broken_rows_alone_instead_of_guessing():
    d = schema.apply_defaults(_buy(shares=None), costs=CFG)
    assert d["amount"] is None and d["fee"] is None and d["tax"] is None


def test_a_cleared_date_cell_is_blank_not_a_date():
    assert schema.is_blank(pd.NaT) is True
    assert schema.parse_date(pd.NaT) is None


def test_a_row_whose_date_was_cleared_is_refused_in_words_not_with_a_crash():
    issues = schema.validate_trade(_buy(date=pd.NaT), today=TODAY)
    assert schema.MISSING in codes(issues), codes(issues)
    assert schema.has_blocking(issues)
    assert any("成交日期" in i.message for i in schema.blocking_issues(issues))


@pytest.mark.parametrize("row", [
    dict(kind="buy", shares=None, price=None),
    dict(kind="sell", shares=None, price=None),
    dict(kind="adjust", shares=None),
    dict(kind="dividend", amount=None),
    dict(kind="buy", shares="abc", price="xyz"),
    dict(kind="buy", shares=-100.0, price=71.5),
    dict(kind="sell", shares=-100.0, price=71.5),
])
def test_validation_messages_name_things_the_way_the_page_does(row):
    base = dict(date=date(2026, 8, 27), symbol="000333", source="discretionary")
    text = "；".join(i.message for i in schema.validate_trade({**base, **row}, today=TODAY))
    assert text, "前提：这一行有问题可报"
    for key in ("buy", "sell", "adjust", "dividend", "shares", "price", "amount"):
        assert key not in text, f"校验信息里冒出了内部键 {key!r}: {text}"


def test_missing_numbers_are_named_in_chinese():
    text = "；".join(i.message for i in schema.validate_trade(
        _buy(shares=None, price=None), today=TODAY))
    assert "买入必须填写股数" in text and "买入必须填写成交价" in text, text
    text = "；".join(i.message for i in schema.validate_trade(
        dict(date=date(2026, 8, 27), symbol="000333", kind="dividend", amount=None), today=TODAY))
    assert "现金分红必须填写到账金额" in text, text


def test_the_kind_names_cover_every_record_type():
    assert set(schema.KIND_NAMES) == set(schema.KINDS)


def _about_kind(row: dict) -> list:
    return [i for i in schema.validate_trade(row, today=TODAY) if i.field == "kind"]


@pytest.mark.parametrize("blank", [float("nan"), pd.NA, pd.NaT, None, "", "   "],
                         ids=["NaN", "NA", "NaT", "None", "空串", "只有空白"])
def test_a_blank_kind_is_a_missing_kind_whichever_blank_it_is(blank):
    found = _about_kind(_buy(kind=blank))
    assert [i.code for i in found] == [schema.MISSING], [(i.code, i.message) for i in found]
    assert found[0].blocking


def test_a_cleared_kind_cell_is_refused_in_the_pages_own_words():
    said = "；".join(i.message for i in _about_kind(_buy(kind=float("nan"))))
    assert "类型" in said, said
    assert "nan" not in said.lower() and "None" not in said, said
    for key in schema.KINDS:
        assert key not in said, f"校验信息里冒出了存进文件的键 {key!r}: {said}"
    for name in schema.KIND_NAMES.values():
        assert name in said, f"没告诉他可以选「{name}」: {said}"


def test_an_unknown_kind_is_quoted_and_the_choices_are_listed_by_their_page_names():
    found = _about_kind(_buy(kind="split"))
    assert [i.code for i in found] == [schema.BAD_KIND] and found[0].blocking
    said = found[0].message
    assert "split" in said, said
    for key in schema.KINDS:
        assert key not in said, f"校验信息里冒出了存进文件的键 {key!r}: {said}"
    for name in schema.KIND_NAMES.values():
        assert name in said, f"没列出「{name}」: {said}"


def test_both_kind_messages_list_the_same_names_in_the_same_order():
    listed = "/".join(schema.KIND_NAMES[k] for k in schema.KINDS)
    assert listed in _about_kind(_buy(kind=None))[0].message
    assert listed in _about_kind(_buy(kind="split"))[0].message


def _about_symbol(row: dict) -> list:
    return [i for i in schema.validate_trade(row, today=TODAY) if i.field == "symbol"]


@pytest.mark.parametrize("blank", [float("nan"), pd.NA, pd.NaT, None, "", "   "],
                         ids=["NaN", "NA", "NaT", "None", "空串", "只有空白"])
def test_a_blank_symbol_is_a_missing_symbol_whichever_blank_it_is(blank):
    found = _about_symbol(_buy(symbol=blank))
    assert [i.code for i in found] == [schema.MISSING], [(i.code, i.message) for i in found]
    assert found[0].blocking, "缺代码的行不许存进去"
    assert "代码" in found[0].message and "nan" not in found[0].message.lower(), found[0].message


# "nan" 是真敲了这三个字母，不算空格子。
@pytest.mark.parametrize("symbol", ["333", "00700", "ABC123", "0003330", "nan"])
def test_a_symbol_that_was_typed_still_only_warns(symbol):
    found = _about_symbol(_buy(symbol=symbol))
    assert [i.code for i in found] == [schema.SYMBOL_FORMAT] and not found[0].blocking, found


def test_spaces_around_a_good_symbol_are_not_a_problem():
    assert _about_symbol(_buy(symbol=" 000333 ")) == []


def _message(code: str, row: dict, **facts) -> str:
    issues = schema.validate_trade(row, today=TODAY, context=schema.Context(**facts))
    return next(i.message for i in issues if i.code == code)


def _dividend(amount: float) -> dict:
    return dict(date=date(2026, 8, 27), symbol="000333", kind="dividend", amount=amount)


def test_big_share_counts_and_amounts_are_written_out_in_full():
    assert "买入 1,000,050 股不是 100 股的整数倍" in _message(schema.ODD_LOT, _buy(shares=1000050.0))
    over = _message(schema.OVERSELL, _sell(shares=1500000.0), position_shares=1234567.0)
    assert "卖出 1,500,000 股" in over and "当前持仓 1,234,567 股" in over, over
    assert "实际 -1,500,000" in _message(schema.BAD_NUMBER, _buy(shares=-1500000.0))
    assert "实际 -1,500,000" in _message(schema.BAD_NUMBER, _dividend(-1500000.0))


def test_everyday_numbers_read_exactly_as_before():
    assert "买入 150 股不是 100 股的整数倍" in _message(schema.ODD_LOT, _buy(shares=150.0))
    over = _message(schema.OVERSELL, _sell(shares=500.0), position_shares=100.0)
    assert "卖出 500 股，超过当前持仓 100 股" in over, over
    assert _message(schema.BAD_NUMBER, _buy(shares=-100.0)).endswith("实际 -100")
    assert _message(schema.BAD_NUMBER, _buy(price=-7.1)).endswith("实际 -7.1")
    assert _message(schema.BAD_NUMBER, _dividend(-5.0)).endswith("实际 -5")
    assert _message(schema.BAD_NUMBER, _buy(shares=0.0)).endswith("实际 0")
    assert _message(schema.BAD_NUMBER, _buy(shares=-0.0)).endswith("实际 0")
    assert _message(schema.BAD_NUMBER, _buy(shares=-1e-9)).endswith("实际 0")
    assert "成交价 715 不在当日区间 [70.10, 72.30] 内" in _message(
        schema.PRICE_OUT_OF_RANGE, _buy(price=715.0), price_range=(70.1, 72.3))


def test_a_price_is_written_as_typed_not_rounded_to_six_digits():
    said = _message(schema.PRICE_OUT_OF_RANGE, _buy(price=1688.125), price_range=(1600.0, 1650.0))
    assert "成交价 1688.125 不在当日区间 [1600.00, 1650.00] 内" in said, said
    assert _message(schema.BAD_NUMBER, _buy(price=-1688.125)).endswith("实际 -1688.125")
    assert "成交价 0.9855 不在" in _message(
        schema.PRICE_OUT_OF_RANGE, _buy(price=0.9855), price_range=(1.1, 1.2))


@pytest.mark.parametrize("row, facts", [
    (_buy(shares=1000050.0), {}),
    (_buy(shares=-12345678.0, price=-1234567.5), {}),
    (_sell(shares=98765432.0), {"position_shares": 12345678.0}),
    (_buy(shares=100.0, price=1234567.125), {"price_range": (1.0, 2.0)}),
    (_dividend(-98765432.1), {}),
    (dict(date=date(2026, 8, 27), symbol="000333", kind="adjust", shares=0.0), {}),
], ids=["非整手", "负的股数与价格", "卖超", "价格越界", "负的分红", "调整为 0"])
def test_no_validation_message_is_in_scientific_notation(row, facts):
    said = "；".join(i.message for i in schema.validate_trade(
        row, today=TODAY, context=schema.Context(**facts)))
    assert said, "前提：这一行有话可说"
    assert "e+" not in said and "e-" not in said, said


def test_an_odd_symbol_is_quoted_the_way_the_page_quotes_things():
    said = _message(schema.SYMBOL_FORMAT, _buy(symbol="333"))
    assert "代码「333」不是 6 位数字" in said and "'" not in said, said
