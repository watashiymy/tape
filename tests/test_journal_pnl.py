from datetime import date

import pandas as pd
import pytest

from quant.config import Costs, StampTaxRule
from quant.journal import pnl, schema, store
from quant.report.metrics import trade_stats

CFG = Costs(
    commission_rate=0.00025, commission_min=5.0, slippage=0.001,
    stamp_tax=(StampTaxRule(rate=0.001, until=date(2023, 8, 27)),
               StampTaxRule(rate=0.0005, frm=date(2023, 8, 28))),
)


def _rows(*rows) -> pd.DataFrame:
    records = []
    for i, row in enumerate(rows, 1):
        # apply_defaults 按 CFG 补费用：佣金 = max(名义 × 0.00025, 5)，印花税 = 名义 × 0.0005（仅卖出）。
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


def _adjust(d: date, shares: float, **over) -> dict:
    row = dict(date=d, symbol="000333", kind="adjust", shares=float(shares),
               source="discretionary")
    row.update(over)
    return row


def _dividend(d: date, amount: float, **over) -> dict:
    row = dict(date=d, symbol="000333", kind="dividend", amount=float(amount),
               source="discretionary")
    row.update(over)
    return row


def codes(issues) -> set[str]:
    return {i.code for i in issues}


def by_symbol(report) -> dict:
    return {p.symbol: p for p in report.positions}


def test_single_buy_single_sell_hand_computed():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _sell(date(2026, 2, 5), 1000, 12.00),
    ))

    assert len(report.closings) == 1
    closing = report.closings[0]
    # 净得 12,000 − 佣金 5 − 印花税 6；成本 10,000 + 佣金 5
    assert closing.net_proceeds == 11989.00
    assert closing.cost == 10005.00
    assert closing.pnl == 1984.00
    assert closing.unmatched_shares == 0.0

    assert len(report.matches) == 1
    match = report.matches[0]
    assert match.cost == 10005.00
    assert match.proceeds == 11989.00
    assert match.pnl == 1984.00
    assert match.holding_days == 31

    assert report.positions == ()
    assert report.summary["realized_pnl"] == 1984.00
    assert report.summary["n_trades"] == 1
    assert report.summary["win_rate"] == 1.0
    assert report.summary["avg_holding_days"] == pytest.approx(31.0)


def test_buy_fee_is_part_of_cost_basis_not_ignored():
    report = pnl.compute_pnl(_rows(_buy(date(2026, 1, 5), 1000, 10.00)))
    position = by_symbol(report)["000333"]
    assert position.cost == 10005.00
    assert position.shares == 1000.0
    assert position.unit_cost == pytest.approx(10.005)


def test_user_entered_fee_wins_over_model():
    report = pnl.compute_pnl(_rows(_buy(date(2026, 1, 5), 1000, 10.00, fee=12.34)))
    assert by_symbol(report)["000333"].cost == 10012.34


def test_sell_side_costs_reduce_proceeds():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _sell(date(2026, 2, 5), 1000, 12.00),
    ))
    closing = report.closings[0]
    assert closing.fee == 5.00
    assert closing.tax == 6.00
    assert closing.net_proceeds == 12000.00 - 5.00 - 6.00


def test_partial_sell_consumes_oldest_lots_first():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _buy(date(2026, 1, 20), 500, 12.00),
        _sell(date(2026, 2, 10), 1200, 11.00),
    ))

    m1, m2 = report.matches
    # 成本：批次 1 全部 10,005；批次 2 只取 200 股，6,005 × 200/500 = 2,402
    # 净得 13,200 − 5 − 6.60 = 13,188.40，按股数摊：1000/1200 是 10,990.33，末份取余额 2,198.07
    assert (m1.buy_trade_id, m1.shares, m1.cost) == ("T1", 1000.0, 10005.00)
    assert (m2.buy_trade_id, m2.shares, m2.cost) == ("T2", 200.0, 2402.00)
    assert m1.proceeds == 10990.33
    assert m2.proceeds == 2198.07
    assert m1.pnl == 985.33
    assert m2.pnl == -203.93
    assert m1.holding_days == 36
    assert m2.holding_days == 21
    assert m1.sell_trade_id == m2.sell_trade_id == "T3"

    closing = report.closings[0]
    assert closing.pnl == 781.40
    assert closing.cost == 12407.00

    position = by_symbol(report)["000333"]
    assert position.shares == 300.0
    assert position.cost == 3603.00
    assert position.unit_cost == pytest.approx(12.01)


