from pathlib import Path

import pytest

from quant.runner import progress as progress_module
from quant.runner.progress import (
    Progress,
    parse_backtest,
    parse_daily_signal,
    parse_market_scan,
    tail,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCAN_LOG = (FIXTURES / "market_scan_sample.log").read_text(encoding="utf-8")
BACKTEST_LOG = (FIXTURES / "backtest_sample.log").read_text(encoding="utf-8")
DAILY_STALE_LOG = (FIXTURES / "daily_signal_stale_sample.log").read_text(encoding="utf-8")

SCAN_HEADER_ONLY = "\n".join(SCAN_LOG.splitlines()[:2]) + "\n"
SCAN_MID = "\n".join(SCAN_LOG.splitlines()[:20]) + "\n"
# 只跑完第一个策略的日志：最后一行就是「报告目录:」，不能拿它当整轮完成的标记。
BACKTEST_HALF = BACKTEST_LOG.split("\n\n===== donchian")[0] + "\n"

TRACEBACK_LOG = """login success!
基准日 2026-08-24，扫描池 3010 只，策略: ['ma_cross', 'donchian']，流动性门槛 20日均额 ≥ 50,000,000 元
[100/3010] 信号 1 条，失败 0 只，耗时 38s
Traceback (most recent call last):
  File "scripts/run_market_scan.py", line 120, in <module>
    main()
  File "scripts/run_market_scan.py", line 95, in main
    universe = provider.get_all_symbols(expected)
ValueError: 2026-08-24 的证券清单为空
"""


def test_empty_log_is_indeterminate():
    p = parse_market_scan("")
    assert (p.current, p.total, p.elapsed_s, p.eta_s) == (None, None, None, None)
    assert p.phase == "启动中"
    assert p.extras == {} and p.outputs == ()


def test_market_scan_header_gives_total_but_no_eta():
    p = parse_market_scan(SCAN_HEADER_ONLY)
    assert p.total == 3010
    assert p.current is None
    assert p.eta_s is None
    assert p.elapsed_s is None


def test_market_scan_progress_line_fields():
    p = parse_market_scan(SCAN_MID)
    assert (p.current, p.total) == (1800, 3010)
    assert p.elapsed_s == 673.0
    assert p.extras["信号"] == "58 条"
    assert p.extras["失败"] == "0 只"


def test_market_scan_counts_past_a_thousand_get_separators():
    p = parse_market_scan(SCAN_MID + "[2900/3010] 信号 1204 条，失败 1017 只，耗时 990s\n")
    assert (p.extras["信号"], p.extras["失败"]) == ("1,204 条", "1,017 只")
    assert (p.current, p.total) == (2900, 3010)


def test_market_scan_eta_hand_computed():
    p = parse_market_scan(SCAN_MID)
    assert p.eta_s == pytest.approx(673 / 1800 * (3010 - 1800))
    assert p.eta_s == pytest.approx(452.4055555, abs=1e-4)


def test_market_scan_takes_last_progress_line_not_first():
    p = parse_market_scan(SCAN_MID)
    assert p.current == 1800 and p.elapsed_s == 673.0


def test_market_scan_truncated_half_line_ignored():
    p = parse_market_scan(SCAN_MID + "[1900/3010] 信号 6")
    assert p.current == 1800
    assert p.elapsed_s == 673.0


def test_market_scan_truncated_header_gives_no_total():
    p = parse_market_scan("login success!\n基准日 2026-08-24，扫描池 30")
    assert p.total is None and p.current is None


def test_market_scan_done_phase_and_output_path():
    p = parse_market_scan(SCAN_LOG)
    assert p.phase == "完成"
    assert "输出" not in p.extras
    assert p.outputs == ("output/scan/2026-08-24.csv",)


def test_market_scan_done_keeps_progress_extras():
    p = parse_market_scan(SCAN_LOG)
    assert p.extras["信号"] == "58 条" and p.extras["失败"] == "0 只"
    assert p.outputs and p.outputs[0].endswith(".csv")


def test_market_scan_running_phase_is_not_done():
    assert parse_market_scan(SCAN_MID).phase != "完成"


def test_traceback_beats_saved_marker():
    p = parse_market_scan(SCAN_LOG + TRACEBACK_LOG)
    assert "异常" in p.phase
    # stdout 是块缓冲、stderr 不是，崩溃前打的「已保存」可能落在 traceback 之后。
    p2 = parse_market_scan(TRACEBACK_LOG + "已保存: output/scan/2026-08-24.csv\n")
    assert "异常" in p2.phase


def test_eta_policy_needs_current_and_total():
    assert progress_module._eta(None, 3010, 673.0) is None
    assert progress_module._eta(1800, None, 673.0) is None
    assert progress_module._eta(1800, 3010, None) is None
    assert progress_module._eta(0, 3010, 673.0) is None
    assert progress_module._eta(3010, 1800, 673.0) is None
    assert progress_module._eta(1800, 3010, 673.0) == pytest.approx(452.4055555, abs=1e-4)


def test_market_scan_traceback_is_reported():
    p = parse_market_scan(TRACEBACK_LOG)
    assert "异常" in p.phase
    assert "2026-08-24 的证券清单为空" in p.extras["错误"]
    assert p.current == 100


def test_daily_signal_stale_real_log():
    p = parse_daily_signal(DAILY_STALE_LOG)
    assert "还没有数据" in p.phase and "留空" in p.phase, p.phase
    assert p.current is None and p.total is None and p.eta_s is None


def test_daily_signal_empty_and_startup():
    p = parse_daily_signal("login success!\n")
    assert p.current is None and p.total is None
    assert p.phase


# 照 scripts/run_daily_signal.py 的输出格式手写的，那边改了格式这里要跟着改。
DAILY_TAIL = """login success!
[warn] 600519: 停牌 2 日
logout success!

===== 2026-08-25 信号 =====（扫描 10 只 × 2 个策略）
今日无新信号
已保存: output/signals/2026-08-25.csv
"""


def test_daily_signal_done_phase_and_output_path():
    p = parse_daily_signal(DAILY_TAIL)
    assert p.phase == "完成"
    assert "输出" not in p.extras
    assert p.outputs == ("output/signals/2026-08-25.csv",)


def test_daily_signal_scan_header_phase():
    without_saved = DAILY_TAIL.rsplit("已保存", 1)[0]
    p = parse_daily_signal(without_saved)
    assert p.phase != "完成" and p.phase


def test_daily_signal_warn_lines_do_not_break_parsing():
    p = parse_daily_signal("login success!\n[warn] 600519: 停牌 2 日\n")
    assert p.current is None and p.phase


def test_backtest_counts_data_lines_as_current():
    p = parse_backtest(BACKTEST_LOG)
    assert p.current == 10


def test_backtest_total_comes_from_caller():
    assert parse_backtest(BACKTEST_LOG).total is None
    assert parse_backtest(BACKTEST_LOG, total=10).total == 10


def test_backtest_has_no_eta():
    p = parse_backtest(BACKTEST_LOG, total=10)
    assert p.eta_s is None and p.elapsed_s is None


def test_backtest_done_phase_and_report_dir():
    p = parse_backtest(BACKTEST_LOG)
    assert p.phase == "完成"
    assert p.outputs == ("output/ma_cross_20260826_112606",
                         "output/donchian_20260826_112606")
    assert "报告目录" not in p.extras
    assert not any("output/" in v for v in p.extras.values())


def test_backtest_keeps_every_strategy_report_dir():
    assert len(parse_backtest(BACKTEST_LOG).outputs) == 2


def test_backtest_first_report_dir_is_not_completion():
    p = parse_backtest(BACKTEST_HALF)
    assert p.phase != "完成"
    assert "回测中" in p.phase
    assert p.outputs == ("output/ma_cross_20260826_112606",)


def test_backtest_phase_names_the_strategy_by_display_name():
    from quant.strategy import REGISTRY, strategy_label

    p = parse_backtest(BACKTEST_HALF)
    assert any(strategy_label(k) in p.phase for k in REGISTRY), p.phase
    assert not any(k in p.phase for k in REGISTRY), p.phase


def test_backtest_done_needs_the_all_finished_marker():
    assert parse_backtest(BACKTEST_LOG.split("全部完成")[0]).phase != "完成"


def test_backtest_fetching_phase_midway():
    mid = "\n".join(BACKTEST_LOG.splitlines()[:5]) + "\n"
    p = parse_backtest(mid, total=10)
    assert p.current == 4 and p.phase != "完成"


def test_backtest_running_phase_after_strategy_header():
    upto = BACKTEST_LOG.split("        total_return")[0]
    p = parse_backtest(upto)
    assert p.phase == "回测中: 双均线交叉", p.phase


def test_backtest_truncated_data_line_not_counted():
    p = parse_backtest("\n".join(BACKTEST_LOG.splitlines()[:5]) + "\n[data] 0003")
    assert p.current == 4


def test_backtest_empty_log():
    p = parse_backtest("")
    assert p.current is None and p.phase == "启动中" and p.outputs == ()


def test_backtest_traceback_beats_report_dirs():
    crashed = BACKTEST_HALF + (
        "Traceback (most recent call last):\n"
        '  File "scripts/run_backtest.py", line 115, in main\n'
        "    result = Backtester(bars, positions, settings).run()\n"
        "ValueError: 仓位序列与行情索引不对齐\n")
    p = parse_backtest(crashed)
    assert "异常" in p.phase
    assert "仓位序列与行情索引不对齐" in p.extras["错误"]
    assert p.outputs == ("output/ma_cross_20260826_112606",)


def test_tail_empty():
    assert tail("") == ""


def test_tail_returns_last_n_lines_in_order():
    got = tail(SCAN_LOG, 3).splitlines()
    assert got == SCAN_LOG.splitlines()[-3:]
    assert got[-1].startswith("已保存: ")


def test_tail_shorter_than_n_returns_all():
    assert tail("a\nb\n", 30).splitlines() == ["a", "b"]


def test_tail_zero_lines_returns_nothing():
    assert tail("a\nb\nc\n", 0) == ""
    assert tail("a\nb\nc\n", -5) == ""


def test_tail_keeps_partial_last_line():
    assert tail("a\nb\n[190", 2).splitlines() == ["b", "[190"]


def test_done_markers_still_exist_in_the_scripts():
    scan = (ROOT / "scripts" / "run_market_scan.py").read_text(encoding="utf-8")
    daily = (ROOT / "scripts" / "run_daily_signal.py").read_text(encoding="utf-8")
    backtest = (ROOT / "scripts" / "run_backtest.py").read_text(encoding="utf-8")
    assert 'print(f"已保存: {out}")' in scan
    assert 'print(f"已保存: {out}")' in daily
    assert "全部完成:" in backtest, "回测脚本必须打一行整轮完成标记（循环外、只打一次）"
    assert backtest.index("全部完成:") > backtest.index("报告目录:"), \
        "整轮完成标记必须在 per-strategy 的报告目录行之后（循环外）"


def test_progress_is_frozen():
    p = parse_market_scan("")
    with pytest.raises(Exception):
        p.current = 5  # type: ignore[misc]
    assert isinstance(p, Progress)


def test_fetching_the_listing_says_what_it_is_waiting_for():
    log = ("login success!\n"
           "本地清单已过期（as_of=2026-08-20），重新拉取全市场清单…\n")
    p = parse_market_scan(log)
    assert "全市场清单" in p.phase, p.phase
    assert p.current is None and p.total is None and p.eta_s is None


def test_the_listing_phase_gives_way_once_the_listing_is_in():
    log = ("本地清单已过期（as_of=2026-08-20），重新拉取全市场清单…\n"
           "已拉取全市场清单 3012 只并保存到 data/symbols.parquet（as_of=2026-09-01）\n"
           "基准日 2026-09-01，扫描池 3012 只，策略: ['ma_cross']\n")
    p = parse_market_scan(log)
    assert "全市场清单" not in p.phase, p.phase
    assert p.total == 3012


@pytest.mark.parametrize("first_line", [
    "本地无全市场清单（data/symbols.parquet），首次拉取全市场清单…",
    "本地清单已过期（as_of=2026-08-20），重新拉取全市场清单…",
    "按 --refresh-symbols 重新拉取全市场清单…",
])
def test_all_three_listing_entry_points_are_recognised(first_line):
    assert "全市场清单" in parse_market_scan(first_line + "\n").phase


def test_an_empty_log_is_still_just_starting():
    assert parse_market_scan("").phase == progress_module.STARTING


from quant.runner import process, progress

FIX = Path(__file__).resolve().parent / "fixtures"


def test_parse_market_breadth_counts_saved_and_skipped_rows():
    p = progress.parse_market_breadth((FIX / "market_breadth_sample.log").read_text("utf-8"))
    assert (p.current, p.total) == (3, 3) and p.phase == progress.DONE
    assert p.extras["已补"] == "2 天" and p.extras["跳过"] == "1 天"
    assert p.eta_s is None


def test_parse_market_breadth_eta_uses_the_last_ten_durations():
    log = "待补 20 天\n" + "\n".join(f"[{i}/20] 2026-0{9}-{25 - i:02d} 5000 行 用时 {10 + i}s" for i in range(1, 13))
    p = progress.parse_market_breadth(log)
    assert p.current == 12 and p.total == 20
    avg = sum(10 + i for i in range(3, 13)) / 10
    assert abs(p.eta_s - avg * 8) < 1e-6 and p.phase == "补数中"


def test_parse_market_breadth_header_only_is_starting():
    p = progress.parse_market_breadth("login success!\n待补 5 天\n")
    assert p.total == 5 and p.current is None and p.phase == "补数中"
    assert progress.parse_market_breadth("").phase == progress.STARTING


def test_failed_log_is_failed_after_zombie_reaping(tmp_path):
    log = (FIX / "market_breadth_failed.log").read_text("utf-8")
    assert not any(m in log for m in process.DONE_MARKERS)
    p = progress.parse_market_breadth(log)
    assert p.phase == "失败" and "2026-08-14" in p.extras["错误"]
