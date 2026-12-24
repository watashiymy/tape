import importlib.util
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from quant.data import symbols
from quant.signal import scan_meta
from quant.data.pipeline import prepare_bars
from quant.signal.market_scan import MIN_BARS
from tests.conftest import make_bars

ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG = ROOT / "config" / "settings.yaml"

_SPEC = importlib.util.spec_from_file_location(
    "run_market_scan", Path(__file__).resolve().parent.parent / "scripts" / "run_market_scan.py")
run_market_scan = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(run_market_scan)


def test_empty_strategy_config_aborts_before_network():
    with pytest.raises(SystemExit) as e:
        run_market_scan.require_strategies({})
    assert "strategies" in str(e.value)


def test_valid_strategy_config_builds_strategies():
    got = run_market_scan.require_strategies({"ma_cross": {"fast": 20, "slow": 60}})
    assert [s.name for s in got] == ["ma_cross"]


class FlakyService:
    def __init__(self, fail_times):
        self.fail_times, self.calls = fail_times, 0

    def get_bars(self, symbol, start, end=None):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectionError(f"boom #{self.calls}")
        return f"bars:{symbol}", []


def test_fetch_with_retry_recovers_from_single_failure():
    svc = FlakyService(fail_times=1)
    assert run_market_scan.fetch_with_retry(svc, "600000", None, None) == ("bars:600000", [])
    assert svc.calls == 2


def test_fetch_with_retry_gives_up_after_second_failure():
    svc = FlakyService(fail_times=2)
    with pytest.raises(ConnectionError):
        run_market_scan.fetch_with_retry(svc, "600000", None, None)
    assert svc.calls == 2


_REFERENCE = (Path(__file__).resolve().parent.parent
              / "docs" / "reference.md").read_text(encoding="utf-8")


_DOCS = [(run_market_scan.__doc__, "docstring"), (_REFERENCE, "reference")]


@pytest.mark.parametrize("doc,label", _DOCS, ids=[l for _, l in _DOCS])
def test_timing_estimate_not_amortized(doc, label):
    # 后两个不是重复：一个是连字符，一个是短破折号。
    for wrong in ("约 3 小时", "3.3-3.9", "3.3–3.9"):
        assert wrong not in doc, f"{label} 仍含错误耗时结论 {wrong!r}"


@pytest.mark.parametrize("doc,label", _DOCS, ids=[l for _, l in _DOCS])
def test_timing_estimate_separates_fixed_overhead(doc, label):
    assert "固定开销" in doc, f"{label} 未区分固定开销与每票速率"


def test_reference_cache_window_claim_matches_scan_config():
    assert "省的是不重拉 10 年历史" not in _REFERENCE


FAKE_ROWS = [("000333", "美的集团"), ("600036", "招商银行"),
             ("600519", "贵州茅台"), ("601318", "中国平安")]
BASE_DAY = date(2026, 8, 26)


class FakeProvider:
    calls = 0
    fail_with: Exception | None = None
    trade_days: tuple[date, ...] = (BASE_DAY,)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_trade_calendar(self, start, end):
        return [d for d in self.trade_days if start <= d <= end]

    def get_all_symbols(self, as_of):
        type(self).calls += 1
        if self.fail_with is not None:
            raise self.fail_with
        return pd.DataFrame(FAKE_ROWS, columns=["symbol", "name"])


# 要够 200 根（真配置的趋势过滤用 MA200，不够就一条 BUY 都没有），又不能超过 250 根（tsmom 也会报信号，每只票就不止一条）。
HEALTHY_BARS = 240


def fake_bars(end: date, n: int = 1) -> pd.DataFrame:
    dates = pd.bdate_range(end=pd.Timestamp(end), periods=n)
    # 末根 +5%：MA20 在最后一天上穿 MA60，正好产生一条新 BUY；又低于 prepare_bars 的 11% 跳变告警线。
    closes = [10.0] * (n - 1) + [10.5]
    rows = [dict(date=d.strftime("%Y-%m-%d"), open=c, high=c * 1.05, low=c * 0.95,
                 close=c, volume=1e6, amount=1e8) for d, c in zip(dates, closes)]
    df, _warns = prepare_bars(make_bars(rows))
    return df


