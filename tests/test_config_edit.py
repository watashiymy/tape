import hashlib
import os
import stat
from pathlib import Path

import pytest
import yaml

from quant import config
from quant.config import load_settings
from quant.config_edit import (replace_universe_block, write_local_universe,
                               write_universe)

REAL_CONFIG = Path(__file__).resolve().parent.parent / "config" / "settings.yaml"


def _outside_universe(text: str) -> tuple[str, str]:
    # 不复用 config_edit 里的定位函数：它定位错了，这里才发现得了。
    return text[:text.index("universe:")], text[text.index("\nbenchmark:"):]


def test_real_config_only_universe_block_changes():
    original = REAL_CONFIG.read_text(encoding="utf-8")
    result = replace_universe_block(original, ["600519", "000333", "601318"])

    assert _outside_universe(result) == _outside_universe(original)
    assert result != original

    loaded = yaml.safe_load(result)
    assert loaded["universe"] == ["600519", "000333", "601318"]
    assert loaded["benchmark"] == yaml.safe_load(original)["benchmark"]
    assert loaded["costs"] == yaml.safe_load(original)["costs"]
    assert loaded["scan"] == yaml.safe_load(original)["scan"]


def test_real_config_reloads_identically_except_universe(tmp_path):
    import dataclasses

    from quant.config import load_settings
    original = REAL_CONFIG.read_text(encoding="utf-8")
    out = tmp_path / "settings.yaml"
    out.write_text(replace_universe_block(original, ["600519", "000333"]), encoding="utf-8")
    assert load_settings(out) == dataclasses.replace(
        load_settings(REAL_CONFIG), universe=("600519", "000333"))


def test_real_config_keeps_every_comment():
    original = REAL_CONFIG.read_text(encoding="utf-8")
    result = replace_universe_block(original, ["600519"])
    comments = [ln for ln in original.splitlines() if "#" in ln]
    assert comments, "真实配置里应当有注释，否则这条测试形同虚设"
    for ln in comments:
        assert ln in result.splitlines(), f"注释行丢失: {ln!r}"


def test_real_config_roundtrip_is_idempotent():
    original = REAL_CONFIG.read_text(encoding="utf-8")
    once = replace_universe_block(original, ["600519", "000333"])
    twice = replace_universe_block(once, ["600519", "000333"])
    assert twice == once


def test_single_line_flow():
    text = 'universe: ["600519", "000333"]\nbenchmark: "000300"\n'
    assert replace_universe_block(text, ["600519", "600036"]) == (
        'universe: [\n'
        '  "600519",\n'
        '  "600036"\n'
        ']\n'
        'benchmark: "000300"\n'
    )


def test_multi_line_flow_matching_committed_style():
    text = ('universe: ["600519", "600036", "601318", "600900", "000333",\n'
            '           "600030", "600276", "601088", "600887", "601899"]\n'
            'benchmark: "000300"\n')
    result = replace_universe_block(text, ["600519", "600036"])
    assert result == (
        'universe: [\n'
        '  "600519",\n'
        '  "600036"\n'
        ']\n'
        'benchmark: "000300"\n'
    )


def test_inline_comment_after_closing_bracket_is_kept():
    text = 'universe: ["600519"]   # 我的池子\nbenchmark: "000300"\n'
    result = replace_universe_block(text, ["600519", "000333"])
    assert result == (
        'universe: [\n'
        '  "600519",\n'
        '  "000333"\n'
        ']   # 我的池子\n'
        'benchmark: "000300"\n'
    )
    assert yaml.safe_load(result)["universe"] == ["600519", "000333"]


def test_universe_not_on_first_line():
    text = ('# 顶部说明\n'
            'benchmark: "000300"\n'
            'universe: ["600519"]\n'
            'backtest: {start: "2016-01-01", capital: 100}\n')
    result = replace_universe_block(text, ["000333"])
    assert result == ('# 顶部说明\n'
                      'benchmark: "000300"\n'
                      'universe: [\n'
                      '  "000333"\n'
                      ']\n'
                      'backtest: {start: "2016-01-01", capital: 100}\n')


def test_weird_whitespace_inside_value():
    text = ('universe:   [   "600519" ,\n'
            '\n'
            '        "000333"   ,   "600036"   ]   \n'
            'benchmark: "000300"\n')
    result = replace_universe_block(text, ["600519"])
    assert result == ('universe: [\n'
                      '  "600519"\n'
                      ']   \n'
                      'benchmark: "000300"\n')


def test_single_quoted_and_bare_values_are_accepted():
    text = "universe: ['600519', 600036]\nbenchmark: \"000300\"\n"
    result = replace_universe_block(text, ["600519"])
    assert result == 'universe: [\n  "600519"\n]\nbenchmark: "000300"\n'


def test_universe_is_last_key_without_trailing_newline():
    text = 'benchmark: "000300"\nuniverse: ["600519"]'
    assert replace_universe_block(text, ["000333"]) == (
        'benchmark: "000300"\nuniverse: [\n  "000333"\n]')


