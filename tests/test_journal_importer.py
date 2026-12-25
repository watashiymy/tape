import builtins
import io
import re
import zipfile
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from quant.config import load_settings
from quant.journal import importer, schema, store
from tests import broker_files

COSTS = load_settings(Path(__file__).resolve().parent.parent / "config" / "settings.yaml").costs
TODAY = date(2026, 12, 25)
HEADER = "成交日期,证券代码,证券名称,操作,成交数量,成交均价"
SHOWN = ("symbol", "kind", "shares", "price")


def _csv(*rows: str, header: str = HEADER) -> bytes:
    return "\n".join([header, *rows]).encode("utf-8")


def _found(content, trades=None, **over) -> importer.Preview:
    table = content if isinstance(content, importer.Table) else importer.read_table(content)
    given = dict(costs=COSTS, names={}, today=TODAY, price_range=lambda symbol, day: None) | over
    return importer.preview(table, store.empty_trades() if trades is None else trades, **given)


def _only(content, **over) -> dict:
    found = _found(content, **over)
    assert not found.broken and len(found.fresh) == 1, found
    return found.fresh[0]


def _why(content, **over) -> str:
    found = _found(content, **over)
    assert not found.lines and len(found.broken) == 1, found
    return found.broken[0][1]


def _ledger(*rows: dict) -> pd.DataFrame:
    records = [schema.apply_defaults(row, costs=COSTS) | {"trade_id": f"T{i}"} for i, row in enumerate(rows, 1)]
    return pd.DataFrame(records, columns=list(schema.COLUMNS))


def _buy(**over) -> dict:
    return dict(date=date(2026, 8, 3), symbol="000333", name="美的集团", kind="buy",
                shares=1000.0, price=71.5, source="ma_cross") | over


def _status(found: importer.Preview) -> list[str]:
    return [line.status for line in found.lines]


D3, D6, D7, D10, D12, D14, D17, D19 = (date(2026, 8, day) for day in (3, 6, 7, 10, 12, 14, 17, 19))

EXPECTED = {
    "通达信系": ([(D3, "", "000333", "buy", 1000, 71.5, 71500, 18.59, 0),
               (D10, "", "000333", "sell", 1000, 75, 75000, 19.5, 37.5)],
              {"银行转存": 1, "利息归本": 1}, ()),
    "同花顺系": ([(D3, "09:35", "600036", "buy", 300, 42.1, 12630, 3.29, 0),
               (D3, "09:35", "600036", "buy", 300, 42.1, 12630, 3.29, 0),
               (D3, "09:36", "600036", "buy", 400, 42.11, 16844, 4.38, 0),
               (D6, "", "600036", "dividend", None, None, 2000, 0, 0),
               (D7, "", "600036", "adjust", 100, None, 0, 0, 0),
               (D12, "10:02", "600036", "sell", 500, 44, 22000, 5.72, 11)],
              {"银行转证券": 1, "股息红利税补": 1, "申购配号": 1}, ()),
    "网页 CSV": ([(D12, "10:15", "600519", "buy", 100, 1480, 148000, 38.48, 0),
                (D14, "09:41", "000651", "buy", 200, 39.5, 7900, 5.08, 0),
                (D14, "14:20", "000651", "sell", 200, 39.8, 7960, 5.08, 3.98)], {}, ()),
    "Excel": ([(D17, "", "000001", "buy", 500, 11.2, 5600, 2.5, 0),
               (D17, "", "000001", "buy", 500, 11.2, 5600, 2.5, 0),
               (D19, "", "000858", "sell", 100, 128.5, 12850, 5, 6.42)], {}, ("佣金", "印花税")),
}


@pytest.mark.parametrize("name", list(broker_files.ALL))
def test_common_exports_are_read_to_the_last_number(name):
    rows, skipped, estimated = EXPECTED[name]
    found = _found(broker_files.ALL[name]())
    assert not found.broken, found.broken
    assert [tuple(record[column] for column in ("date", "time", "symbol", "kind", "shares", "price",
                                                "amount", "fee", "tax")) for record in found.fresh] == rows
    assert (dict(found.skipped), found.estimated) == (skipped, estimated)


