import dataclasses
from datetime import date
from pathlib import Path

import pytest

from quant import config
from quant.config import load_settings

REAL_CONFIG = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"


def test_load_settings(tmp_path):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(
        """
universe: ["600519", "000333"]
benchmark: "000300"
backtest: {start: "2016-01-01", capital: 5000000}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax:
    - {until: "2023-08-27", rate: 0.001}
    - {from: "2023-08-28", rate: 0.0005}
  slippage: 0.001
strategies:
  ma_cross: {fast: 20, slow: 60}
""",
        encoding="utf-8",
    )
    s = load_settings(cfg)
    assert s.universe == ("600519", "000333")
    assert s.start == date(2016, 1, 1)
    assert s.capital == 5_000_000
    assert s.costs.commission_min == 5.0
    assert s.strategies["ma_cross"]["fast"] == 20


def test_stamp_rate_segments(tmp_path):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(
        """
universe: ["600519"]
benchmark: "000300"
backtest: {start: "2016-01-01", capital: 1000000}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax:
    - {until: "2023-08-27", rate: 0.001}
    - {from: "2023-08-28", rate: 0.0005}
  slippage: 0.001
strategies: {}
""",
        encoding="utf-8",
    )
    c = load_settings(cfg).costs
    assert c.stamp_rate(date(2023, 8, 27)) == 0.001
    assert c.stamp_rate(date(2023, 8, 28)) == 0.0005
    assert c.stamp_rate(date(2016, 1, 4)) == 0.001
    assert c.stamp_rate(date(2026, 8, 14)) == 0.0005


def test_stamp_rate_three_segments_and_order_independent(tmp_path):
    body = """
universe: ["600519"]
benchmark: "000300"
backtest: {start: "2016-01-01", capital: 1000000}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax:
%s
  slippage: 0.001
strategies: {}
"""
    seg_a = '    - {until: "2023-08-27", rate: 0.001}'
    # 中间这段两头都要有边界：只有两段时，「碰到任一边界就算命中」的写法也全对，测不出来。
    seg_b = '    - {from: "2023-08-28", until: "2026-12-31", rate: 0.0005}'
    seg_c = '    - {from: "2027-01-01", rate: 0.00025}'

    for name, segs in [("正序", [seg_a, seg_b, seg_c]), ("乱序", [seg_c, seg_a, seg_b])]:
        cfg = tmp_path / f"s_{name}.yaml"
        cfg.write_text(body % "\n".join(segs), encoding="utf-8")
        c = load_settings(cfg).costs
        assert c.stamp_rate(date(2016, 1, 4)) == 0.001, name
        assert c.stamp_rate(date(2024, 5, 6)) == 0.0005, name
        assert c.stamp_rate(date(2027, 6, 1)) == 0.00025, name


def test_stamp_rate_gap_raises_loudly(tmp_path):
    cfg = tmp_path / "gap.yaml"
    cfg.write_text("""
universe: ["600519"]
benchmark: "000300"
backtest: {start: "2016-01-01", capital: 1000000}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax:
    - {until: "2020-12-31", rate: 0.001}
    - {from: "2022-01-01", rate: 0.0005}
  slippage: 0.001
strategies: {}
""", encoding="utf-8")
    c = load_settings(cfg).costs
    with pytest.raises(ValueError, match="没有覆盖"):
        c.stamp_rate(date(2021, 6, 1))


_BODY = """
universe: %s
benchmark: "000300"
backtest: {start: "2016-01-01", capital: %s}
costs:
  commission_rate: 0.00025
  commission_min: 5.0
  stamp_tax:
    - {until: "2023-08-27", rate: 0.001}
    - {from: "2023-08-28", rate: 0.0005}
  slippage: 0.001
strategies: {}
"""


def test_empty_universe_raises(tmp_path):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(_BODY % ("[]", "5000000"), encoding="utf-8")
    with pytest.raises(ValueError, match="universe 不能为空"):
        load_settings(cfg)


@pytest.mark.parametrize("capital", ["-5000000", "0"])
def test_nonpositive_capital_raises(tmp_path, capital):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(_BODY % ('["600519"]', capital), encoding="utf-8")
    with pytest.raises(ValueError, match="capital"):
        load_settings(cfg)