def test_crlf_block_stays_crlf():
    text = 'universe: ["600519"]\r\nbenchmark: "000300"\r\n'
    result = replace_universe_block(text, ["600519", "000333"])
    assert result == ('universe: [\r\n'
                      '  "600519",\r\n'
                      '  "000333"\r\n'
                      ']\r\n'
                      'benchmark: "000300"\r\n')


def test_nested_key_named_universe_is_not_touched():
    text = ('universe: ["600519"]\n'
            'scan:\n'
            '  universe: ["000333"]\n')
    result = replace_universe_block(text, ["600036"])
    assert result == ('universe: [\n  "600036"\n]\n'
                      'scan:\n'
                      '  universe: ["000333"]\n')


def test_missing_universe_key_raises():
    with pytest.raises(ValueError, match="universe"):
        replace_universe_block('benchmark: "000300"\n', ["600519"])


def test_duplicate_universe_key_raises():
    text = 'universe: ["600519"]\nbenchmark: "000300"\nuniverse: ["000333"]\n'
    with pytest.raises(ValueError, match="2 个|多个"):
        replace_universe_block(text, ["600036"])


def test_block_sequence_style_raises_instead_of_corrupting():
    text = 'universe:\n  - "600519"\n  - "000333"\nbenchmark: "000300"\n'
    with pytest.raises(ValueError, match="flow"):
        replace_universe_block(text, ["600036"])


def test_unclosed_flow_raises():
    text = 'universe: ["600519",\n'
    with pytest.raises(ValueError, match="未闭合|闭合"):
        replace_universe_block(text, ["600036"])


def test_comment_inside_block_raises_rather_than_silently_dropping():
    text = ('universe: ["600519",   # 茅台\n'
            '           "000333"]\n'
            'benchmark: "000300"\n')
    with pytest.raises(ValueError, match="注释"):
        replace_universe_block(text, ["600036"])


@pytest.mark.parametrize("bad", [[], ()])
def test_empty_symbols_raises(bad):
    with pytest.raises(ValueError, match="不能为空"):
        replace_universe_block('universe: ["600519"]\n', bad)


@pytest.mark.parametrize("bad", ["60051", "6005190", "60051a", "", '600519"', "600519\n"])
def test_bad_symbol_raises(bad):
    with pytest.raises(ValueError):
        replace_universe_block('universe: ["600519"]\n', [bad])


def test_symbols_are_quoted_so_leading_zeros_survive():
    result = replace_universe_block('universe: ["600519"]\n', ["000333", "000001"])
    assert '"000333"' in result
    loaded = yaml.safe_load(result)["universe"]
    assert loaded == ["000333", "000001"]
    assert all(isinstance(s, str) for s in loaded)


def test_duplicates_are_removed_keeping_first_position():
    result = replace_universe_block('universe: ["600519"]\n',
                                    ["000333", "600519", "000333"])
    assert yaml.safe_load(result)["universe"] == ["000333", "600519"]