def test_matched_costs_and_proceeds_tie_out_to_the_closing():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 300, 10.00),
        _buy(date(2026, 1, 6), 300, 10.00),
        _buy(date(2026, 1, 7), 300, 10.00),
        _sell(date(2026, 2, 10), 900, 11.00),
    ))
    closing = report.closings[0]
    assert closing.net_proceeds == 9890.05
    # 净得 9,900 − 5 − 4.95 = 9,890.05，三等分是 3,296.6833…；都舍成 3,296.68 会差 1 分，所以末份取余额
    assert [m.proceeds for m in closing.matches] == [3296.68, 3296.68, 3296.69]
    assert sum(m.proceeds for m in closing.matches) == pytest.approx(closing.net_proceeds)
    assert sum(m.cost for m in closing.matches) == pytest.approx(closing.cost)
    assert sum(m.pnl for m in closing.matches) == pytest.approx(closing.pnl)


def test_fifo_not_lifo():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _buy(date(2026, 1, 6), 1000, 11.00),
        _sell(date(2026, 2, 10), 1000, 11.00),
    ))
    assert report.matches[0].buy_trade_id == "T1"
    # 净得 11,000 − 5 − 5.50 = 10,989.50，减老批次的成本 10,005；错按后进先出会得到 −15.50
    assert report.summary["realized_pnl"] == 984.50
    assert by_symbol(report)["000333"].cost == 11005.00


def test_same_day_trades_follow_recorded_order():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _buy(date(2026, 1, 5), 1000, 11.00),
        _sell(date(2026, 2, 10), 1000, 11.00),
    ))
    assert report.matches[0].buy_trade_id == "T1"
    assert report.summary["realized_pnl"] == 984.50


def test_rows_are_sorted_by_date_regardless_of_file_order():
    report = pnl.compute_pnl(_rows(
        _sell(date(2026, 2, 5), 1000, 12.00),
        _buy(date(2026, 1, 5), 1000, 10.00),
    ))
    assert report.summary["realized_pnl"] == 1984.00
    assert report.inconsistencies == ()


def test_interleaved_buy_and_sell():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _sell(date(2026, 2, 10), 500, 11.00),
        _buy(date(2026, 3, 1), 200, 9.00),
        _sell(date(2026, 3, 12), 700, 12.00),
    ))
    # 卖 500：净得 5,500 − 5 − 2.75，减成本 5,002.50
    # 卖 700：净得 8,390.80 按 5/7 摊成 5,993.43 和余额 2,397.37，分别减成本 5,002.50 和 1,805
    assert [m.pnl for m in report.matches] == [489.75, 990.93, 592.37]
    assert [m.holding_days for m in report.matches] == [36, 66, 11]
    assert report.summary["realized_pnl"] == 2073.05
    assert report.positions == ()


def test_multiple_symbols_are_independent():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00, symbol="000333"),
        _buy(date(2026, 1, 6), 1000, 20.00, symbol="600519"),
        _sell(date(2026, 2, 5), 1000, 12.00, symbol="000333"),
    ))
    assert report.summary["realized_pnl"] == 1984.00
    positions = by_symbol(report)
    assert set(positions) == {"600519"}
    assert positions["600519"].shares == 1000.0


def test_adjust_dilutes_unit_cost_but_keeps_total_cost():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _adjust(date(2026, 6, 10), 300),
    ))
    position = by_symbol(report)["000333"]
    assert position.shares == 1300.0
    assert position.cost == 10005.00
    assert position.unit_cost == pytest.approx(7.6962)
    assert report.inconsistencies == ()


