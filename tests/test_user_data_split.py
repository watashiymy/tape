import subprocess
from pathlib import Path

import pytest

from quant import config
from quant.journal import stop_seen, store

ROOT = Path(__file__).resolve().parent.parent

USER_DATA = (
    "journal/trades.csv",
    "journal/trades.csv.bak",
    "journal/stop_seen.json",
    "config/universe.local.yaml",
)


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


@pytest.mark.parametrize("rel", USER_DATA)
def test_every_user_data_path_is_ignored_and_untracked(rel):
    proc = _git("check-ignore", rel)
    assert proc.returncode == 0, (
        f"{rel} 没有被忽略（或它已被 git 跟踪）：这是用户数据，"
        f"不该进版本控制。git check-ignore 输出：{proc.stdout!r} {proc.stderr!r}")


@pytest.mark.parametrize("rel", USER_DATA)
def test_no_user_data_file_is_in_the_index(rel):
    proc = _git("ls-files", "--error-unmatch", rel)
    assert proc.returncode != 0, f"{rel} 还在 git 索引里：先 git rm --cached 停止跟踪"


def test_leftover_temp_files_beside_the_journal_are_ignored_too(tmp_path):
    for target in (store.TRADES_PATH, store.backup_path(store.TRADES_PATH)):
        # 文件名由落盘用的函数现造，不写死：命名规则改了，这里才跟着变。
        made = Path(store._write_beside(tmp_path / target.name, b""))
        rel = f"{target.parent.as_posix()}/{made.name}"
        proc = _git("check-ignore", rel)
        assert proc.returncode == 0, f"{rel} 没有被忽略：它是一整本真实交易记录"


def test_what_writing_the_seen_record_leaves_behind_is_ignored_too(tmp_path, monkeypatch):
    names = []
    with monkeypatch.context() as patch:
        patch.setattr(stop_seen.os, "replace", lambda made, _target: names.append(Path(made).name))
        stop_seen.remember("000333", {}, tmp_path / stop_seen.SEEN_PATH.name)
    names += [left.name for left in tmp_path.iterdir()]
    assert len(names) == 2, f"应该是一个临时文件加一个锁文件：{names}"
    for name in names:
        rel = f"{stop_seen.SEEN_PATH.parent.as_posix()}/{name}"
        assert _git("check-ignore", rel).returncode == 0, f"{rel} 没有被忽略：里面是持有哪些股票、止损价填了多少"


def test_the_journal_directory_itself_is_not_ignored():
    proc = _git("check-ignore", "journal/")
    assert proc.returncode != 0, "journal/ 整个目录被忽略了：只该忽略里面那几个文件"


def test_settings_yaml_is_still_tracked():
    proc = _git("ls-files", "--error-unmatch", "config/settings.yaml")
    assert proc.returncode == 0, \
        "config/settings.yaml 不在版本控制里了：它是项目配置，也是两个测试的 fixture"

    proc = _git("check-ignore", "config/settings.yaml")
    assert proc.returncode != 0, "config/settings.yaml 被 .gitignore 掉了"


def test_the_ignore_rules_name_the_files_not_the_whole_config_dir():
    proc = _git("check-ignore", "config/")
    assert proc.returncode != 0, "config/ 整个目录被忽略了"


def test_the_code_and_the_ignore_rules_talk_about_the_same_paths():
    assert str(store.TRADES_PATH) == "journal/trades.csv"
    assert str(store.backup_path(store.TRADES_PATH)) == "journal/trades.csv.bak"
    assert str(stop_seen.SEEN_PATH) == "journal/stop_seen.json"
    assert str(config.local_universe_path(Path("config/settings.yaml"))) \
        == "config/universe.local.yaml"

    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for rel in USER_DATA:
        assert rel in ignored, f".gitignore 里没有 {rel} 这一行（现在靠什么规则命中？）"