class FakeService:
    calls = 0
    last_bar: date = BASE_DAY
    last_bars: dict[str, date] = {}
    bars_per_symbol = 1
    fail_symbols: tuple[str, ...] = ()

    def __init__(self, provider, cache):
        self.provider = provider

    def get_bars(self, symbol, start, end=None):
        type(self).calls += 1
        if symbol in self.fail_symbols:
            raise ConnectionError(f"取数失败: {symbol}")
        return fake_bars(self.last_bars.get(symbol, self.last_bar), self.bars_per_symbol), []


def _run_scan(tmp_path, monkeypatch, argv: list[str],
              date_arg: str | None = str(BASE_DAY)) -> Path:
    config = tmp_path / "settings.yaml"
    shutil.copyfile(REAL_CONFIG, config)
    symbols_path = tmp_path / "data" / "symbols.parquet"
    FakeProvider.calls = 0
    FakeProvider.fail_with = None
    FakeService.calls = 0
    monkeypatch.setattr(run_market_scan, "BaostockProvider", FakeProvider)
    monkeypatch.setattr(run_market_scan, "DataService", FakeService)
    monkeypatch.setattr(run_market_scan, "SYMBOLS_PATH", symbols_path)
    monkeypatch.setattr(run_market_scan, "SCAN_DIR", tmp_path / "output" / "scan")
    monkeypatch.setattr(run_market_scan, "CACHE_DIR", tmp_path / "data" / "cache")
    monkeypatch.setattr("sys.argv", ["run_market_scan.py", "--config", str(config),
                                     *(["--date", date_arg] if date_arg else []), *argv])
    run_market_scan.main()
    return symbols_path


def test_the_full_listing_is_saved_not_the_limited_slice(tmp_path, monkeypatch, capsys):
    path = _run_scan(tmp_path, monkeypatch, ["--limit", "1"])

    assert "扫描池 1 只" in capsys.readouterr().out, "--limit 没生效，这条测试就没在测它"
    loaded, as_of = symbols.load_symbols(path)
    assert list(loaded["symbol"]) == [s for s, _ in FAKE_ROWS], \
        "落盘的是被 --limit 截断的清单，缓存已被污染"
    assert list(loaded["name"]) == [n for _, n in FAKE_ROWS]
    assert as_of == BASE_DAY


def test_the_listing_is_saved_on_a_normal_full_run(tmp_path, monkeypatch):
    path = _run_scan(tmp_path, monkeypatch, [])
    loaded, as_of = symbols.load_symbols(path)
    assert len(loaded) == len(FAKE_ROWS)
    assert as_of == BASE_DAY


def test_a_fresh_local_listing_is_reused_without_going_online(tmp_path, monkeypatch,
                                                              capsys):
    saved = tmp_path / "data" / "symbols.parquet"
    symbols.save_symbols(pd.DataFrame([("600519", "贵州茅台")], columns=["symbol", "name"]),
                         date.today(), saved)

    _run_scan(tmp_path, monkeypatch, [])

    assert FakeProvider.calls == 0, "本地清单新鲜却仍然联网重拉了"
    out = capsys.readouterr().out
    assert "复用本地清单" in out, out
    assert str(BASE_DAY) in out, "没说清复用的是哪一天的清单"
    assert "扫描池 1 只" in out, "复用的清单没有真的拿去扫描"


def test_a_stale_local_listing_is_refetched_and_overwritten(tmp_path, monkeypatch):
    saved = tmp_path / "data" / "symbols.parquet"
    stale = date.fromordinal(date.today().toordinal() - 8)
    symbols.save_symbols(pd.DataFrame([("600519", "贵州茅台")], columns=["symbol", "name"]),
                         stale, saved)

    path = _run_scan(tmp_path, monkeypatch, [])

    assert FakeProvider.calls == 1
    loaded, as_of = symbols.load_symbols(path)
    assert len(loaded) == len(FAKE_ROWS)
    assert as_of == BASE_DAY