def test_real_config_file():
    s = load_settings(REAL_CONFIG)
    assert len(s.universe) >= 1
    assert all(len(c) == 6 and c.isdigit() for c in s.universe)
    assert s.capital == 5_000_000
    assert s.costs.commission_rate == 0.00025
    assert s.costs.commission_min == 5.0
    assert s.costs.slippage == 0.001
    assert s.costs.stamp_rate(date(2023, 8, 27)) == 0.001
    assert s.costs.stamp_rate(date(2023, 8, 28)) == 0.0005
    assert set(s.strategies) == {"ma_cross", "donchian", "tsmom"}
    assert s.strategies["tsmom"] == {"lookback": 250}, "≈12 个月，见设计 §3.2"
    assert s.overlays.atr_stop.enabled is True
    assert s.overlays.atr_stop.n == 20
    assert s.overlays.atr_stop.k == 3.0
    assert s.overlays.trend_filter.enabled is True
    assert s.overlays.trend_filter.n == 200
    assert s.scan.history_days == 400
    assert s.scan.min_avg_amount == 50_000_000
    assert s.scan.top_n == 20


def test_scan_defaults_when_section_missing(tmp_path):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(_BODY % ('["600519"]', "5000000"), encoding="utf-8")
    s = load_settings(cfg)
    assert s.scan.history_days == 400
    assert s.scan.min_avg_amount == 50_000_000
    assert s.scan.top_n == 20


def test_scan_section_parsed(tmp_path):
    cfg = tmp_path / "s.yaml"
    cfg.write_text(_BODY % ('["600519"]', "5000000")
                   + "scan: {history_days: 500, min_avg_amount: 80000000}\n",
                   encoding="utf-8")
    s = load_settings(cfg)
    assert s.scan.history_days == 500
    assert s.scan.min_avg_amount == 80_000_000
    assert s.scan.top_n == 20


def _cfg(tmp_path, extra: str = "") -> Path:
    cfg = tmp_path / "s.yaml"
    cfg.write_text(_BODY % ('["600519"]', "5000000") + extra, encoding="utf-8")
    return cfg


def test_overlays_default_to_all_disabled_when_the_section_is_missing(tmp_path):
    s = load_settings(_cfg(tmp_path))
    assert s.overlays.atr_stop.enabled is False
    assert s.overlays.trend_filter.enabled is False


def test_the_overlays_section_is_parsed(tmp_path):
    s = load_settings(_cfg(tmp_path, "overlays:\n  atr_stop: {enabled: true, n: 10, k: 2.5}\n"))
    assert s.overlays.atr_stop.enabled is True
    assert s.overlays.atr_stop.n == 10
    assert s.overlays.atr_stop.k == 2.5


def test_the_trend_filter_overlay_is_parsed(tmp_path):
    s = load_settings(_cfg(tmp_path,
                           "overlays:\n  trend_filter: {enabled: true, n: 120}\n"))
    assert s.overlays.trend_filter.enabled is True
    assert s.overlays.trend_filter.n == 120
    assert s.overlays.atr_stop.enabled is False, "只写一个叠加层，另一个保持默认关闭"


def test_a_partial_trend_filter_entry_keeps_the_designed_default_window(tmp_path):
    s = load_settings(_cfg(tmp_path, "overlays:\n  trend_filter: {enabled: true}\n"))
    assert (s.overlays.trend_filter.enabled, s.overlays.trend_filter.n) == (True, 200)


def test_a_partial_overlay_entry_keeps_the_designed_defaults(tmp_path):
    s = load_settings(_cfg(tmp_path, "overlays:\n  atr_stop: {enabled: true}\n"))
    assert (s.overlays.atr_stop.enabled, s.overlays.atr_stop.n, s.overlays.atr_stop.k) \
        == (True, 20, 3.0)