def test_sell_after_adjust_uses_diluted_cost():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _adjust(date(2026, 6, 10), 300),
        _sell(date(2026, 7, 1), 1300, 8.00),
    ))
    # 净得 10,400 − 5 − 5.20 = 10,389.80，减成本 10,005
    assert report.summary["realized_pnl"] == 384.80
    assert report.matches[0].holding_days == 177
    assert report.positions == ()


def test_partial_sell_after_adjust_prorates_cost_by_shares():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _adjust(date(2026, 6, 10), 300),
        _sell(date(2026, 7, 1), 650, 8.00),
    ))
    assert report.matches[0].cost == 5002.50
    position = by_symbol(report)["000333"]
    assert position.shares == 650.0
    assert position.cost == 5002.50


def test_adjust_scales_every_existing_lot_proportionally():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _buy(date(2026, 1, 20), 500, 12.00),
        # 共 1,500 股，送 300 股就是每批乘 1.2：1,000 → 1,200，500 → 600
        _adjust(date(2026, 6, 10), 300),
        _sell(date(2026, 7, 1), 1200, 20.00),
    ))
    assert report.matches[0].shares == 1200.0
    assert report.matches[0].cost == 10005.00
    assert len(report.matches) == 1
    position = by_symbol(report)["000333"]
    assert position.shares == 600.0
    assert position.cost == 6005.00


def test_negative_adjust_shrinks_shares_and_raises_unit_cost():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _adjust(date(2026, 6, 10), -300),
    ))
    position = by_symbol(report)["000333"]
    assert position.shares == 700.0
    assert position.cost == 10005.00
    assert position.unit_cost == pytest.approx(round(10005 / 700, 4))


def test_adjust_beyond_position_is_flagged_not_applied():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _adjust(date(2026, 6, 10), -1200),
    ))
    position = by_symbol(report)["000333"]
    assert position.shares == 1000.0
    assert pnl.NEGATIVE_SHARES in codes(position.issues)
    assert pnl.NEGATIVE_SHARES in codes(report.inconsistencies)


def test_adjust_without_position_is_flagged():
    report = pnl.compute_pnl(_rows(_adjust(date(2026, 6, 10), 300)))
    assert pnl.ADJUST_WITHOUT_POSITION in codes(report.inconsistencies)
    assert by_symbol(report)["000333"].shares == 0.0


def test_dividend_accumulates_and_leaves_lots_alone():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _dividend(date(2026, 6, 15), 500.00),
        _dividend(date(2026, 12, 15), 320.50),
    ))
    assert report.dividends == 820.50
    assert report.summary["dividends"] == 820.50
    position = by_symbol(report)["000333"]
    assert position.shares == 1000.0
    assert position.cost == 10005.00


def test_a_holding_dates_from_the_oldest_lot_that_is_not_sold_yet():
    def since(*rows):
        [position] = pnl.compute_pnl(_rows(*rows)).positions
        return position.since

    first, second = date(2026, 3, 2), date(2026, 4, 1)
    bought = [_buy(first, 100, 10.0), _buy(second, 200, 11.0)]
    assert since(*bought) == first
    assert since(*bought, _sell(date(2026, 5, 6), 40, 12.0)) == first, "第一批还剩一部分"
    assert since(*bought, _sell(date(2026, 5, 6), 100, 12.0)) == second, "第一批卖完了"
    assert since(_sell(first, 100, 10.0)) is None, "手上没有，就没有买入那天"


def test_dividends_enter_total_realized_but_not_trade_stats():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _dividend(date(2026, 1, 20), 500.00),
        _sell(date(2026, 2, 5), 1000, 12.00),
    ))
    assert report.summary["realized_pnl"] == 1984.00
    assert report.summary["dividends"] == 500.00
    assert report.summary["total_realized"] == 2484.00
    assert report.summary["n_trades"] == 1


def test_dividend_only_log_has_no_trades():
    report = pnl.compute_pnl(_rows(_dividend(date(2026, 6, 15), 500.00)))
    assert report.dividends == 500.00
    assert report.summary["total_realized"] == 500.00
    assert report.summary["n_trades"] == 0
    assert report.summary["win_rate"] is None
    assert report.summary["profit_factor"] is None
    assert report.summary["avg_holding_days"] is None
    assert report.closings == ()
    assert report.positions == ()