@pytest.mark.parametrize("name", list(broker_files.ALL))
def test_nobody_s_name_account_or_balance_gets_past_the_reading(name, tmp_path):
    found = _found(broker_files.ALL[name]())
    path = tmp_path / "journal" / "trades.csv"
    importer.write([{**record, "source": "other"} for record in found.fresh], path)
    written = "".join(p.read_text(encoding="utf-8") for p in path.parent.iterdir())
    for private in (broker_files.HOLDER, broker_files.ACCOUNT, broker_files.BALANCE, "100001"):
        assert private not in repr(found) and private not in written, private


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "gbk", "gb18030", "utf-16"])
@pytest.mark.parametrize("delimiter", ["\t", ","])
def test_the_encoding_and_the_delimiter_do_not_matter(encoding, delimiter):
    text = "\r\n".join([HEADER, "20260803,000333,美的集团,买入,1000,71.5"]).replace(",", delimiter)
    record = _only(text.encode(encoding))
    assert (record["name"], record["kind"], record["shares"]) == ("美的集团", "buy", 1000)


@pytest.mark.parametrize("header", [
    "日期,代码,名称,买卖标志,成交股数,成交均价",
    "发生日期,股票代码,股票名称,业务名称,成交数量(股),成交价格(元)",
    "交易日期：,标的代码,证券简称,委托方向,成交股数（股）,成交单价",
    " 成交 日期 ,证券代码,证券名称,买入/卖出,数量,价格",
    "成交日期,证券代码,证券名称,买卖类别,委托数量,委托价格,成交数量,成交价",
])
def test_the_usual_names_for_each_column(header):
    ordered = "9000,99.9," if "委托数量" in header else ""
    record = _only(_csv(f"20260803,000333,美的集团,买入,{ordered}1000,71.5", header=header))
    assert (record["date"], *(record[column] for column in SHOWN)) == (D3, "000333", "buy", 1000, 71.5)


def test_orders_are_never_mistaken_for_fills():
    table = importer.read_table(_csv("20260803,000333,买入,1000,71.5",
                                     header="委托日期,证券代码,买卖标志,委托数量,委托价格"))
    assert table.missing == ["shares", "price"]


def test_a_missing_column_can_be_pointed_at():
    table = importer.read_table(_csv("20260803,000333,买入,1000,71.5",
                                     header="成交日期,证券代码,做了什么,成交数量,成交均价"))
    assert table.missing == ["kind"]
    pointed = table.pointing({"kind": 2})
    assert not pointed.missing
    assert _only(pointed)["kind"] == "buy"


def test_a_file_without_dates_takes_the_day_it_is_given():
    table = importer.read_table(_csv("09:40:00,600036,买入,100,41.2",
                                     header="成交时间,证券代码,操作,成交数量,成交均价"))
    assert table.missing == ["date"] and table.date_like == []
    dated = replace(table, day=D14)
    assert not dated.missing
    record = _only(dated)
    assert (record["date"], record["time"]) == (D14, "09:40")
    assert replace(dated, columns={"symbol": (1,)}).missing == ["kind", "shares", "price"], "别的列缺了照样要问"


def test_only_columns_that_hold_dates_are_offered_as_the_date():
    table = importer.read_table(_csv("20260803,000333,买入,1000,71.5,", "20260804,000333,卖出,1000,75,",
                                     "合计,,,,,", header="哪天,证券代码,操作,成交数量,成交均价,备注"))
    assert table.missing == ["date"] and table.date_like == [0]


def test_the_date_may_sit_in_the_time_column():
    table = importer.read_table(_csv("2026-08-03 09:31:00,000333,买入,1000,71.5",
                                     header="成交时间,证券代码,操作,成交数量,成交均价"))
    record = _only(table)
    assert (record["date"], record["time"]) == (D3, "09:31")


@pytest.mark.parametrize("text", ["20260803", "2026-08-03", "2026/8/3", "2026.08.03", "2026年8月3日",
                                  "20260803093100", "2026-08-03 09:31:00"])
def test_dates_in_any_usual_shape(text):
    assert _only(_csv(f"{text},000333,美的集团,买入,1000,71.5"))["date"] == D3


@pytest.mark.parametrize("text", ["2026-13-03", "8月3日", "12345678", "昨天"])
def test_a_date_that_cannot_be_read_is_said_not_guessed(text):
    assert _why(_csv(f"{text},000333,美的集团,买入,1000,71.5")) == f"日期「{text}」看不懂"


