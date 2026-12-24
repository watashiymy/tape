from datetime import date

import pandas as pd
import pytest

from quant.config import Costs, StampTaxRule
from quant.journal import analytics, pnl, schema, store
from quant.journal.pnl import Position

CFG = Costs(
    commission_rate=0.00025, commission_min=5.0, slippage=0.001,
    stamp_tax=(StampTaxRule(rate=0.001, until=date(2023, 8, 27)),
               StampTaxRule(rate=0.0005, frm=date(2023, 8, 28))),
)


def _rows(*rows) -> pd.DataFrame:
    records = []
    for i, row in enumerate(rows, 1):
        record = schema.apply_defaults(row, costs=CFG)
        record["trade_id"] = record["trade_id"] or f"T{i}"
        records.append(record)
    return pd.DataFrame(records, columns=list(schema.COLUMNS))


def _buy(d: date, shares: float, price: float, **over) -> dict:
    row = dict(date=d, symbol="000333", kind="buy", shares=float(shares),
               price=float(price), source="discretionary")
    row.update(over)
    return row


def _sell(d: date, shares: float, price: float, **over) -> dict:
    return _buy(d, shares, price, **{"kind": "sell", **over})


def _dividend(d: date, amount, **over) -> dict:
    row = dict(date=d, symbol="000333", kind="dividend", amount=amount,
               source="discretionary")
    row.update(over)
    return row


def test_cumulative_realized_hand_computed_with_interleaved_dividends():
    trades = _rows(
        _buy(date(2026, 1, 5), 1000, 10.0),
        _buy(date(2026, 2, 10), 500, 12.0),
        _sell(date(2026, 3, 2), 600, 13.0),
        _dividend(date(2026, 3, 2), 200.0),
        _sell(date(2026, 4, 15), 900, 9.0),
        _dividend(date(2026, 5, 20), 80.0, fee=8.0),
    )
    points = analytics.cumulative_realized(trades)
    assert points == [
        # 卖 600：净得 7,800 − 5 − 3.90，减成本 10,005 × 0.6，得 1,788.10；加同日分红 200
        (date(2026, 3, 2), 1988.10),
        # 卖 900：净得 8,100 − 5 − 4.05，减成本 4,002 + 6,005，得 −1,916.05
        (date(2026, 4, 15), 72.05),
        # 分红 80 减红利税 8
        (date(2026, 5, 20), 144.05),
    ]


def test_cumulative_last_point_equals_the_summary_total():
    trades = _rows(
        _buy(date(2026, 1, 5), 1000, 10.0),
        _sell(date(2026, 3, 2), 600, 13.0),
        _dividend(date(2026, 5, 20), 80.0, fee=8.0),
    )
    points = analytics.cumulative_realized(trades)
    assert points[-1][1] == pytest.approx(
        pnl.compute_pnl(trades).summary["total_realized"])


def test_empty_journal_yields_no_points():
    assert analytics.cumulative_realized(store.empty_trades()) == []


def test_dividend_only_journal_still_builds_the_curve():
    trades = _rows(_dividend(date(2026, 1, 10), 100.0),
                   _dividend(date(2026, 2, 10), 50.0))
    assert analytics.cumulative_realized(trades) == [
        (date(2026, 1, 10), 100.0),
        (date(2026, 2, 10), 150.0),
    ]


def test_an_unmatchable_sell_puts_no_point_on_the_curve():
    trades = _rows(_sell(date(2026, 3, 2), 600, 13.0))
    assert analytics.cumulative_realized(trades) == []


def test_a_dividend_without_amount_is_skipped_like_pnl_does():
    trades = _rows(_dividend(date(2026, 1, 10), None),
                   _dividend(date(2026, 2, 10), 50.0))
    assert analytics.cumulative_realized(trades) == [(date(2026, 2, 10), 50.0)]


def test_partial_oversell_contributes_only_the_matched_part():
    trades = _rows(_buy(date(2026, 1, 5), 100, 10.0),
                   _sell(date(2026, 3, 2), 500, 12.0))
    # 净得 6,000 − 5 − 3 = 5,992，配得上的 100 股占 1/5，减成本 1,005
    assert analytics.cumulative_realized(trades) == [(date(2026, 3, 2), 193.40)]


def _pos(symbol: str, shares: float, cost: float, name: str = "") -> Position:
    return Position(symbol=symbol, name=name, shares=shares, cost=cost,
                    unit_cost=round(cost / shares, 4) if shares else None)