def test_dividend_net_of_user_entered_withholding():
    report = pnl.compute_pnl(_rows(_dividend(date(2026, 6, 15), 500.00, tax=100.00)))
    assert report.dividends == 400.00


def test_oversell_flags_and_never_goes_negative():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 100, 10.00),
        _sell(date(2026, 2, 5), 300, 12.00),
    ))
    closing = report.closings[0]
    assert closing.matched_shares == 100.0
    assert closing.unmatched_shares == 200.0
    # 净得 3,600 − 5 − 1.80 = 3,593.20，配得上的 100 股占 1/3，得 1,197.73，减成本 1,005
    assert closing.pnl == 192.73
    assert pnl.OVERSELL in codes(closing.issues)

    position = by_symbol(report)["000333"]
    assert position.shares == 0.0
    assert position.cost == 0.0
    assert pnl.OVERSELL in codes(position.issues)
    assert pnl.OVERSELL in codes(report.inconsistencies)
    assert report.summary["realized_pnl"] == 192.73


def test_sell_with_no_lots_yields_none_pnl_and_is_excluded_from_stats():
    report = pnl.compute_pnl(_rows(_sell(date(2026, 2, 5), 300, 12.00)))
    closing = report.closings[0]
    assert closing.pnl is None
    assert closing.matched_shares == 0.0
    assert closing.matches == ()
    assert pnl.OVERSELL in codes(closing.issues)
    assert report.summary["n_trades"] == 0
    assert report.summary["win_rate"] is None
    assert report.summary["realized_pnl"] == 0.0


def test_oversell_does_not_poison_later_trades():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 100, 10.00),
        _sell(date(2026, 2, 5), 300, 12.00),
        _buy(date(2026, 3, 5), 1000, 10.00),
    ))
    position = by_symbol(report)["000333"]
    assert position.shares == 1000.0
    assert position.cost == 10005.00


def test_row_missing_price_is_flagged_not_crashing():
    report = pnl.compute_pnl(_rows(
        dict(date=date(2026, 1, 5), symbol="000333", kind="buy", shares=1000.0),
        _buy(date(2026, 1, 6), 1000, 10.00),
    ))
    assert pnl.UNUSABLE_ROW in codes(report.inconsistencies)
    position = by_symbol(report)["000333"]
    assert position.shares == 1000.0
    assert position.cost == 10005.00
    assert pnl.UNUSABLE_ROW in codes(position.issues)


def test_dividend_without_amount_is_flagged():
    report = pnl.compute_pnl(_rows(
        dict(date=date(2026, 6, 15), symbol="000333", kind="dividend"),
    ))
    assert pnl.UNUSABLE_ROW in codes(report.inconsistencies)
    assert report.dividends == 0.0


def test_zero_price_trade_is_flagged_like_schema_blocks_it():
    report = pnl.compute_pnl(_rows(_buy(date(2026, 1, 5), 1000, 0.0)))
    assert pnl.UNUSABLE_ROW in codes(report.inconsistencies)
    assert report.positions[0].shares == 0.0


def test_unknown_kind_is_flagged_not_crashing():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00) | {"kind": "split"},
    ))
    assert pnl.UNUSABLE_ROW in codes(report.inconsistencies)
    assert report.positions[0].shares == 0.0


def _two_closings(pnl_a: float, pnl_b: float) -> pd.DataFrame:
    rows = []
    for i, target in enumerate((pnl_a, pnl_b)):
        symbol = f"00033{i}"
        # 净得 = 1000p − 佣金 5 − 印花税 0.5p，令它等于成本 10,005 + target，解出 p
        price = round((10010 + target) / 999.5, 6)
        rows.append(_buy(date(2026, 1, 5), 1000, 10.00, symbol=symbol))
        rows.append(_sell(date(2026, 2, 5), 1000, price, symbol=symbol))
    return _rows(*rows)