@pytest.mark.parametrize("text, clock", [("9:05", "09:05"), ("09:05:33", "09:05"), ("90533", "09:05"),
                                         ("14205900", "14:20"), ("25:00", ""), ("", ""), ("20260803", "")])
def test_times_are_kept_to_the_minute(text, clock):
    record = _only(_csv(f"20260803,{text},000333,买入,1000,71.5",
                        header="成交日期,成交时间,证券代码,操作,成交数量,成交均价"))
    assert record["time"] == clock


@pytest.mark.parametrize("text", ["000001", '="000001"', "1", "1.0", "'000001", "SZ000001", "sz.000001",
                                  "000001.SZ", "000001.XSHE", " 000001 "])
def test_codes_come_back_to_six_digits(text):
    cell = '"=""000001"""' if text.startswith("=") else text
    assert _only(_csv(f"20260803,{cell},平安银行,买入,500,11.2"))["symbol"] == "000001"


@pytest.mark.parametrize("text", ["00700", "AAPL", "0", "1234567"])
def test_a_code_that_is_not_an_a_share_is_not_padded_into_one(text):
    found = _found(_csv(f"20260803,{text},某某,买入,500,11.2"))
    assert found.broken == ((2, f"「{text}」不是 A 股的 6 位代码"),)


@pytest.mark.parametrize("written, note", [("某某控股", "文件里写的名称是「某某控股」"), ("XD美的集", ""), ("", "")])
def test_a_code_that_became_another_stock_shows_in_the_name(written, note):
    line, = _found(_csv(f"20260803,333,{written},买入,500,11.2"), names={"000333": "美的集团"}).lines
    assert (line.record["name"], line.note) == ("美的集团", note)


@pytest.mark.parametrize("text, kind", [
    ("买入", "buy"), ("证券买入清算", "buy"), ("担保品买入", "buy"), ("融资买入", "buy"), ("B", "buy"),
    ("卖出", "sell"), ("证券卖出", "sell"), ("卖券还款", "sell"), ("SELL", "sell"),
    ("红股入账", "adjust"), ("送股", "adjust"), ("转增股份", "adjust"),
    ("股息入帐", "dividend"), ("红利入账", "dividend"), ("现金分红", "dividend"), ("税后股息", "dividend"),
])
def test_the_four_kinds(text, kind):
    record = _only(_csv(f"20260803,000333,美的集团,{text},1000,71.5,2000",
                        header=HEADER + ",发生金额"))
    assert record["kind"] == kind


@pytest.mark.parametrize("text", ["银行转证券", "证券转银行", "利息归本", "新股申购", "申购配号", "融券回购", "质押回购拆出",
                                  "股息红利税补缴", "红利税", "撤单买入", "指定交易", "配售中签"])
def test_what_is_not_a_trade_is_counted_by_name(text):
    found = _found(_csv(f"20260803,000333,美的集团,{text},1000,71.5"))
    assert not found.lines and not found.broken and dict(found.skipped) == {text: 1}


@pytest.mark.parametrize("text, why", [
    ("融券卖出", "账本不记融券"),
    ("配股认购", "配股要自己记：记成一笔买入，成交价填配股价"),
    ("份额拆分", "不认识的类型「份额拆分」"),
    ("红股上市流通", "不认识的类型「红股上市流通」"),  # 入账那天已经加过一次股数
    ("", "没写是买入还是卖出"),
])
def test_what_the_ledger_cannot_hold_is_reported_with_a_reason(text, why):
    assert _why(_csv(f"20260803,000333,美的集团,{text},1000,71.5")) == why


def test_new_shares_come_in_as_a_buy_only_with_a_price():
    assert _only(_csv("20260803,000333,美的集团,新股入账,500,18.6"))["kind"] == "buy"
    assert "发行价" in _why(_csv("20260803,000333,美的集团,新股入账,500,0"))


def test_the_direction_may_be_written_in_another_column():
    record = _only(_csv("20260803,000333,证券买卖,卖出,1000,71.5",
                        header="成交日期,证券代码,业务名称,买卖标志,成交数量,成交均价"))
    assert record["kind"] == "sell"


