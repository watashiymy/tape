import io
import math

import pandas as pd
import pytest

from quant.backtest.portfolio import Trade
from quant.report.metrics import (ROUND_TRIP_COLUMNS, compute_metrics, period_metrics, round_trips, window,
                                  yearly_returns)

HEAD = "symbol,action,date,price,shares,commission,stamp,pnl,holding_days"


def _csv(*rows: str, head: str = HEAD + ",exit_reason") -> pd.DataFrame:
    return pd.read_csv(io.StringIO("\n".join((head, *rows)) + "\n"), dtype={"symbol": str})


def _open(*rows: str) -> pd.DataFrame:
    return _csv(*rows, head="symbol,date,shares,price,pnl")


def _curve(days_and_values: dict[str, float]) -> pd.Series:
    return pd.Series(list(days_and_values.values()), index=pd.to_datetime(list(days_and_values)), dtype=float)


def test_a_buy_and_its_sell_become_one_row():
    trips = round_trips(_csv(
        "000333,buy,2024-01-03,10.0,1000,5.0,0.0,,,",
        "600519,buy,2024-01-04,100.0,100,5.0,0.0,,,",
        "000333,sell,2024-01-23,11.0,1000,5.0,5.5,984.5,20,atr_stop"),
        _open("600519,2024-01-04,100,110.0,995.0"), "2024-01-31")
    assert tuple(trips.columns) == ROUND_TRIP_COLUMNS
    done, left = trips.to_dict("records")
    assert (done["symbol"], done["buy_date"], done["buy_price"], done["shares"]) == ("000333", "2024-01-03", 10.0, 1000)
    assert (done["sell_date"], done["sell_price"], done["pnl"], done["holding_days"], done["exit_reason"]) == (
        "2024-01-23", 11.0, 984.5, 20, "atr_stop")
    assert done["return"] == pytest.approx(984.5 / 10_005), "收益率除的是含佣金的买入成本"
    assert left["symbol"] == "600519" and not isinstance(left["sell_date"], str)
    assert (left["pnl"], left["holding_days"]) == (995.0, 27)
    assert left["return"] == pytest.approx(995 / 10_005)


def test_the_same_stock_bought_again_is_another_row():
    trips = round_trips(_csv(
        "000333,buy,2024-01-03,10.0,1000,5.0,0.0,,,",
        "000333,sell,2024-01-23,11.0,1000,5.0,5.5,984.5,20,signal",
        "000333,buy,2024-02-05,12.0,800,5.0,0.0,,,",
        "000333,sell,2024-02-20,11.0,800,5.0,4.4,-814.4,15,trend_filter",
        "000333,buy,2024-03-01,12.5,800,5.0,0.0,,,"))
    assert trips["buy_date"].tolist() == ["2024-01-03", "2024-02-05", "2024-03-01"]
    assert trips["exit_reason"].tolist()[:2] == ["signal", "trend_filter"]
    assert trips["pnl"].tolist()[:2] == [984.5, -814.4] and math.isnan(trips["pnl"].iloc[2])


def test_shares_changed_by_a_dividend_do_not_distort_the_return():
    # 持有期间 10 送 10：卖出行的股数是 2000，成本仍是买入时的 1000 股 × 10 元。
    trips = round_trips(_csv("000333,buy,2024-01-03,10.0,1000,5.0,0.0,,,",
                             "000333,sell,2024-01-23,5.5,2000,5.0,5.5,984.5,20,signal"))
    assert trips.loc[0, "shares"] == 1000
    assert trips.loc[0, "return"] == pytest.approx(984.5 / 10_005)


def test_an_older_run_leaves_the_missing_parts_blank():
    trips = round_trips(_csv("000333,buy,2024-01-03,10.0,1000,5.0,0.0,,",
                             "000333,sell,2024-01-23,11.0,1000,5.0,5.5,984.5,20",
                             "600519,buy,2024-01-24,100.0,100,5.0,0.0,,", head=HEAD))
    assert trips["exit_reason"].isna().all(), "没有记的不猜"
    assert trips["pnl"].tolist()[0] == 984.5
    left = trips.iloc[1]
    assert pd.isna(left["pnl"]) and pd.isna(left["return"]) and pd.isna(left["holding_days"])


def test_no_trades_is_an_empty_table_with_every_column():
    trips = round_trips(_csv(), _open(), "2024-01-31")
    assert trips.empty and tuple(trips.columns) == ROUND_TRIP_COLUMNS


YEARS = _curve({"2022-06-01": 100, "2022-08-01": 120, "2022-12-30": 110,
                "2023-03-01": 99, "2023-12-29": 121, "2024-02-01": 133.1})


