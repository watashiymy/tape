import os
from datetime import date

import pandas as pd

from quant.data.symbols import SYMBOLS_PATH, save_symbols
from quant.journal import store
from quant.watch import watchlist
from tests.watch_kit import PREV, TODAY, bars, buy, make_root, save_bars


def test_holdings_carry_their_stop_and_the_last_local_close(tmp_path):
    root = make_root(tmp_path)
    save_bars(root, "000333", bars([76.0, 75.5, 76.2]))
    buy(root, "000333", 76.0, stop=72.5)
    buy(root, "600519", 1500.0)
    got = watchlist.load(root, TODAY)
    assert [h.symbol for h in got.holdings] == ["000333", "600519"]
    held = got.holdings[0]
    assert (held.name, held.stop, held.ref_close, held.ref_day) == ("美的集团", 72.5, 76.2, PREV)
    assert not held.bought_today and not held.all_today
    bare = got.holdings[1]
    assert (bare.stop, bare.ref_close, bare.ref_day) == (None, None, None)
    assert got.stops == (held,)
    assert not got.ledger_error and not got.pool_error


def test_the_stop_is_already_scaled_for_dividends_paid_since_the_purchase(tmp_path):
    root = make_root(tmp_path)
    save_bars(root, "000333", bars([80.0, 80.0, 72.0], factors=[1.0, 1.0, 80 / 72]))
    buy(root, "000333", 80.0, stop=76.0, day=date(2026, 12, 25))
    assert watchlist.load(root, TODAY).holdings[0].stop == 68.4


def test_todays_unfinished_bar_in_the_local_files_is_ignored(tmp_path):
    root = make_root(tmp_path)
    save_bars(root, "000333", bars([76.0, 75.5, 60.0], end=TODAY))
    buy(root, "000333", 76.0, stop=72.5)
    held = watchlist.load(root, TODAY).holdings[0]
    assert (held.ref_close, held.ref_day) == (75.5, PREV)


def test_shares_bought_today_are_marked(tmp_path):
    root = make_root(tmp_path)
    buy(root, "000333", 76.0, stop=72.5, day=TODAY)
    buy(root, "600519", 1500.0, stop=1400.0)
    buy(root, "600519", 1510.0, stop=1400.0, day=TODAY)
    new, mixed = watchlist.load(root, TODAY).holdings
    assert (new.bought_today, new.all_today) == (True, True)
    assert (mixed.bought_today, mixed.all_today) == (True, False)
    assert (new.stop, new.stop_today, new.ref_day) == (None, 72.5, None)
    assert (mixed.stop, mixed.stop_today) == (1400.0, 1400.0)
    assert watchlist.load(root, TODAY).stops == (new, mixed)


def test_a_stop_typed_in_today_is_kept_apart_from_the_ones_scaled_for_dividends(tmp_path):
    root = make_root(tmp_path)
    save_bars(root, "000333", bars([80.0, 80.0, 72.0], factors=[1.0, 1.0, 80 / 72]))
    buy(root, "000333", 80.0, stop=76.0, day=date(2026, 12, 25))
    buy(root, "000333", 72.0, stop=70.0, day=TODAY)
    buy(root, "000333", 72.0, stop=69.0, day=TODAY)
    held = watchlist.load(root, TODAY).holdings[0]
    assert (held.stop, held.stop_today) == (68.4, 70.0)


def test_with_several_purchases_the_highest_stop_is_the_one_watched(tmp_path):
    root = make_root(tmp_path)
    save_bars(root, "000333", bars([10.5, 10.2, 9.9], end=date(2026, 12, 24)))
    buy(root, "000333", 10.5, stop=10.0, day=date(2026, 12, 1))
    buy(root, "000333", 13.0, stop=12.0, day=date(2026, 12, 28))
    assert watchlist.load(root, TODAY).holdings[0].stop == 12.0