def test_the_bank_and_the_card_number_in_a_remark_are_left_out():
    found = _found(_csv("20260803,,银行转存 某某银行(尾号6688),0,0",
                        header="成交日期,证券代码,摘要,成交数量,成交均价"))
    assert dict(found.skipped) == {"银行转存": 1}


@pytest.mark.parametrize("symbol", ["204001", "131810"])
def test_reverse_repos_are_not_trades(symbol):
    found = _found(_csv(f"20260803,{symbol},某某,卖出,1000,1.8"))
    assert dict(found.skipped) == {importer.REVERSE_REPO: 1}


def test_an_order_that_never_filled_is_not_a_trade():
    found = _found(_csv("20260803,000333,美的集团,买入,0,0"))
    assert dict(found.skipped) == {importer.NOT_FILLED: 1} and not found.broken


def test_numbers_with_separators_and_units():
    record = _only(_csv('20260803,000333,美的集团,买入,"1,000股","¥1,071.50"'))
    assert (record["shares"], record["price"]) == (1000, 1071.5)


def test_sold_shares_may_be_written_as_negative():
    assert _only(_csv("20260803,000333,美的集团,卖出,-1000,71.5"))["shares"] == 1000


@pytest.mark.parametrize("cells, why", [
    ("买入,-1000,71.5", "买入的股数是负的，可能是撤单"),
    ("买入,一千,71.5", "成交数量「一千」不是数字"),
    ("买入,1000,nan", "成交价「nan」不是数字"),
    ("买入,1000,--", "买入必须填写成交价"),
    ("卖出,,71.5", "卖出必须填写股数"),
    ("买入,1000,-3", "成交价必须为正，实际 -3"),
    ("红股入账,,", "股数调整必须填写股数"),
    ("股息入账,1000,", "分红没写到账多少钱"),
])
def test_numbers_that_do_not_hold_up_are_reported(cells, why):
    assert _why(_csv(f"20260803,000333,美的集团,{cells}")) == why


def test_shares_times_price_has_to_agree_with_the_amount():
    header = HEADER + ",成交金额"
    assert _only(_csv("20260803,000333,美的集团,买入,1000,71.5,71510.00", header=header))["shares"] == 1000
    why = _why(_csv("20260803,000333,美的集团,买入,10,71.5,71500", header=header))
    assert why == "股数 × 成交价是 715，和成交金额 71,500 对不上"


def test_a_clawed_back_dividend_is_not_booked_as_income():
    why = _why(_csv("20260803,000333,美的集团,股息入账,1000,0,-35.5", header=HEADER + ",发生金额"))
    assert "红利税" in why and "佣金" in why


def test_fees_are_what_was_really_taken():
    header = HEADER + ",成交金额,发生金额,手续费,印花税,过户费"
    # 「手续费」写的是合计：只按列加的话，印花税和过户费会多算一遍
    record = _only(_csv("20260803,000333,美的集团,卖出,1000,75,75000,74943,57.00,37.50,0.75", header=header))
    assert (record["fee"], record["tax"]) == (19.5, 37.5)


def test_fee_columns_are_added_up_when_there_is_no_net_amount():
    record = _only(_csv("20260803,000333,美的集团,买入,1000,71.5,17.88,0,0.71,0.1",
                        header=HEADER + ",佣金,印花税,过户费,其他费用"))
    assert (record["fee"], record["tax"]) == (18.69, 0)


def test_a_net_amount_that_makes_no_sense_is_not_used_for_fees():
    header = HEADER + ",成交金额,发生金额,佣金"
    for net in ("71500", "71000", "90000", "0"):
        record = _only(_csv(f"20260803,000333,美的集团,买入,1000,71.5,71500,{net},17.88", header=header))
        assert record["fee"] == 17.88, net


def test_a_fee_of_zero_in_the_file_stays_zero():
    found = _found(_csv("20260803,000333,美的集团,卖出,1000,71.5,0.00,0.00", header=HEADER + ",佣金,印花税"))
    assert (found.fresh[0]["fee"], found.fresh[0]["tax"], found.estimated) == (0, 0, ())