def test_refresh_symbols_forces_a_refetch_even_when_fresh(tmp_path, monkeypatch):
    saved = tmp_path / "data" / "symbols.parquet"
    symbols.save_symbols(pd.DataFrame([("600519", "贵州茅台")], columns=["symbol", "name"]),
                         date.today(), saved)

    path = _run_scan(tmp_path, monkeypatch, ["--refresh-symbols"])

    assert FakeProvider.calls == 1, "--refresh-symbols 没有强制重拉"
    loaded, _ = symbols.load_symbols(path)
    assert len(loaded) == len(FAKE_ROWS)


def test_refresh_symbols_is_not_the_same_switch_as_refresh(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        _run_scan(tmp_path, monkeypatch, ["--refresh"])


def test_a_corrupt_listing_fails_loudly_instead_of_silently_refetching(tmp_path,
                                                                      monkeypatch):
    saved = tmp_path / "data" / "symbols.parquet"
    symbols.save_symbols(pd.DataFrame([("600519", "贵州茅台")], columns=["symbol", "name"]),
                         date.today(), saved)
    saved.write_bytes(saved.read_bytes()[:20])

    with pytest.raises(RuntimeError, match="损坏"):
        _run_scan(tmp_path, monkeypatch, [])
    assert FakeProvider.calls == 0, "撞上坏文件却照样联网重拉了——问题被掩盖"


def test_the_scan_still_works_when_there_is_no_local_listing(tmp_path, monkeypatch):
    path = _run_scan(tmp_path, monkeypatch, [])
    assert FakeProvider.calls == 1
    assert path.exists(), "拉完必须落盘，否则下一轮又要重付 2-4 分钟"


SATURDAY = date(2026, 8, 29)
PREV_DAY = date(2026, 8, 25)
ALL_SOURCES = pytest.mark.parametrize("cached", [True, False],
                                      ids=["缓存命中", "联网拉取"])


def _seed_fresh_listing(tmp_path, rows=FAKE_ROWS) -> Path:
    path = tmp_path / "data" / "symbols.parquet"
    symbols.save_symbols(pd.DataFrame(list(rows), columns=["symbol", "name"]),
                         date.today(), path)
    return path


def _csvs(tmp_path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "output").rglob("*.csv"))


def _nonzero_exit(exc: SystemExit) -> bool:
    return exc.code not in (None, 0)


@ALL_SOURCES
def test_a_non_trading_day_is_rejected_before_the_long_scan(tmp_path, monkeypatch, cached):
    if cached:
        _seed_fresh_listing(tmp_path)

    with pytest.raises(SystemExit) as e:
        _run_scan(tmp_path, monkeypatch, [], date_arg=str(SATURDAY))

    assert _nonzero_exit(e.value), f"非交易日却是成功退出: {e.value.code!r}"
    assert str(SATURDAY) in str(e.value) and "不是交易日" in str(e.value), str(e.value)
    assert _csvs(tmp_path) == [], "周六竟然产出了扫描 CSV"
    assert FakeService.calls == 0, "闸门一没拦在长跑之前（已经开始逐票取数了）"
    assert FakeProvider.calls == 0, "非交易日还去拉了那 2-4 分钟的全市场清单"


@ALL_SOURCES
def test_all_stale_is_data_not_ready_not_a_quiet_day(tmp_path, monkeypatch, cached, capsys):
    if cached:
        _seed_fresh_listing(tmp_path)
    monkeypatch.setattr(FakeService, "last_bar", PREV_DAY)

    with pytest.raises(SystemExit) as e:
        _run_scan(tmp_path, monkeypatch, [])

    msg, out = str(e.value), capsys.readouterr().out
    assert _nonzero_exit(e.value), f"数据未就绪却是成功退出: {e.value.code!r}"
    assert str(BASE_DAY) in msg and "17:30" in msg, f"没说清是哪天的数据没到、几点再来: {msg}"
    assert _csvs(tmp_path) == [], "数据未就绪却留下了 CSV（面板「信号」页会当成正常无信号）"
    assert "今日无新信号" not in out, '把「数据没到位」说成了「今日无新信号」'