def test_each_year_starts_from_the_last_close_of_the_year_before():
    table = yearly_returns(YEARS)
    assert table["year"].tolist() == [2022, 2023, 2024]
    assert table["strategy"].tolist() == pytest.approx([0.10, 0.10, 0.10])
    assert (table["strategy"] + 1).prod() == pytest.approx(133.1 / 100), "各年连乘就是总收益"
    # 2023 年从上一年末的 110 跌到 99；拿当年第一行当高点会算成没有回撤。
    assert table["max_drawdown"].tolist() == pytest.approx([110 / 120 - 1, 99 / 110 - 1, 0.0])
    assert table["benchmark"].isna().all()


def test_the_benchmark_is_measured_over_the_same_days():
    hold = _curve({"2022-06-01": 1.0, "2022-08-01": 1.1, "2022-12-30": 2.0,
                   "2023-03-01": 2.1, "2023-12-29": 3.0, "2024-02-01": 1.5})
    assert yearly_returns(YEARS, hold)["benchmark"].tolist() == pytest.approx([1.0, 0.5, -0.5])
    late = hold[hold.index >= "2023-12-29"]
    got = yearly_returns(YEARS, late)["benchmark"]
    assert got.isna().tolist() == [True, True, False], "那一年没有数据的不编"


def test_the_starting_point_alone_is_not_a_year():
    # 选了起始日的回测，净值第一行是前一个交易日的本金，落在上一年。
    table = yearly_returns(_curve({"2021-12-31": 100, "2022-01-04": 102, "2022-12-30": 105}))
    assert table["year"].tolist() == [2022] and table["strategy"].tolist() == pytest.approx([0.05])


@pytest.mark.parametrize("first, last, days", [
    ("2022-06-01", "2024-02-01", YEARS.index),
    ("2023-03-01", "2023-12-29", YEARS.index[2:5]),
    ("2023-01-15", "2023-06-30", YEARS.index[2:4]),
    ("2020-01-01", "2022-08-01", YEARS.index[:2]),
], ids=["整段", "从前一天收盘算起", "两头都不是交易日", "比净值还早"])
def test_a_window_starts_from_the_close_before_it(first, last, days):
    assert list(window(YEARS, first, last).index) == list(days)


TRADES = [Trade("A", "buy", pd.Timestamp("2022-07-01"), 10.0, 100, 5.0),
          Trade("A", "sell", pd.Timestamp("2022-08-01"), 12.0, 100, 5.0, 1.0, 189.0, 31, "signal"),
          Trade("A", "buy", pd.Timestamp("2022-12-30"), 11.0, 100, 5.0),
          Trade("A", "sell", pd.Timestamp("2023-03-01"), 10.0, 100, 5.0, 1.0, -111.0, 61, "atr_stop"),
          Trade("A", "buy", pd.Timestamp("2023-12-29"), 11.0, 100, 5.0)]


def _trips() -> pd.DataFrame:
    rows = pd.DataFrame([vars(t) | {"date": t.date.date().isoformat()} for t in TRADES])
    return round_trips(rows, _open("A,2023-12-29,100,12.0,95.0"), "2024-02-01")


def test_the_whole_period_gives_the_numbers_of_the_run_itself():
    assert period_metrics(YEARS, _trips()) == pytest.approx(compute_metrics(YEARS, TRADES))


def test_only_the_sales_inside_the_period_are_counted():
    got = period_metrics(window(YEARS, "2023-03-01", "2023-12-29"), _trips())
    assert (got["n_trades"], got["win_rate"], got["avg_holding_days"]) == (1, 0.0, 61.0)
    assert got["total_return"] == pytest.approx(121 / 110 - 1)
    both_ends = period_metrics(window(YEARS, "2022-08-01", "2023-03-01"), _trips())
    assert both_ends["n_trades"] == 2, "头一天和最后一天卖出的都算"
    none = period_metrics(window(YEARS, "2023-12-29", "2024-02-01"), _trips())
    assert (none["n_trades"], none["win_rate"]) == (0, None), "还没卖的不算一笔"
    never = period_metrics(YEARS, round_trips(_csv()))
    assert (never["n_trades"], never["win_rate"]) == (0, None), "一笔成交都没有也算得出来"
    assert never["total_return"] == pytest.approx(133.1 / 100 - 1)
    # 段头那天只是起点，那天卖出的盈亏已经在起点的净值里了。
    start = period_metrics(YEARS[YEARS.index >= "2023-03-01"], _trips())
    assert start["n_trades"] == 0