def test_missing_fees_are_estimated_and_said_so():
    found = _found(_csv("20260803,000333,美的集团,卖出,1000,75"))
    assert (found.fresh[0]["fee"], found.fresh[0]["tax"]) == (18.75, 37.5)
    assert found.estimated == ("佣金", "印花税")
    assert _found(_csv("20260803,000333,美的集团,买入,1000,75")).estimated == ("佣金",), "买入没有印花税可估"


def test_the_minimum_commission_is_charged_once_per_order_not_per_fill():
    found = _found(_csv(*["20260803,000333,美的集团,买入,100,71.5"] * 3, "20260803,000333,美的集团,卖出,100,71.5",
                        "20260804,000333,美的集团,买入,100,71.5"))
    assert [record["fee"] for record in found.fresh] == [1.79, 1.79, 1.79, 5, 5]


def test_the_local_name_wins_over_the_brokers():
    content = _csv("20260803,000333,XD美的集,买入,1000,71.5", "20260803,600519,贵 州 茅 台,买入,100,1480")
    assert [record["name"] for record in _found(content, names={"000333": "美的集团"}).fresh] == \
        ["美的集团", "贵州茅台"]


def test_the_same_file_twice_brings_in_nothing_new():
    first = _found(broker_files.ths())
    booked = pd.DataFrame([{**record, "trade_id": f"T{i}"} for i, record in enumerate(first.fresh)])
    again = _found(broker_files.ths(), booked)
    assert again.fresh == [] and _status(again) == [importer.EXISTS] * len(first.lines)


def test_two_identical_fills_are_matched_by_count():
    twice = _csv(*["20260803,000333,美的集团,买入,1000,71.50"] * 2)
    assert _status(_found(twice)) == ["new", "new"]
    assert _status(_found(twice, _ledger(_buy()))) == ["new", "exists"]
    assert _status(_found(twice, _ledger(_buy(), _buy()))) == ["exists", "exists"]


@pytest.mark.parametrize("over", [dict(date=date(2026, 8, 4)), dict(symbol="600519"), dict(kind="sell"),
                                  dict(shares=900.0), dict(price=70.0)])
def test_a_trade_that_differs_in_any_way_is_a_new_one(over):
    assert _status(_found(_csv("20260803,000333,美的集团,买入,1000,71.5"), _ledger(_buy(**over)))) == ["new"]


def test_fills_already_booked_as_one_line_count_as_booked():
    fills = _csv("20260803,000333,美的集团,买入,300,71.4", "20260803,000333,美的集团,买入,700,71.55")
    assert _status(_found(fills, _ledger(_buy(price=71.5)))) == ["exists", "exists"]
    # 倒过来也一样：手记两笔，券商合成一笔
    whole = _csv("20260803,000333,美的集团,买入,1000,71.505")
    assert _status(_found(whole, _ledger(_buy(shares=300.0, price=71.4), _buy(shares=700.0, price=71.55)))) == \
        ["exists"]


def test_a_day_that_does_not_add_up_comes_in_with_a_warning():
    content = _csv("20260803,000333,美的集团,买入,200,71.5")
    line, = _found(content, _ledger(_buy())).lines
    assert (line.status, line.note) == ("new", "账本里这天另有一笔买入：1,000 股 × 71.5，别记重了")
    line, = _found(content, _ledger(_buy(), _buy(price=70.0))).lines
    assert (line.status, line.note) == ("new", "账本里这天另有 2 笔买入对不上，别记重了")
    assert _found(content, _ledger(_buy(kind="sell"))).lines[0].note == "", "方向不同，没有可记重的"


def test_dividends_are_matched_by_amount_and_adjustments_by_shares():
    header = HEADER + ",发生金额"
    dividend = _csv("20260803,000333,美的集团,股息入账,0,0,520", header=header)
    booked = dict(date=D3, symbol="000333", kind="dividend", shares=None, price=None)
    assert _status(_found(dividend, _ledger(_buy(**booked, amount=520.0)))) == ["exists"]
    line, = _found(dividend, _ledger(_buy(**booked, amount=468.0))).lines
    assert (line.status, line.note) == ("new", "账本里这天另有一笔现金分红：468 元，别记重了")
    bonus = _csv("20260803,000333,美的集团,红股入账,100,0,0", header=header)
    assert _status(_found(bonus, _ledger(_buy(kind="adjust", shares=100.0, price=None)))) == ["exists"]
    assert _status(_found(bonus, _ledger(_buy(kind="adjust", shares=200.0, price=None)))) == ["new"]