@pytest.mark.parametrize("entry, needle, why", [
    ("{enabled: true, n: 0}", "atr_stop.n", "rolling(0) 无警告地返回全 NaN → 止损永不触发"),
    ("{enabled: true, n: -5}", "atr_stop.n", "负窗口"),
    ("{enabled: true, n: 2.5}", "atr_stop.n", "浮点窗口迟到 rolling 才崩且报错误导"),
    ("{enabled: true, n: \"20\"}", "atr_stop.n", "字符串窗口"),
    ("{enabled: true, n: true}", "atr_stop.n",
     "YAML 的 true 是 bool，而 isinstance(True, int) 为真——会静默变成 rolling(1)"),
    ("{enabled: true, k: 0}", "atr_stop.k", "k=0 → 阈值就是 peak，任何回撤都止损"),
    ("{enabled: true, k: -3.0}", "atr_stop.k", "负 k → 阈值在 peak 之上，一入场就止损"),
    ("{enabled: true, k: \"3.0\"}", "atr_stop.k", "字符串 k 会在乘法处才崩"),
    ("{enabled: \"false\"}", "atr_stop.enabled",
     "字符串 \"false\" 是真值——本想关掉的叠加层会静默开着"),
    ("{enabled: 1}", "atr_stop.enabled", "1/0 不是 bool，语义靠猜"),
])
def test_bad_overlay_params_raise_and_name_the_parameter(tmp_path, entry, needle, why):
    with pytest.raises(ValueError, match=needle) as e:
        load_settings(_cfg(tmp_path, f"overlays:\n  atr_stop: {entry}\n"))
    assert "实际" in str(e.value), f"报错必须给出实际值（{why}）: {e.value}"


def test_an_unknown_overlay_name_raises_instead_of_being_ignored(tmp_path):
    with pytest.raises(ValueError, match="vol_target") as e:
        load_settings(_cfg(tmp_path, "overlays:\n  vol_target: {enabled: true}\n"))
    for name in ("atr_stop", "trend_filter"):
        assert name in str(e.value), f"报错要列出可用的叠加层名，缺 {name}"


@pytest.mark.parametrize("entry, needle, why", [
    ("{enabled: true, n: 0}", "trend_filter.n",
     "rolling(0) 无警告地返回全 NaN → gate 恒为 False，策略从此一次都不入场"),
    ("{enabled: true, n: -5}", "trend_filter.n", "负窗口"),
    ("{enabled: true, n: 200.0}", "trend_filter.n", "浮点窗口迟到 rolling 才崩且报错误导"),
    ("{enabled: true, n: \"200\"}", "trend_filter.n", "字符串窗口"),
    ("{enabled: true, n: true}", "trend_filter.n",
     "YAML 的 true 是 bool，而 isinstance(True, int) 为真——会静默变成 MA(1)，"
     "而 MA(1) 就是收盘价本身，gate 恒为 False（判据是严格 >）"),
    ("{enabled: \"false\"}", "trend_filter.enabled",
     "字符串 \"false\" 是真值——本想关掉的过滤会静默开着，信号凭空少一批"),
    ("{enabled: 1}", "trend_filter.enabled", "1/0 不是 bool，语义靠猜"),
])
def test_bad_trend_filter_params_raise_and_name_the_parameter(tmp_path, entry, needle, why):
    with pytest.raises(ValueError, match=needle) as e:
        load_settings(_cfg(tmp_path, f"overlays:\n  trend_filter: {entry}\n"))
    assert "实际" in str(e.value), f"报错必须给出实际值（{why}）: {e.value}"


@pytest.mark.parametrize("entry, needle, why", [
    ("{enable: true}", "enable", "enabled 漏了 d → 过滤静默关着，回测按无过滤口径跑完 exit 0"),
    ("{enabled: true, nn: 200}", "nn", "n 打成 nn → 窗口悄悄回到默认 200"),
    ("{enabled: true, N: 200}", "N", "YAML 键区分大小写：N 不是 n"),
    ("{enabled: true, ma_n: 200}", "ma_n", "凭印象写的参数名"),
    ("{enabled: true, k: 3.0}", "k", "把 atr_stop 的参数写到 trend_filter 里"),
])
def test_an_unknown_key_inside_the_trend_filter_raises(tmp_path, entry, needle, why):
    with pytest.raises(ValueError) as e:
        load_settings(_cfg(tmp_path, f"overlays:\n  trend_filter: {entry}\n"))
    msg = str(e.value)
    # 带引号比对：不带的话，报错里列出的可用键 enabled 会让 enable 也匹配上。
    assert f"'{needle}'" in msg, f"报错必须点名认不出的键（{why}）: {msg}"
    assert "trend_filter" in msg, f"报错要说清是哪个叠加层的参数: {msg}"