def test_summary_uses_the_same_trade_stats_as_backtest_report():
    report = pnl.compute_pnl(_two_closings(100.0, -50.0))
    expected = trade_stats([m.pnl for m in report.matches],
                           [m.holding_days for m in report.matches])
    for key in ("n_trades", "win_rate", "profit_factor", "avg_holding_days"):
        assert report.summary[key] == expected[key]
    assert report.summary["win_rate"] == pytest.approx(0.5)
    assert report.summary["profit_factor"] == pytest.approx(2.0)


def test_breakeven_counts_as_loss_like_metrics():
    report = pnl.compute_pnl(_two_closings(100.0, 0.0))
    assert report.summary["n_trades"] == 2
    assert report.summary["win_rate"] == pytest.approx(0.5)


def test_profit_factor_none_without_losses_and_zero_when_all_lose():
    all_win = pnl.compute_pnl(_two_closings(100.0, 50.0))
    assert all_win.summary["profit_factor"] is None
    all_lose = pnl.compute_pnl(_two_closings(-30.0, -70.0))
    assert all_lose.summary["profit_factor"] == 0.0
    assert all_lose.summary["win_rate"] == 0.0


def test_avg_holding_days_is_per_pairing():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _buy(date(2026, 1, 20), 500, 12.00),
        _sell(date(2026, 2, 10), 1200, 11.00),
    ))
    assert report.summary["n_trades"] == 2
    # 两笔配对分别持有 36 天和 21 天
    assert report.summary["avg_holding_days"] == pytest.approx(28.5)


def test_by_source_groups_by_entry_source():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00, symbol="000333", source="ma_cross"),
        _sell(date(2026, 2, 5), 1000, 12.00, symbol="000333", source="ma_cross"),
        _buy(date(2026, 1, 5), 1000, 10.00, symbol="600519", source="discretionary"),
        _sell(date(2026, 2, 5), 1000, 9.00, symbol="600519", source="discretionary"),
    ))
    assert set(report.by_source) == {"ma_cross", "discretionary"}
    assert report.by_source["ma_cross"]["realized_pnl"] == 1984.00
    assert report.by_source["ma_cross"]["win_rate"] == 1.0
    # 净得 9,000 − 5 − 4.50，减成本 10,005
    assert report.by_source["discretionary"]["realized_pnl"] == -1014.50
    assert report.by_source["discretionary"]["win_rate"] == 0.0
    assert report.by_source["discretionary"]["profit_factor"] == 0.0


def test_by_source_follows_the_buy_even_when_the_sell_says_otherwise():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00, source="donchian"),
        _sell(date(2026, 2, 5), 1000, 12.00, source="discretionary"),
    ))
    assert set(report.by_source) == {"donchian"}
    assert report.by_source["donchian"]["realized_pnl"] == 1984.00


def test_by_source_includes_dividends_of_that_source():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00, source="ma_cross"),
        _dividend(date(2026, 6, 15), 500.00, source="ma_cross"),
    ))
    group = report.by_source["ma_cross"]
    assert group["dividends"] == 500.00
    assert group["total_realized"] == 500.00
    assert group["n_trades"] == 0


def test_position_carries_name_and_symbols_are_sorted():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00, symbol="600519", name="贵州茅台"),
        _buy(date(2026, 1, 5), 1000, 10.00, symbol="000333", name="美的集团"),
    ))
    assert [p.symbol for p in report.positions] == ["000333", "600519"]
    assert [p.name for p in report.positions] == ["美的集团", "贵州茅台"]


def test_flat_position_without_issues_is_dropped():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _sell(date(2026, 2, 5), 1000, 12.00),
    ))
    assert report.positions == ()


def test_unit_cost_is_none_when_no_shares():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 100, 10.00),
        _sell(date(2026, 2, 5), 300, 12.00),
    ))
    assert by_symbol(report)["000333"].unit_cost is None


def test_empty_log():
    report = pnl.compute_pnl(store.empty_trades())
    assert report.positions == ()
    assert report.closings == ()
    assert report.matches == ()
    assert report.dividends == 0.0
    assert report.by_source == {}
    assert report.inconsistencies == ()
    assert report.summary["realized_pnl"] == 0.0
    assert report.summary["total_realized"] == 0.0
    assert report.summary["n_trades"] == 0
    assert report.summary["win_rate"] is None
    assert report.summary["profit_factor"] is None
    assert report.summary["avg_holding_days"] is None


