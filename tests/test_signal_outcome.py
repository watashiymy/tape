import json
import os

import pandas as pd
import pytest

from quant.signal import outcome
from tests.conftest import make_bars

DAYS = pd.bdate_range("2026-03-02", periods=60)
SIGNAL = 25
BUY, SELL = SIGNAL + 1, SIGNAL + outcome.HOLD_DAYS
FLOOR = 5e7


def _write(cache, symbol, *, upto=len(DAYS), changes=None, **column):
    """平盘 10 元、每天成交 1 亿；changes 按第几个交易日改某几格。"""
    rows = [{"date": d, "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0,
             "volume": 1000, "amount": 1e8} | column for d in DAYS[:upto]]
    for i, cells in (changes or {}).items():
        rows[i] |= cells
        prices = [rows[i][c] for c in ("open", "close")]
        rows[i] |= {"high": max(prices), "low": min(prices)}
    cache.mkdir(parents=True, exist_ok=True)
    make_bars(rows).to_parquet(cache / f"{symbol}.parquet")


def _scan(scan_dir, *rows, day=DAYS[SIGNAL], name=None):
    scan_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=["symbol", "strategy"]).to_csv(
        scan_dir / f"{name or day.date()}.csv", index=False)


@pytest.fixture
def scan_dir(tmp_path):
    return tmp_path / "scan"


@pytest.fixture
def cache(tmp_path):
    return tmp_path / "cache"


def _scores(scan_dir, cache):
    return outcome.build(scan_dir, cache, FLOOR).scores


def test_buys_at_the_next_open_and_sells_at_the_twentieth_close(scan_dir, cache):
    _write(cache, "600519", changes={SIGNAL: {"close": 9.5}, BUY: {"open": 10.0, "close": 10.2},
                                     SELL - 1: {"close": 30.0}, SELL: {"close": 12.0},
                                     SELL + 1: {"close": 40.0}})
    _write(cache, "600036")
    _scan(scan_dir, ("600519", "donchian"))
    score = _scores(scan_dir, cache)[outcome.ALL]
    assert score.counted == 1
    assert score.mean_return == pytest.approx(0.20)
    assert score.mean_market == pytest.approx(0.10)
    assert score.beat_rate == 1.0


def test_an_ex_dividend_day_during_the_holding_period_is_not_a_loss(scan_dir, cache):
    ex = {i: {"open": 5.0, "close": 5.0, "adj_factor": 2.0} for i in range(BUY + 3, len(DAYS))}
    _write(cache, "600519", changes=ex)
    _scan(scan_dir, ("600519", "donchian"))
    assert _scores(scan_dir, cache)[outcome.ALL].mean_return == pytest.approx(0.0)


@pytest.mark.parametrize("halted", [BUY, SELL])
def test_a_halt_on_the_buying_or_selling_day_is_left_out(scan_dir, cache, halted):
    _write(cache, "600519", changes={halted: {"trade_status": 0, "volume": 0}})
    _write(cache, "600036")
    _scan(scan_dir, ("600519", "donchian"))
    score = _scores(scan_dir, cache)[outcome.ALL]
    assert (score.counted, score.suspended) == (0, 1)
    assert score.mean_return is None


def test_a_halt_in_between_still_counts_market_days(scan_dir, cache):
    _write(cache, "600519", changes={BUY + 5: {"trade_status": 0, "volume": 0},
                                     SELL: {"close": 11.0}})
    _write(cache, "600036")
    _scan(scan_dir, ("600519", "donchian"))
    assert _scores(scan_dir, cache)[outcome.ALL].mean_return == pytest.approx(0.10)


@pytest.mark.parametrize("bought_at, counted, limit_up", [(10.94, 1, 0), (10.96, 0, 1)])
def test_an_open_close_to_the_limit_cannot_be_bought(scan_dir, cache, bought_at, counted, limit_up):
    _write(cache, "600519", changes={BUY: {"open": bought_at}})
    _scan(scan_dir, ("600519", "donchian"))
    score = _scores(scan_dir, cache)[outcome.ALL]
    assert (score.counted, score.limit_up) == (counted, limit_up)


@pytest.mark.parametrize("bars, status", [
    (SIGNAL + 1, "pending"), (SELL, "pending"), (SELL + 1, "counted")])
def test_a_signal_waits_until_its_holding_period_is_over(scan_dir, cache, bars, status):
    _write(cache, "600519", upto=bars)
    _scan(scan_dir, ("600519", "donchian"))
    score = _scores(scan_dir, cache)[outcome.ALL]
    assert (getattr(score, status), score.total) == (1, 1)


def test_a_stock_whose_prices_stopped_updating_is_missing_not_halted(scan_dir, cache):
    _write(cache, "600519", upto=BUY + 3)
    _write(cache, "600036")
    _write(cache, "000333")
    _scan(scan_dir, ("600519", "donchian"), ("000858", "donchian"))
    score = _scores(scan_dir, cache)[outcome.ALL]
    assert (score.missing, score.suspended, score.pending) == (2, 0, 0)


def test_a_few_stocks_updated_further_do_not_turn_the_rest_into_halts(scan_dir, cache):
    _write(cache, "600519", changes={SELL: {"close": 15.0}})
    for symbol in ("600036", "000333", "000858"):
        _write(cache, symbol, upto=SELL)
    _scan(scan_dir, ("600519", "donchian"), ("600036", "donchian"))
    score = _scores(scan_dir, cache)[outcome.ALL]
    assert (score.pending, score.suspended, score.counted) == (2, 0, 0)


