import importlib.util
import os
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "run_watch", Path(__file__).resolve().parent.parent / "scripts" / "run_watch.py")
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)


@pytest.fixture
def started(monkeypatch, tmp_path):
    """不真的起盯盘程序，也不真的去拦睡眠：只记下脚本想做什么。"""
    seen = {"awake": [], "run": []}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(script.subprocess, "Popen", lambda cmd: seen["awake"].append(cmd))

    def run(root, echo):
        seen["run"].append((root, Path.cwd(), echo))
        return 0

    monkeypatch.setattr(script.loop, "run", run)
    return seen


def _main(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["run_watch.py", *args])
    return script.main()


def test_it_runs_the_watch_from_the_project_folder_and_keeps_the_machine_awake(started, monkeypatch):
    assert _main(monkeypatch) == 0
    [(root, cwd, echo)] = started["run"]
    assert root == script.ROOT and cwd == script.ROOT.resolve() and echo is script.say
    assert started["awake"] == [["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]]


def test_may_sleep_leaves_the_machine_alone(started, monkeypatch):
    assert _main(monkeypatch, "--may-sleep") == 0
    assert started["awake"] == [] and len(started["run"]) == 1


def test_a_machine_without_the_command_is_told_and_the_watch_still_starts(started, monkeypatch, capsys):
    def missing(cmd):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(script.subprocess, "Popen", missing)
    assert _main(monkeypatch) == 0
    assert "拦不住自动睡眠" in capsys.readouterr().out and len(started["run"]) == 1


def test_ctrl_c_stops_quietly(started, monkeypatch, capsys):
    def interrupted(root, echo):
        raise KeyboardInterrupt

    monkeypatch.setattr(script.loop, "run", interrupted)
    assert _main(monkeypatch, "--may-sleep") == 130
    assert capsys.readouterr().out.strip() == "停了。"


@pytest.mark.parametrize("args", [["--help"], ["--may"], ["now"]])
def test_asking_for_help_or_mistyping_an_option_does_not_start_anything(started, monkeypatch, args):
    with pytest.raises(SystemExit):
        _main(monkeypatch, *args)
    assert started["run"] == [] and started["awake"] == []