def test_amounts_are_rounded_to_cents():
    report = pnl.compute_pnl(_rows(
        _buy(date(2026, 1, 5), 100, 10.00),
        _sell(date(2026, 2, 5), 300, 12.00),
    ))
    values = [report.summary["realized_pnl"], report.summary["total_realized"]]
    for closing in report.closings:
        values += [closing.net_proceeds, closing.cost, closing.pnl]
    for match in report.matches:
        values += [match.cost, match.proceeds, match.pnl]
    for position in report.positions:
        values += [position.shares, position.cost]
    assert all(v == round(v, 2) for v in values if v is not None)


def test_input_dataframe_is_not_mutated():
    df = _rows(
        _buy(date(2026, 1, 5), 1000, 10.00),
        _sell(date(2026, 2, 5), 1000, 12.00),
    )
    before = df.copy(deep=True)
    pnl.compute_pnl(df)
    pd.testing.assert_frame_equal(df, before)


def test_works_on_a_dataframe_round_tripped_through_the_store(tmp_path):
    path = tmp_path / "trades.csv"
    df = _rows(
        _buy(date(2026, 1, 5), 1000, 10.00, symbol="000333", name="美的集团"),
        _dividend(date(2026, 6, 15), 500.00, symbol="000333"),
        _sell(date(2026, 7, 1), 1000, 12.00, symbol="000333"),
    )
    store.save_trades(df, path)
    report = pnl.compute_pnl(store.load_trades(path))

    assert report.matches[0].symbol == "000333"
    assert report.matches[0].name == "美的集团"
    assert report.summary["realized_pnl"] == 1984.00
    assert report.summary["dividends"] == 500.00


def _messages(*rows) -> list[str]:
    return [i.message for i in pnl.compute_pnl(_rows(*rows)).inconsistencies]


JARGON = ("批次", "配对", "配得上", "成本基", "成本未知", "FIFO", "先进先出")

_NAMED = dict(symbol="600036", name="招商银行")
_ISSUE_CASES = {
    "卖出找不到买入": [_sell(date(2026, 9, 8), 1000, 40.5, **_NAMED)],
    "卖出比买入多": [_buy(date(2026, 8, 20), 100, 49.0, **_NAMED),
                 _sell(date(2026, 9, 8), 1000, 40.5, **_NAMED)],
    "买入缺价格": [dict(date=date(2026, 9, 8), kind="buy", shares=1000.0, **_NAMED)],
    "卖出缺股数": [_buy(date(2026, 8, 20), 100, 49.0, **_NAMED),
                dict(date=date(2026, 9, 8), kind="sell", price=50.0, **_NAMED)],
    "分红缺金额": [_buy(date(2026, 8, 20), 100, 49.0, **_NAMED),
                dict(date=date(2026, 9, 8), kind="dividend", **_NAMED)],
    "调整缺数量": [_buy(date(2026, 8, 20), 100, 49.0, **_NAMED),
                dict(date=date(2026, 9, 8), kind="adjust", **_NAMED)],
    "调整时没有持仓": [_adjust(date(2026, 9, 8), 300, **_NAMED)],
    "调整成负数": [_buy(date(2026, 8, 20), 100, 49.0, **_NAMED),
                _adjust(date(2026, 9, 8), -500, **_NAMED)],
}


@pytest.mark.parametrize("case", list(_ISSUE_CASES))
def test_every_flag_says_which_stock_and_which_day(case):
    messages = _messages(*_ISSUE_CASES[case])
    assert len(messages) == 1, messages
    assert messages[0].startswith("招商银行（600036）2026-09-08 "), messages[0]


@pytest.mark.parametrize("case", list(_ISSUE_CASES))
def test_no_flag_speaks_in_the_engines_own_words(case):
    for message in _messages(*_ISSUE_CASES[case]):
        for word in JARGON:
            assert word not in message, f"「{word}」是算盈亏那一层自己的词：{message}"
        assert "None" not in message and "nan" not in message.lower(), message