def test_a_position_sold_out_is_not_watched(tmp_path):
    root = make_root(tmp_path)
    buy(root, "000333", 76.0, stop=72.5)
    trades = store.load_trades(root / store.TRADES_PATH)
    sold = trades.iloc[0].to_dict() | {"trade_id": "T2", "kind": "sell", "date": pd.Timestamp("2026-12-10")}
    store.save_trades(pd.concat([trades, pd.DataFrame([sold])], ignore_index=True),
                      root / store.TRADES_PATH)
    assert watchlist.load(root, TODAY).holdings == ()
    # 卖得比账上的多：这只票还留在盈亏表里（带着一条对不上的提示），但手里已经没有了。
    store.save_trades(pd.concat([trades, pd.DataFrame([sold | {"shares": 300.0}])], ignore_index=True),
                      root / store.TRADES_PATH)
    assert watchlist.load(root, TODAY).holdings == ()


def test_the_pool_and_the_rules_come_from_the_same_settings_the_nightly_run_reads(tmp_path):
    root = make_root(tmp_path, pool=("000333", "600519"))
    got = watchlist.load(root, TODAY)
    assert got.pool == ("000333", "600519")
    assert got.rules.start == date(2026, 1, 1) and got.rules.strategies == {"ma_cross": {"fast": 2, "slow": 4}}
    assert not got.rules.overlays.trend_filter.enabled
    (root / "config" / "universe.local.yaml").write_text('universe: ["600036"]\n', encoding="utf-8")
    assert watchlist.load(root, TODAY).pool == ("600036",)


def test_symbols_are_holdings_first_then_the_pool_without_repeats(tmp_path):
    root = make_root(tmp_path, pool=("600519", "000333", "600036"))
    buy(root, "000333", 76.0)
    assert watchlist.load(root, TODAY).symbols == ("000333", "600519", "600036")


def test_names_come_from_the_ledger_first_then_the_public_list(tmp_path):
    root = make_root(tmp_path, pool=("600036",))
    (root / "data").mkdir()
    save_symbols(pd.DataFrame({"symbol": ["600036", "000333"], "name": ["招商银行", "旧名字"]}),
                 TODAY, root / SYMBOLS_PATH)
    buy(root, "000333", 76.0)
    assert watchlist.load(root, TODAY).names == {"600036": "招商银行", "000333": "美的集团"}


def test_an_unreadable_ledger_or_pool_is_reported_not_raised(tmp_path):
    root = make_root(tmp_path)
    (root / "journal").mkdir()
    (root / store.TRADES_PATH).write_text("不是一张表\n", encoding="utf-8")
    got = watchlist.load(root, TODAY)
    assert got.ledger_error and got.holdings == () and got.pool == ("000333",)
    (root / "config" / "universe.local.yaml").write_text("universe: 3\n", encoding="utf-8")
    got = watchlist.load(root, TODAY)
    assert got.pool_error and got.pool == () and got.rules is None


def test_loading_reads_only(tmp_path):
    root = make_root(tmp_path)
    save_bars(root, "000333", bars([76.0, 75.5, 76.2]))
    buy(root, "000333", 76.0, stop=72.5)
    files = sorted(p for p in root.rglob("*") if p.is_file())
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in files}
    watchlist.load(root, TODAY)
    assert sorted(p for p in root.rglob("*") if p.is_file()) == files
    assert {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in files} == before


def test_the_signature_moves_when_the_ledger_the_pool_or_the_bars_change(tmp_path):
    root = make_root(tmp_path)
    save_bars(root, "000333", bars([76.0, 75.5, 76.2]))
    seen = {watchlist.signature(root)}

    def changed() -> bool:
        now = watchlist.signature(root)
        fresh = now not in seen
        seen.add(now)
        return fresh

    assert not changed()
    buy(root, "000333", 76.0, stop=72.5)
    assert changed()
    pool = root / "config" / "universe.local.yaml"
    pool.write_text('universe: ["600036"]\n', encoding="utf-8")
    assert changed()
    save_bars(root, "600519", bars([1500.0, 1510.0]))
    os.utime(root / "data" / "cache", ns=(1, 1))
    assert changed()