def test_position_weights_hand_computed_with_cost_fallback():
    rows = analytics.position_weights(
        [_pos("000333", 1000.0, 10005.0, "美的集团"),
         _pos("600519", 500.0, 6005.0, "贵州茅台")],
        {"000333": 12.0, "600519": float("nan")})
    assert [r["symbol"] for r in rows] == ["000333", "600519"]
    assert rows[0] == {"symbol": "000333", "name": "美的集团", "value": 12000.0,
                       "weight": pytest.approx(12000.0 / 18005.0), "by_cost": False}
    assert rows[1]["value"] == pytest.approx(6005.0)
    assert rows[1]["by_cost"] is True
    assert sum(r["weight"] for r in rows) == pytest.approx(1.0)


def test_weights_sum_to_one_even_when_no_symbol_has_a_price():
    rows = analytics.position_weights(
        [_pos("000333", 1000.0, 10005.0), _pos("600519", 500.0, 6005.0)], {})
    assert all(r["by_cost"] for r in rows)
    assert sum(r["weight"] for r in rows) == pytest.approx(1.0)
    assert [r["symbol"] for r in rows] == ["000333", "600519"]


def test_no_positions_no_rows():
    assert analytics.position_weights([], {"000333": 12.0}) == []


def test_a_zero_share_position_is_excluded():
    rows = analytics.position_weights(
        [_pos("000333", 1000.0, 10005.0),
         Position(symbol="600519", name="", shares=0.0, cost=0.0, unit_cost=None)],
        {"000333": 12.0})
    assert [r["symbol"] for r in rows] == ["000333"]
    assert rows[0]["weight"] == pytest.approx(1.0)


def test_a_nonpositive_price_counts_as_missing_not_as_zero_value():
    rows = analytics.position_weights([_pos("000333", 1000.0, 10005.0)],
                                      {"000333": 0.0})
    assert rows[0]["by_cost"] is True
    assert rows[0]["value"] == pytest.approx(10005.0)


def _weight_rows(*values: float, by_cost: tuple[int, ...] = ()) -> list[dict]:
    total = sum(values)
    return [{"symbol": f"{i:06d}", "name": f"票{i}", "value": float(v), "weight": v / total,
             "by_cost": i in by_cost} for i, v in enumerate(values)]


@pytest.mark.parametrize("n", [0, 1, 3, 5])
def test_fold_weights_leaves_a_short_list_alone(n):
    rows = _weight_rows(*range(10, 10 - n, -1))
    folded = analytics.fold_weights(rows, keep=5)
    assert [{k: v for k, v in r.items() if k != "others"} for r in folded] == rows
    assert all(r["others"] == 0 for r in folded)


def test_fold_weights_does_not_fold_a_single_leftover():
    rows = _weight_rows(30, 20, 15, 13, 12, 10)
    folded = analytics.fold_weights(rows, keep=5)
    assert len(folded) == 6 and all(r["others"] == 0 for r in folded)
    assert folded[-1]["symbol"] == "000005"


def test_fold_weights_merges_the_tail_and_counts_it():
    rows = _weight_rows(28, 19, 14, 11, 9, 8, 6, 5)
    folded = analytics.fold_weights(rows, keep=5)
    assert len(folded) == 6
    assert [r["symbol"] for r in folded[:5]] == ["000000", "000001", "000002", "000003", "000004"]
    rest = folded[-1]
    assert rest["others"] == 3 and rest["symbol"] == "" and rest["name"] == ""
    assert rest["value"] == 19.0 and rest["weight"] == pytest.approx(0.19)
    assert sum(r["weight"] for r in folded) == pytest.approx(1.0), "并完之后占比加起来还得是 1"


def test_a_folded_block_admits_it_contains_a_cost_estimate():
    rows = _weight_rows(28, 19, 14, 11, 9, 8, 6, 5, by_cost=(6,))
    assert analytics.fold_weights(rows, keep=5)[-1]["by_cost"] is True
    clean = _weight_rows(28, 19, 14, 11, 9, 8, 6, 5, by_cost=(0,))
    assert analytics.fold_weights(clean, keep=5)[-1]["by_cost"] is False, "标记不许从没并进去的那几只串过来"


def test_fold_weights_does_not_touch_its_input():
    rows = _weight_rows(28, 19, 14, 11, 9, 8, 6, 5)
    before = [dict(r) for r in rows]
    analytics.fold_weights(rows, keep=5)
    assert rows == before