def test_a_sell_with_no_buy_on_the_books_says_so_and_how_to_fix_it():
    (message,) = _messages(*_ISSUE_CASES["卖出找不到买入"])
    assert "卖出 1,000 股" in message
    assert "在这之前没有它的买入记录" in message
    assert "没有计入" in message
    assert "补记" in message and "早于这笔卖出" in message


def test_a_sell_larger_than_what_was_left_counts_the_shares():
    (message,) = _messages(*_ISSUE_CASES["卖出比买入多"])
    assert "卖出 1,000 股" in message and "那时手里只有 100 股" in message
    assert "多出来的 900 股" in message and "没有计入" in message
    assert "早于这笔卖出" in message
    assert "没有它的买入记录" not in message, "记过一部分的，不能说成一笔都没记"


def test_a_stock_that_was_bought_and_sold_out_is_not_said_to_have_no_buy():
    (message,) = _messages(_buy(date(2026, 8, 3), 1000, 49.0, **_NAMED),
                           _sell(date(2026, 8, 20), 1000, 50.0, **_NAMED),
                           _sell(date(2026, 9, 8), 500, 40.5, **_NAMED))
    assert message.startswith("招商银行（600036）2026-09-08 卖出 500 股"), message
    assert "已经卖完了" in message, message
    assert "没有它的买入记录" not in message, message
    assert "没有计入" in message and "早于这笔卖出" in message


def test_the_shares_named_are_what_was_left_not_what_was_ever_bought():
    (message,) = _messages(_buy(date(2026, 8, 3), 1000, 49.0, **_NAMED),
                           _sell(date(2026, 8, 20), 600, 50.0, **_NAMED),
                           _sell(date(2026, 9, 8), 600, 40.5, **_NAMED))
    assert "那时手里只有 400 股" in message and "多出来的 200 股" in message, message
    assert "的买入" not in message.split("多出来的")[0], f"前半句不该说成买入记了多少：{message}"


@pytest.mark.parametrize("earlier_sell", [False, True])
def test_a_shortfall_names_unrecorded_bonus_shares_as_a_possible_cause(earlier_sell):
    rows = [_buy(date(2026, 8, 3), 1000, 49.0, **_NAMED)]
    if earlier_sell:
        rows.append(_sell(date(2026, 8, 20), 1000, 50.0, **_NAMED))
    rows.append(_sell(date(2026, 9, 8), 1300, 40.5, **_NAMED))
    (message,) = _messages(*rows)
    assert "送股" in message and "转增" in message, message
    assert "漏记了买入" in message, message


def test_bonus_shares_are_not_offered_as_a_cause_when_nothing_was_ever_bought():
    (message,) = _messages(*_ISSUE_CASES["卖出找不到买入"])
    assert "送股" not in message, message


def test_a_late_buy_does_not_cover_an_earlier_sell():
    late = pnl.compute_pnl(_rows(_sell(date(2026, 9, 8), 1000, 40.5, **_NAMED),
                                 _buy(date(2026, 11, 18), 1000, 49.0, **_NAMED)))
    assert pnl.OVERSELL in codes(late.inconsistencies)
    assert by_symbol(late)["600036"].shares == 1000.0
    early = pnl.compute_pnl(_rows(_sell(date(2026, 9, 8), 1000, 40.5, **_NAMED),
                                  _buy(date(2026, 8, 20), 1000, 49.0, **_NAMED)))
    assert early.inconsistencies == ()
    assert "600036" not in by_symbol(early)
    assert early.summary["n_trades"] == 1


def test_a_stock_with_no_name_on_the_books_is_called_by_its_code():
    (message,) = _messages(_sell(date(2026, 9, 8), 1000, 40.5, symbol="600036"))
    assert message.startswith("600036 2026-09-08 卖出 1,000 股"), message
    assert "（）" not in message and "None" not in message