def test_the_market_side_only_averages_liquid_stocks_that_could_be_bought(scan_dir, cache):
    _write(cache, "600519", changes={SELL: {"close": 11.0}})
    _write(cache, "600036", changes={SELL: {"close": 13.0}})
    _write(cache, "000333", amount=1e6, changes={SELL: {"close": 90.0}})
    _write(cache, "000858", changes={BUY: {"open": 11.0}, SELL: {"close": 90.0}})
    _scan(scan_dir, ("600519", "donchian"))
    score = _scores(scan_dir, cache)[outcome.ALL]
    assert score.mean_market == pytest.approx(0.20)
    assert score.beat_rate == 0.0


def test_a_stock_reported_by_two_strategies_counts_once_overall(scan_dir, cache):
    _write(cache, "600519", changes={SELL: {"close": 12.0}})
    _write(cache, "600036", changes={SELL: {"close": 9.0}})
    _scan(scan_dir, ("600519", "donchian"), ("600519", "ma_cross"), ("600036", "ma_cross"))
    scores = _scores(scan_dir, cache)
    assert scores[outcome.ALL].counted == 2
    assert scores[outcome.ALL].mean_return == pytest.approx(0.05)
    assert scores["donchian"].counted == 1
    assert scores["donchian"].mean_return == pytest.approx(0.20)
    assert scores["ma_cross"].counted == 2


def test_only_full_scans_are_read_and_a_broken_one_is_named(scan_dir, cache):
    _write(cache, "600519")
    _scan(scan_dir, ("600519", "donchian"))
    _scan(scan_dir, ("600519", "donchian"), name=f"{DAYS[SIGNAL + 1].date()}_limit3")
    _scan(scan_dir, name=str(DAYS[SIGNAL + 2].date()))
    broken = scan_dir / f"{DAYS[SIGNAL + 3].date()}.csv"
    broken.write_text("", encoding="utf-8")
    report = outcome.build(scan_dir, cache, FLOOR)
    assert report.scores[outcome.ALL].total == 1
    assert report.unreadable == (broken.name,)


def test_no_scans_and_no_prices_are_not_errors(scan_dir, cache):
    assert _scores(scan_dir, cache)[outcome.ALL].total == 0
    _scan(scan_dir, ("600519", "donchian"))
    report = outcome.build(scan_dir, cache, FLOOR)
    assert report.scores[outcome.ALL].missing == 1
    assert report.priced_to is None


def test_a_broken_price_file_only_loses_that_stock(scan_dir, cache):
    _write(cache, "600519")
    (cache / "600036.parquet").write_bytes(b"not parquet")
    _scan(scan_dir, ("600519", "donchian"), ("600036", "donchian"))
    score = _scores(scan_dir, cache)[outcome.ALL]
    assert (score.counted, score.missing) == (1, 1)


def test_the_inputs_key_changes_with_scans_prices_and_the_liquidity_floor(scan_dir, cache):
    _write(cache, "600519")
    _scan(scan_dir, ("600519", "donchian"))
    first = outcome.inputs(scan_dir, cache, FLOOR)
    assert outcome.inputs(scan_dir, cache, FLOOR) == first
    assert outcome.inputs(scan_dir, cache, FLOOR * 2).key != first.key

    os.utime(cache / "600519.parquet", (first.changed_at + 5, first.changed_at + 5))
    after_prices = outcome.inputs(scan_dir, cache, FLOOR)
    assert after_prices.key != first.key
    assert after_prices.changed_at == pytest.approx(first.changed_at + 5)

    _scan(scan_dir, ("600519", "donchian"), day=DAYS[SIGNAL + 1])
    after_scan = outcome.inputs(scan_dir, cache, FLOOR)
    assert after_scan.key != after_prices.key
    _scan(scan_dir, ("600519", "donchian"), name=f"{DAYS[SIGNAL + 1].date()}_limit3")
    assert outcome.inputs(scan_dir, cache, FLOOR).key == after_scan.key


def test_a_saved_report_reads_back_the_same(scan_dir, cache, tmp_path):
    _write(cache, "600519", changes={SELL: {"close": 12.0}})
    _scan(scan_dir, ("600519", "donchian"), ("000858", "ma_cross"))
    report = outcome.build(scan_dir, cache, FLOOR)
    path = tmp_path / "new" / "scorecard.json"
    outcome.save(report, "k", path)
    assert outcome.load(path) == ("k", report)


def test_an_interrupted_save_leaves_the_previous_result(tmp_path, monkeypatch):
    path = tmp_path / "scorecard.json"
    report = outcome.Report({}, None)
    outcome.save(report, "old", path)

    def interrupted(data, f, **_):
        f.write('{"key": "new", "sco')
        raise OSError("disk full")

    monkeypatch.setattr(outcome.json, "dump", interrupted)
    with pytest.raises(OSError):
        outcome.save(report, "new", path)
    assert outcome.load(path) == ("old", report)
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"key": "k", "sco',
                                  json.dumps({"key": "k", "scores": {"all": {"counted": 1}},
                                              "priced_to": None, "unreadable": []})])
def test_an_unreadable_result_file_counts_as_none(tmp_path, text):
    path = tmp_path / "scorecard.json"
    path.write_text(text, encoding="utf-8")
    assert outcome.load(path) is None
    assert outcome.load(tmp_path / "missing.json") is None