def test_the_trend_filter_dataclass_validates_on_construction():
    with pytest.raises(ValueError, match="trend_filter.n"):
        config.TrendFilterCfg(enabled=True, n=0)
    ok = config.TrendFilterCfg(enabled=True, n=200)
    assert (ok.enabled, ok.n) == (True, 200)


def test_overlay_params_are_validated_even_when_disabled(tmp_path):
    with pytest.raises(ValueError, match="atr_stop.n"):
        load_settings(_cfg(tmp_path, "overlays:\n  atr_stop: {enabled: false, n: 0}\n"))
    with pytest.raises(ValueError, match="trend_filter.n"):
        load_settings(_cfg(tmp_path, "overlays:\n  trend_filter: {enabled: false, n: 0}\n"))


def test_the_overlay_dataclass_validates_on_construction():
    with pytest.raises(ValueError, match="atr_stop.k"):
        config.AtrStopCfg(enabled=True, n=20, k=0.0)
    ok = config.AtrStopCfg(enabled=True, n=20, k=3.0)
    assert (ok.n, ok.k) == (20, 3.0)


@pytest.mark.parametrize("entry, needle, why", [
    ("{enable: true, k: 2.0}", "enable",
     "enabled 漏了 d → 止损静默关着，写进去的 k 一点用没有，回测按无止损口径跑完 exit 0"),
    ("{enabled: true, kk: 2.0}", "kk", "k 打成 kk → k 悄悄回到默认 3.0，认输点整体变松"),
    ("{enabled: true, N: 20}", "N", "YAML 键区分大小写：N 不是 n，窗口静默回到 20"),
    ("{enabled: true, k: 2.0, atr_n: 10}", "atr_n", "凭印象写的参数名"),
])
def test_an_unknown_key_inside_an_overlay_raises_instead_of_being_ignored(
        tmp_path, entry, needle, why):
    with pytest.raises(ValueError) as e:
        load_settings(_cfg(tmp_path, f"overlays:\n  atr_stop: {entry}\n"))
    msg = str(e.value)
    assert f"'{needle}'" in msg, f"报错必须点名认不出的键（{why}）: {msg}"
    assert "atr_stop" in msg, f"报错要说清是哪个叠加层的参数: {msg}"


@pytest.mark.parametrize("body, needle, why", [
    ("overlays: 5\n", "overlays", "整段写成一个标量"),
    ("overlays:\n  atr_stop: 3.0\n", "atr_stop",
     "把 k 直接写在叠加层名后面（很自然的手误）——旧代码在 .get 上抛 "
     "AttributeError: 'float' object has no attribute 'get'"),
    ("overlays:\n  atr_stop: [enabled, true]\n", "atr_stop", "写成列表"),
    ("overlays:\n  trend_filter: 200\n", "trend_filter",
     "把 n 直接写在叠加层名后面（同 atr_stop 的那种手误）"),
    ("scan: 400\n", "scan", "整段写成一个标量——旧代码 or {} 直接把它当空段吞了"),
])
def test_a_non_mapping_config_section_raises_and_names_the_section(
        tmp_path, body, needle, why):
    with pytest.raises(ValueError, match=needle) as e:
        load_settings(_cfg(tmp_path, body))
    assert "实际" in str(e.value), f"报错必须给出实际值（{why}）: {e.value}"


def test_an_empty_section_still_means_all_defaults(tmp_path):
    s = load_settings(_cfg(tmp_path, "overlays:\n"))
    assert s.overlays.atr_stop.enabled is False
    assert s.overlays.trend_filter.enabled is False
    s2 = load_settings(_cfg(tmp_path, "overlays:\n  atr_stop:\n  trend_filter:\n"))
    assert (s2.overlays.atr_stop.enabled, s2.overlays.atr_stop.n,
            s2.overlays.atr_stop.k) == (False, 20, 3.0)
    assert (s2.overlays.trend_filter.enabled, s2.overlays.trend_filter.n) == (False, 200)
    s3 = load_settings(_cfg(tmp_path, "scan:\n"))
    assert (s3.scan.history_days, s3.scan.min_avg_amount, s3.scan.top_n) \
        == (400, 50_000_000, 20)