def test_a_row_that_cannot_be_read_shows_what_it_says_without_code_quotes(tmp_path):
    frame = _rows(_buy(date(2026, 8, 20), 100, 49.0))
    frame.loc[0, "kind"] = "split"
    frame.loc[0, "symbol"] = ""
    path = tmp_path / "trades.csv"
    # 存盘再读回来，日期才是 Timestamp；用内存里的 date 对象，查不出 00:00 漏进文案。
    store.save_trades(frame, path)
    (message,) = [i.message for i in pnl.compute_pnl(store.load_trades(path)).inconsistencies]
    assert "读不出来" in message and "类型 split" in message and "代码 空" in message, message
    assert "日期 2026-08-20）" in message, message
    assert "'" not in message and "nan" not in message.lower() and "00:00" not in message, message
    assert "已跳过" in message and "没有计入" in message


def test_a_row_with_no_readable_date_says_the_date_is_blank():
    frame = _rows(_buy(date(2026, 8, 20), 100, 49.0, **_NAMED))
    frame["date"] = frame["date"].astype(object)
    frame.loc[0, "date"] = pd.NaT
    (message,) = [i.message for i in pnl.compute_pnl(frame).inconsistencies]
    assert "读不出来" in message and "日期 空" in message, message
    assert "NaT" not in message and "None" not in message, message


def test_share_counts_are_written_for_people():
    (big,) = _messages(_sell(date(2026, 9, 8), 1_000_000, 40.5, **_NAMED))
    assert "卖出 1,000,000 股" in big and "e+" not in big, big
    (odd,) = _messages(_buy(date(2026, 8, 3), 1000, 49.0, **_NAMED),
                       _adjust(date(2026, 8, 10), 300.5, **_NAMED),
                       _sell(date(2026, 9, 8), 2000, 40.5, **_NAMED))
    assert "那时手里只有 1,300.5 股" in odd and "多出来的 699.5 股" in odd, odd


@pytest.mark.parametrize("kind, shares, price", [("buy", -100.0, 49.0), ("buy", 100.0, 0.0),
                                                ("sell", 0.0, 50.0)])
def test_a_number_that_is_there_but_not_positive_is_not_called_missing(kind, shares, price):
    frame = _rows(_buy(date(2026, 8, 3), 1000, 49.0, **_NAMED),
                  _buy(date(2026, 9, 8), 100, 49.0, **_NAMED))
    frame.loc[1, ["kind", "shares", "price"]] = [kind, shares, price]
    (message,) = [i.message for i in pnl.compute_pnl(frame).inconsistencies]
    assert "不是正数" in message and "缺" not in message, message
    assert message.startswith(f"招商银行（600036）2026-09-08 的{schema.KIND_NAMES[kind]}"), message


def test_an_adjustment_of_zero_is_not_called_missing():
    frame = _rows(_buy(date(2026, 8, 3), 1000, 49.0, **_NAMED),
                  _adjust(date(2026, 9, 8), 300, **_NAMED))
    frame.loc[1, "shares"] = 0.0
    (message,) = [i.message for i in pnl.compute_pnl(frame).inconsistencies]
    assert "是 0" in message and "缺" not in message, message


def test_an_adjustment_down_to_exactly_zero_is_not_called_negative():
    (message,) = _messages(_buy(date(2026, 8, 3), 1000, 49.0, **_NAMED),
                           _adjust(date(2026, 9, 8), -1000, **_NAMED))
    assert "从 1,000 股变成 0 股" in message, message
    assert "零或负数" in message and "不可能是负的" not in message, message
    (negative,) = _messages(_buy(date(2026, 8, 3), 1000, 49.0, **_NAMED),
                            _adjust(date(2026, 9, 8), -1500, **_NAMED))
    assert "（-1,500 股）" in negative and "变成 -500 股" in negative, negative


def test_a_row_with_a_valid_kind_but_no_code_names_the_kind_in_chinese():
    frame = _rows(_buy(date(2026, 8, 20), 100, 49.0))
    frame.loc[0, "symbol"] = ""
    (message,) = [i.message for i in pnl.compute_pnl(frame).inconsistencies]
    assert "类型 买入" in message and "buy" not in message, message