def test_the_plain_daily_command_is_gated_too(tmp_path, monkeypatch):
    today = date.today()
    monkeypatch.setattr(FakeProvider, "trade_days", (today,))
    monkeypatch.setattr(FakeService, "last_bar", today - timedelta(days=1))
    _seed_fresh_listing(tmp_path)

    with pytest.raises(SystemExit) as e:
        _run_scan(tmp_path, monkeypatch, [], date_arg=None)

    assert _nonzero_exit(e.value)
    assert _csvs(tmp_path) == []


def test_an_existing_csv_is_not_clobbered_when_data_is_not_ready(tmp_path, monkeypatch):
    scan_dir = tmp_path / "output" / "scan"
    scan_dir.mkdir(parents=True)
    csv = scan_dir / f"{BASE_DAY}.csv"
    good = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n" \
           "2026-08-26,600519,贵州茅台,ma_cross,1500.0,1.2,3.0e8,1.8\n"
    csv.write_text(good, encoding="utf-8")
    monkeypatch.setattr(FakeService, "last_bar", PREV_DAY)

    with pytest.raises(SystemExit):
        _run_scan(tmp_path, monkeypatch, [])

    assert csv.read_text(encoding="utf-8") == good, "把已有的真结果覆盖成空表了"


def test_data_not_ready_is_still_detected_when_some_symbols_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(FakeService, "fail_symbols", (FAKE_ROWS[0][0],))
    monkeypatch.setattr(FakeService, "last_bar", PREV_DAY)

    with pytest.raises(SystemExit) as e:
        _run_scan(tmp_path, monkeypatch, [])

    assert _nonzero_exit(e.value)
    assert _csvs(tmp_path) == []