def test_what_will_be_imported_is_listed_first():
    found = _found(_csv("20260803,000333,美的集团,买入,1000,71.5", "20260804,000333,美的集团,卖出,1000,75"),
                   _ledger(_buy()))
    assert [(line.status, line.record["kind"]) for line in found.lines] == [("new", "sell"), ("exists", "buy")]


def test_only_what_will_be_imported_is_worth_a_second_look():
    content = _csv("20260803,000333,美的集团,买入,1000,71.5", "20260804,000333,美的集团,买入,1000,71.5")
    lines = _found(content, _ledger(_buy()), price_range=lambda symbol, day: (80.0, 81.0)).lines
    assert ["不在当日区间" in line.note for line in lines] == [True, False]


def test_trades_go_in_from_old_to_new():
    timed = "成交日期,成交时间,证券代码,操作,成交数量,成交均价"
    newest_first = _csv("20260804,10:00,000333,卖出,100,75", "20260803,14:00,000333,卖出,100,74",
                        "20260803,09:40,000333,买入,200,71", header=timed)
    assert [record["price"] for record in _found(newest_first).fresh] == [71, 74, 75]
    untimed = _csv("20260804,000333,美的集团,卖出,100,75", "20260803,000333,美的集团,卖出,100,74",
                   "20260803,000333,美的集团,买入,200,71")
    assert [record["price"] for record in _found(untimed).fresh] == [71, 74, 75]


def test_a_day_with_some_times_missing_keeps_the_order_of_the_file():
    content = _csv("20260803,14:00,000333,买入,200,71", "20260803,,000333,卖出,100,74",
                   "20260803,09:40,000333,买入,100,72", header="成交日期,成交时间,证券代码,操作,成交数量,成交均价")
    assert [record["price"] for record in _found(content).fresh] == [71, 74, 72]


def test_a_trade_dated_after_today_is_refused():
    assert "晚于今天" in _why(_csv("20261226,000333,美的集团,买入,1000,71.5"))


def test_row_numbers_are_the_ones_the_file_shows():
    content = "\n".join(["交割单", "", HEADER, "20260803,000333,美的集团,买入,1000,71.5", "",
                         "20260804,00700,某某,买入,100,300", "20260805,000333,美的集团,融券卖出,100,75"])
    assert [number for number, _ in _found(content.encode("gbk")).broken] == [6, 7]


def test_totals_notes_and_repeated_headers_are_not_records():
    found = _found(_csv("20260803,000333,美的集团,买入,1000,71.5", "合计,,,,1000,", HEADER, "以上数据仅供参考",
                        ",,小计,,1000,", ",合计,,,1000,", ",,,总计,1000,", "20260804,000333,美的集团,卖出,1000,75"))
    assert len(found.fresh) == 2 and not found.broken and not found.skipped


def test_an_amount_whose_commas_were_not_quoted_does_not_shift_the_row():
    why = _why(_csv("20260803,000333,美的集团,买入,1,000,71.5"))
    assert why == "这一行比表头多出几格，列对不上"


def test_a_stray_quote_in_a_tab_file_does_not_swallow_the_rest():
    rows = [HEADER, '20260803,000333,"美的集团,买入,1000,71.5', "20260804,000333,美的集团,卖出,1000,75"]
    assert len(_found("\n".join(rows).replace(",", "\t").encode("gbk")).fresh) == 2


def test_the_header_is_the_row_that_names_the_most_columns():
    content = "\n".join(["日期,数量", "20260803,2", HEADER, "20260803,000333,美的集团,买入,1000,71.5"])
    assert len(_found(content.encode()).fresh) == 1


@pytest.mark.parametrize("content, said", [
    (b"", importer.NO_HEADER),
    ("只是\n几行字".encode("gbk"), importer.NO_HEADER),
    ("日期\n20260803".encode(), importer.NO_HEADER),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64, importer.WRONG_FORMAT),
    ("<html><table><tr><td>成交日期</td></tr></table>".encode(), importer.WRONG_FORMAT),
    (b"\xef\xbb\xbf\r\n<?xml version='1.0'?>", importer.WRONG_FORMAT),
    (b"PK\x03\x04 not really a workbook", importer.BROKEN_WORKBOOK),
])
def test_a_file_that_cannot_be_read_says_what_to_do(content, said):
    with pytest.raises(importer.ImportFileError) as caught:
        importer.read_table(content)
    assert str(caught.value) == said