@pytest.fixture
def cfg(tmp_path) -> Path:
    p = tmp_path / "settings.yaml"
    p.write_text(REAL_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    return p


def test_write_universe_writes_and_keeps_everything_else(cfg):
    before = cfg.read_text(encoding="utf-8")
    write_universe(cfg, ["600519", "000333"])
    after = cfg.read_text(encoding="utf-8")
    assert _outside_universe(after) == _outside_universe(before)
    assert yaml.safe_load(after)["universe"] == ["600519", "000333"]
    assert list(cfg.parent.glob("*.tmp")) == []


def test_write_universe_rolls_back_when_reload_raises(cfg, monkeypatch):
    before = cfg.read_bytes()

    def boom(_path):
        raise ValueError("模拟解析失败")

    monkeypatch.setattr("quant.config_edit.load_settings", boom)
    with pytest.raises(RuntimeError, match="回滚"):
        write_universe(cfg, ["600519", "000333"])
    assert cfg.read_bytes() == before
    assert list(cfg.parent.glob("*.tmp")) == []


def test_write_universe_rolls_back_when_reload_mismatches(cfg, monkeypatch):
    import dataclasses

    import quant.config_edit as ce
    real = ce.load_settings
    before = cfg.read_bytes()

    def wrong(path):
        return dataclasses.replace(real(path), universe=("999999",))

    monkeypatch.setattr(ce, "load_settings", wrong)
    with pytest.raises(RuntimeError, match="回滚"):
        write_universe(cfg, ["600519", "000333"])
    assert cfg.read_bytes() == before


def test_write_universe_rejects_bad_input_before_touching_file(cfg):
    before = cfg.read_bytes()
    with pytest.raises(ValueError):
        write_universe(cfg, ["60051"])
    with pytest.raises(ValueError, match="不能为空"):
        write_universe(cfg, [])
    assert cfg.read_bytes() == before


def test_write_universe_keeps_file_mode(cfg):
    os.chmod(cfg, 0o644)
    write_universe(cfg, ["600519"])
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o644


def test_write_universe_accepts_str_path(cfg):
    write_universe(str(cfg), ["600519"])
    assert yaml.safe_load(cfg.read_text(encoding="utf-8"))["universe"] == ["600519"]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_write_local_universe_creates_the_file_and_leaves_settings_yaml_alone(cfg):
    before = _sha256(cfg)

    got = write_local_universe(cfg, ["000651", "000858"])

    assert got == ("000651", "000858")
    assert _sha256(cfg) == before, "写本地池子时 settings.yaml 被动了"
    assert load_settings(cfg).universe == ("000651", "000858")
    assert config.universe_source(cfg) == config.local_universe_path(cfg)


def test_the_local_file_says_what_it_is_and_how_to_get_rid_of_it(cfg):
    write_local_universe(cfg, ["000651"])
    text = config.local_universe_path(cfg).read_text(encoding="utf-8")

    assert "universe" in text
    assert "版本控制" in text, f"没写明它不受版本控制：{text}"
    assert "settings.yaml" in text and "删" in text, f"没写明删掉它会回到种子：{text}"
    assert '"000651"' in text, f"代码必须带引号，否则 000333 会被读成 219：{text}"


def test_write_local_universe_rewrites_the_whole_file(cfg):
    write_local_universe(cfg, ["000651", "000858"])
    write_local_universe(cfg, ["600519"])

    text = config.local_universe_path(cfg).read_text(encoding="utf-8")
    assert "000651" not in text and "000858" not in text, text
    assert load_settings(cfg).universe == ("600519",)


def test_write_local_universe_is_atomic_and_leaves_no_tmp_files(cfg):
    write_local_universe(cfg, ["000651"])
    assert list(cfg.parent.glob("*.tmp")) == []


def test_a_brand_new_local_file_is_private(cfg):
    write_local_universe(cfg, ["000651"])
    assert stat.S_IMODE(config.local_universe_path(cfg).stat().st_mode) == 0o600


def test_rewriting_an_existing_local_file_keeps_its_mode(cfg):
    write_local_universe(cfg, ["000651"])
    local = config.local_universe_path(cfg)
    os.chmod(local, 0o644)

    write_local_universe(cfg, ["000858"])

    assert stat.S_IMODE(local.stat().st_mode) == 0o644


def test_write_local_universe_rejects_bad_input_before_creating_anything(cfg):
    before = _sha256(cfg)
    for bad in (["60051"], [], ["茅台"]):
        with pytest.raises(ValueError):
            write_local_universe(cfg, bad)
    assert not config.local_universe_path(cfg).exists()
    assert _sha256(cfg) == before


def test_a_failed_recheck_on_the_first_write_removes_the_local_file(cfg, monkeypatch):
    before = _sha256(cfg)

    def boom(_path):
        raise ValueError("模拟解析失败")

    monkeypatch.setattr("quant.config_edit.load_settings", boom)
    with pytest.raises(RuntimeError, match="回滚"):
        write_local_universe(cfg, ["000651"])

    assert not config.local_universe_path(cfg).exists(), "复核没过却留下了本地文件"
    assert _sha256(cfg) == before
    assert list(cfg.parent.glob("*.tmp")) == []


def test_a_failed_recheck_restores_the_previous_local_file(cfg, monkeypatch):
    write_local_universe(cfg, ["000651", "000858"])
    local = config.local_universe_path(cfg)
    before = local.read_bytes()

    def boom(_path):
        raise ValueError("模拟解析失败")

    monkeypatch.setattr("quant.config_edit.load_settings", boom)
    with pytest.raises(RuntimeError, match="回滚"):
        write_local_universe(cfg, ["600519"])

    assert local.read_bytes() == before
    assert load_settings(cfg).universe == ("000651", "000858")


def test_a_mismatching_recheck_rolls_back_too(cfg, monkeypatch):
    import dataclasses

    import quant.config_edit as ce
    real = ce.load_settings

    def wrong(path):
        return dataclasses.replace(real(path), universe=("999999",))

    monkeypatch.setattr(ce, "load_settings", wrong)
    with pytest.raises(RuntimeError, match="回滚"):
        write_local_universe(cfg, ["000651"])
    assert not config.local_universe_path(cfg).exists()


def test_write_local_universe_accepts_str_path(cfg):
    write_local_universe(str(cfg), ["000651"])
    assert load_settings(cfg).universe == ("000651",)


def test_no_settings_yaml_means_no_leftover_local_file(tmp_path):
    cfg = tmp_path / "settings.yaml"

    with pytest.raises(RuntimeError, match="回滚"):
        write_local_universe(cfg, ["000651"])

    assert not config.local_universe_path(cfg).exists()
    assert list(tmp_path.glob("*.tmp")) == []