def test_every_symbol_failing_is_not_a_quiet_day_either(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(FakeService, "fail_symbols", tuple(s for s, _ in FAKE_ROWS))

    with pytest.raises(SystemExit) as e:
        _run_scan(tmp_path, monkeypatch, [])

    assert _nonzero_exit(e.value)
    assert _csvs(tmp_path) == []
    assert "取数失败" in capsys.readouterr().out, "退出前没把失败清单打出来，没法排查"


def test_an_empty_universe_aborts_instead_of_writing_an_empty_csv(tmp_path, monkeypatch):
    _seed_fresh_listing(tmp_path, rows=[])

    with pytest.raises(SystemExit) as e:
        _run_scan(tmp_path, monkeypatch, [])

    assert _nonzero_exit(e.value)
    assert "扫描池为空" in str(e.value), str(e.value)
    assert _csvs(tmp_path) == []
    assert FakeService.calls == 0


@ALL_SOURCES
def test_a_healthy_run_still_produces_the_csv(tmp_path, monkeypatch, cached, capsys):
    if cached:
        _seed_fresh_listing(tmp_path)
    monkeypatch.setattr(FakeService, "bars_per_symbol", HEALTHY_BARS)

    _run_scan(tmp_path, monkeypatch, [])

    out = capsys.readouterr().out
    assert "全市场新增买入信号" in out and "已保存" in out
    assert _csvs(tmp_path) == [f"{BASE_DAY}.csv"]
    df = pd.read_csv(tmp_path / "output" / "scan" / f"{BASE_DAY}.csv", dtype={"symbol": str})
    assert list(df.columns) == run_market_scan.CSV_COLUMNS
    assert set(df["symbol"]) == {s for s, _ in FAKE_ROWS}, "有信号的票没有全部落进 CSV"
    assert "ma_cross" in set(df["strategy"])


def _scan_symbols(tmp_path) -> set[str]:
    df = pd.read_csv(tmp_path / "output" / "scan" / f"{BASE_DAY}.csv", dtype={"symbol": str})
    return set(df["symbol"])


def test_the_real_configs_trend_filter_reaches_this_entry_point(tmp_path, monkeypatch):
    monkeypatch.setattr(FakeService, "bars_per_symbol", MIN_BARS)
    _run_scan(tmp_path, monkeypatch, [])
    assert _scan_symbols(tmp_path) == set(), \
        "MA(200) 暖机期内不该有任何 BUY——趋势过滤没接上这个入口"

    monkeypatch.setattr(FakeService, "bars_per_symbol", HEALTHY_BARS)
    _run_scan(tmp_path, monkeypatch, [])
    assert _scan_symbols(tmp_path) == {s for s, _ in FAKE_ROWS}, \
        "历史够长时必须照常报 BUY，否则上面那条断言测的只是「这套行情从来没信号」"


def test_a_stale_symbol_among_healthy_ones_is_a_suspension_not_an_outage(tmp_path,
                                                                         monkeypatch,
                                                                         capsys):
    monkeypatch.setattr(FakeService, "bars_per_symbol", HEALTHY_BARS)
    monkeypatch.setattr(FakeService, "last_bars",
                        {FAKE_ROWS[0][0]: PREV_DAY, FAKE_ROWS[1][0]: PREV_DAY})

    _run_scan(tmp_path, monkeypatch, [])

    assert "stale=2" in capsys.readouterr().out
    assert _csvs(tmp_path) == [f"{BASE_DAY}.csv"]


def _scan_csv(tmp_path, name: str) -> Path:
    return tmp_path / "output" / "scan" / name


def _load_meta(tmp_path, name: str):
    from quant.signal import scan_meta
    return scan_meta.load_meta(_scan_csv(tmp_path, name))


def test_a_trial_run_never_clobbers_the_full_scan_of_the_same_day(tmp_path, monkeypatch):
    monkeypatch.setattr(FakeService, "bars_per_symbol", HEALTHY_BARS)
    _run_scan(tmp_path, monkeypatch, [])
    full = _scan_csv(tmp_path, f"{BASE_DAY}.csv")
    before = full.read_bytes()
    assert before.count(b"\n") == len(FAKE_ROWS) + 1, "全量那趟没扫出该有的信号，这条测试没在测它"

    _run_scan(tmp_path, monkeypatch, ["--limit", "1"])

    assert full.read_bytes() == before, "试跑把同一天的全量扫描结果覆盖了"
    assert _csvs(tmp_path) == [f"{BASE_DAY}.csv", f"{BASE_DAY}_limit1.csv"], \
        "试跑没有落在自己的 _limit 路径上"
    trial = _scan_csv(tmp_path, f"{BASE_DAY}_limit1.csv")
    assert trial.read_bytes().count(b"\n") == 2, "试跑产物应只有 1 只标的的信号"


def test_the_two_products_carry_their_own_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(FakeService, "bars_per_symbol", HEALTHY_BARS)
    _run_scan(tmp_path, monkeypatch, [])
    _run_scan(tmp_path, monkeypatch, ["--limit", "1"])

    full = _load_meta(tmp_path, f"{BASE_DAY}.csv")
    trial = _load_meta(tmp_path, f"{BASE_DAY}_limit1.csv")

    assert full.date == BASE_DAY and trial.date == BASE_DAY
    assert (full.scanned, full.pool_total, full.limit) == (len(FAKE_ROWS), len(FAKE_ROWS), None)
    assert full.is_full is True and full.signals == len(FAKE_ROWS)
    assert (trial.scanned, trial.pool_total, trial.limit) == (1, len(FAKE_ROWS), 1)
    assert trial.is_full is False and trial.signals == 1


def test_the_meta_records_the_skip_breakdown_and_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(FakeService, "bars_per_symbol", HEALTHY_BARS)
    monkeypatch.setattr(FakeService, "fail_symbols", (FAKE_ROWS[0][0],))
    monkeypatch.setattr(FakeService, "last_bars", {FAKE_ROWS[1][0]: PREV_DAY})

    _run_scan(tmp_path, monkeypatch, [])

    meta = _load_meta(tmp_path, f"{BASE_DAY}.csv")
    assert meta.failed == 1
    assert meta.skipped["stale"] == 1
    assert set(meta.skipped) == set(run_market_scan.SKIP_KEYS)
    assert meta.elapsed_s >= 0 and meta.started_at is not None


def test_no_meta_is_written_when_the_readiness_gates_reject_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(FakeService, "last_bar", PREV_DAY)

    with pytest.raises(SystemExit):
        _run_scan(tmp_path, monkeypatch, [])

    assert _csvs(tmp_path) == []
    assert list((tmp_path / "output").rglob("*.meta.json")) == []


def test_a_saturday_writes_neither_csv_nor_meta(tmp_path, monkeypatch):
    _seed_fresh_listing(tmp_path)

    with pytest.raises(SystemExit):
        _run_scan(tmp_path, monkeypatch, [], date_arg=str(SATURDAY))

    assert list((tmp_path / "output").rglob("*.meta.json")) == []


def test_the_saved_path_printed_for_the_panel_is_the_real_one(tmp_path, monkeypatch,
                                                              capsys):
    monkeypatch.setattr(FakeService, "bars_per_symbol", HEALTHY_BARS)
    _run_scan(tmp_path, monkeypatch, ["--limit", "2"])

    out = capsys.readouterr().out
    saved = [line for line in out.splitlines() if line.startswith("已保存: ")]
    assert len(saved) == 1, f"「已保存:」不止一行: {saved}"
    assert saved[0].endswith(f"{BASE_DAY}_limit2.csv"), saved[0]


def _write_prior(scan_dir: Path, *, judged: int, signals: int = 150) -> tuple[Path, str]:
    scan_dir.mkdir(parents=True, exist_ok=True)
    csv = scan_dir / f"{BASE_DAY}.csv"
    body = ("date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"
            f"{BASE_DAY},600519,贵州茅台,ma_cross,1500.0,1.2,3.0e8,1.8\n")
    csv.write_text(body, encoding="utf-8")
    scan_meta.save_meta(scan_meta.ScanMeta(
        date=BASE_DAY, scanned=len(FAKE_ROWS), pool_total=len(FAKE_ROWS), limit=None,
        signals=signals, skipped={}, failed=len(FAKE_ROWS) - judged,
        elapsed_s=900.0, started_at=datetime(2026, 8, 26, 18, 30)), csv)
    return csv, body


def test_a_less_complete_rerun_does_not_clobber_the_better_one(tmp_path, monkeypatch):
    scan_dir = tmp_path / "output" / "scan"
    csv, good = _write_prior(scan_dir, judged=len(FAKE_ROWS))
    monkeypatch.setattr(FakeService, "fail_symbols", tuple(s for s, _ in FAKE_ROWS[:3]))

    _run_scan(tmp_path, monkeypatch, [])

    assert csv.read_text(encoding="utf-8") == good, "更完整的那份被覆盖了"
    side = [p.name for p in scan_dir.glob(f"{BASE_DAY}_judged*.csv")]
    assert side, f"本趟的结果没有另存下来：{sorted(p.name for p in scan_dir.iterdir())}"


def test_a_more_complete_rerun_overwrites_normally(tmp_path, monkeypatch):
    scan_dir = tmp_path / "output" / "scan"
    csv, good = _write_prior(scan_dir, judged=1)

    _run_scan(tmp_path, monkeypatch, [])

    assert csv.read_text(encoding="utf-8") != good, "更完整的一趟没有覆盖更差的那份"
    assert list(scan_dir.glob(f"{BASE_DAY}_judged*.csv")) == [], "不该另存旁路文件"


def test_an_old_product_without_meta_is_not_mistaken_for_more_complete(tmp_path, monkeypatch):
    scan_dir = tmp_path / "output" / "scan"
    scan_dir.mkdir(parents=True)
    csv = scan_dir / f"{BASE_DAY}.csv"
    csv.write_text("date,symbol\n", encoding="utf-8")

    _run_scan(tmp_path, monkeypatch, [])

    assert list(scan_dir.glob(f"{BASE_DAY}_judged*.csv")) == [], "被老产物误拦了"
    assert csv.read_text(encoding="utf-8") != "date,symbol\n", "新结果没写进去"


def test_the_readiness_gate_also_runs_at_the_first_progress_checkpoint():
    # 在源码层断言：夹具只有 4 只票，跑不到第 PROGRESS_EVERY 只那个检查点。
    src = (Path(__file__).resolve().parent.parent / "scripts"
           / "run_market_scan.py").read_text(encoding="utf-8")
    early = src[src.index("if i == PROGRESS_EVERY"):]
    assert "data_not_ready_reason(" in early[:400], "提前判定没复用同一个判据函数"
    assert "scanned=i - len(failures)" in early[:400], \
        "分母没扣掉失败票——那会让 1 只失败就永远判不出未就绪"
    assert "sys.exit" in early[:600], "判出未就绪却没退出"