def test_without_the_excel_reader_the_file_is_refused_with_a_way_out(monkeypatch):
    content, real = broker_files.excel(), builtins.__import__

    def without(name, *args, **kwargs):
        if name == "openpyxl":
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without)
    with pytest.raises(importer.ImportFileError) as caught:
        importer.read_table(content)
    assert str(caught.value) == importer.NO_EXCEL_READER


def test_a_workbook_that_misstates_its_size_is_read_in_full():
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(broker_files.excel())) as source, zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            body = source.read(item)
            if item.filename.startswith("xl/worksheets/"):
                body, changed = re.subn(rb'<dimension ref="[^"]*"', b'<dimension ref="A1"', body)
                assert changed == 1
            target.writestr(item, body)
    assert len(_found(out.getvalue()).fresh) == 3


def _records(*rows: dict) -> list[dict]:
    return [schema.apply_defaults(row, costs=COSTS) for row in rows]


NOW = datetime(2026, 12, 25, 16, 0, 0)


def test_a_batch_is_written_once_and_undone_in_one_step(tmp_path, monkeypatch):
    path = tmp_path / "trades.csv"
    store.save_trades(_ledger(_buy()), path)
    before = path.read_bytes()
    saves, save = [], store.save_trades
    monkeypatch.setattr(store, "save_trades", lambda *a, **k: saves.append(1) or save(*a, **k))
    ids = importer.write(_records(_buy(price=70.0), _buy(price=71.0), _buy(price=72.0)), path, now=NOW)

    assert ids == ["20261225-160000-001", "20261225-160000-002", "20261225-160000-003"]
    booked = store.load_trades(path)
    assert list(booked["trade_id"]) == ["T1", *ids] and list(booked["price"]) == [71.5, 70, 71, 72]
    assert len(saves) == 1, "写了不止一次，「恢复上一版」就只撤得回最后那次"
    store.restore_backup(path)
    assert path.read_bytes() == before


def test_the_ledger_is_checked_again_at_the_moment_of_writing(tmp_path):
    path = tmp_path / "trades.csv"
    store.save_trades(_ledger(_buy()), path)
    records = _records(_buy(), _buy(price=70.0))
    assert len(importer.write(records, path, now=NOW)) == 1, "预览之后已经记进去的那笔，不能再记一遍"
    kept = path.read_bytes(), store.backup_path(path).read_bytes()
    assert importer.write(records, path, now=NOW) == []
    assert (path.read_bytes(), store.backup_path(path).read_bytes()) == kept, "没有要写的，就别顶掉那份上一版"


def test_ids_never_collide_with_the_ones_already_there(tmp_path):
    path = tmp_path / "trades.csv"
    taken = importer.write(_records(_buy(), _buy(price=70.0)), path, now=NOW)
    more = importer.write(_records(_buy(price=71.0)), path, now=NOW)
    assert more == ["20261225-160000-003"] and not set(taken) & set(more)


def test_the_very_first_import_can_be_undone_too(tmp_path):
    path = tmp_path / "journal" / "trades.csv"
    importer.write(_records(_buy()), path)
    store.restore_backup(path)
    assert store.load_trades(path).empty


def test_an_older_version_left_behind_survives_an_import(tmp_path):
    path = tmp_path / "trades.csv"
    store.save_trades(_ledger(_buy(), _buy(price=70.0)), path)
    path.rename(store.backup_path(path))
    left = store.backup_path(path).read_bytes()
    importer.write(_records(_buy(price=69.0)), path)
    assert store.backup_path(path).read_bytes() == left


def test_a_failed_write_leaves_the_ledger_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "trades.csv"
    store.save_trades(_ledger(_buy()), path)
    before = path.read_bytes()

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(store, "save_trades", full)
    with pytest.raises(OSError):
        importer.write(_records(_buy(price=70.0)), path)
    assert path.read_bytes() == before
    with store.locked(path):
        pass