def test_an_unknown_key_in_the_scan_section_raises(tmp_path):
    with pytest.raises(ValueError) as e:
        load_settings(_cfg(tmp_path, "scan: {min_avg_amout: 80000000}\n"))
    assert "'min_avg_amout'" in str(e.value)
    assert "min_avg_amount" in str(e.value), "报错要列出可用的键，好让人一眼看出差在哪"


def _seeded(tmp_path, seed='["600519", "000333"]') -> Path:
    cfg = tmp_path / "config" / "settings.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(_BODY % (seed, "5000000"), encoding="utf-8")
    return cfg


def _local(cfg: Path, text: str) -> Path:
    path = config.local_universe_path(cfg)
    path.write_text(text, encoding="utf-8")
    return path


def test_local_universe_path_sits_next_to_settings_yaml(tmp_path):
    cfg = _seeded(tmp_path)
    assert config.local_universe_path(cfg) == cfg.parent / "universe.local.yaml"
    assert config.local_universe_path(str(cfg)) == cfg.parent / "universe.local.yaml"


def test_without_a_local_file_the_seed_is_used(tmp_path):
    cfg = _seeded(tmp_path)
    assert load_settings(cfg).universe == ("600519", "000333")
    assert config.load_local_universe(cfg) is None
    assert config.universe_source(cfg) is None


def test_a_local_file_overrides_the_seed(tmp_path):
    cfg = _seeded(tmp_path)
    local = _local(cfg, 'universe: ["000651", "000858"]\n')

    s = load_settings(cfg)

    assert s.universe == ("000651", "000858")
    assert config.load_local_universe(cfg) == ("000651", "000858")
    assert config.universe_source(cfg) == local


def test_the_override_touches_nothing_but_the_universe(tmp_path):
    cfg = _seeded(tmp_path)
    before = load_settings(cfg)
    _local(cfg, 'universe: ["000651"]\n')

    assert load_settings(cfg) == dataclasses.replace(before, universe=("000651",))


@pytest.mark.parametrize("text, why", [
    ("universe: [\n", "YAML 语法坏了（手改到一半存盘）"),
    ("universe: []\n", "空列表"),
    ('universe: "000651"\n', "写成了字符串，不是列表"),
    ("universe: {a: 1}\n", "写成了字典"),
    ("pool: [\"000651\"]\n", "键名拼错，没有 universe"),
    ("", "文件是空的"),
])
def test_a_broken_local_file_raises_and_names_the_path(tmp_path, text, why):
    cfg = _seeded(tmp_path)
    local = _local(cfg, text)

    for call in (lambda: load_settings(cfg), lambda: config.load_local_universe(cfg),
                 lambda: config.universe_source(cfg)):
        with pytest.raises(ValueError) as ei:
            call()
        msg = str(ei.value)
        assert str(local) in msg, f"{why}：报错没指名路径：{msg}"
        assert "删除" in msg and "settings.yaml" in msg, \
            f"{why}：报错没给出路（删掉它就回到种子池子）：{msg}"


def test_a_broken_local_file_never_yields_the_seed(tmp_path):
    cfg = _seeded(tmp_path, seed='["600519"]')
    _local(cfg, "universe: []\n")

    with pytest.raises(ValueError):
        load_settings(cfg)
    assert "600519" not in config.local_universe_path(cfg).read_text(encoding="utf-8")


def test_an_octal_looking_code_in_the_local_file_raises(tmp_path):
    cfg = _seeded(tmp_path)
    _local(cfg, "universe: [000333]\n")

    # YAML 1.1 把不加引号的 000333 当八进制读成 219。
    with pytest.raises(ValueError, match="219"):
        load_settings(cfg)


def test_duplicates_in_the_local_file_are_collapsed(tmp_path):
    cfg = _seeded(tmp_path)
    _local(cfg, 'universe: ["000651", "000858", "000651"]\n')

    assert load_settings(cfg).universe == ("000651", "000858")


def test_the_real_repo_config_loads_with_whatever_local_file_is_here():
    s = load_settings(REAL_CONFIG)
    assert len(s.universe) >= 1
    assert all(len(c) == 6 and c.isdigit() for c in s.universe)
    source = config.universe_source(REAL_CONFIG)
    assert source is None or source == config.local_universe_path(REAL_CONFIG)
