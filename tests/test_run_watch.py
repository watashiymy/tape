import importlib.util
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "run_watch", Path(__file__).resolve().parent.parent / "scripts" / "run_watch.py")
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)


@pytest.fixture
def started(monkeypatch, tmp_path):
    """不真的起盯盘程序，不真的去拦睡眠，也不往项目目录里记“今天停了”：只记下脚本想做什么。"""
    seen = {"awake": [], "run": [], "held": []}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(script.subprocess, "Popen", lambda cmd: seen["awake"].append(cmd))

    def run(root, echo, by_panel):
        seen["run"].append((root, Path.cwd(), echo, by_panel))
        return 0

    monkeypatch.setattr(script.loop, "run", run)
    monkeypatch.setattr(script.hold, "put", lambda root, now: seen["held"].append((root, now)))
    return seen


def _main(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["run_watch.py", *args])
    return script.main()


def test_it_runs_the_watch_from_the_project_folder_and_keeps_the_machine_awake(started, monkeypatch):
    assert _main(monkeypatch) == 0
    [(root, cwd, echo, by_panel)] = started["run"]
    assert root == script.ROOT and cwd == script.ROOT.resolve() and echo is script.say
    assert by_panel is False
    assert started["awake"] == [["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]]
    assert started["held"] == []


def test_started_by_the_panel_it_passes_that_on(started, monkeypatch):
    assert _main(monkeypatch, "--by-panel") == 0
    assert [by_panel for *_, by_panel in started["run"]] == [True]


def test_may_sleep_leaves_the_machine_alone(started, monkeypatch):
    assert _main(monkeypatch, "--may-sleep") == 0
    assert started["awake"] == [] and len(started["run"]) == 1


def test_a_machine_without_the_command_is_told_and_the_watch_still_starts(started, monkeypatch, capsys):
    def missing(cmd):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(script.subprocess, "Popen", missing)
    assert _main(monkeypatch) == 0
    assert "拦不住自动睡眠" in capsys.readouterr().out and len(started["run"]) == 1


def _interrupted(root, echo, by_panel):
    raise KeyboardInterrupt


def test_ctrl_c_stops_it_and_keeps_the_panel_from_starting_it_again_today(started, monkeypatch, capsys):
    when = datetime(2026, 12, 30, 10, 30)
    monkeypatch.setattr(script.watch, "now", lambda: when)
    monkeypatch.setattr(script.loop, "run", _interrupted)
    assert _main(monkeypatch, "--may-sleep") == 130
    assert capsys.readouterr().out.strip() == "停了。今天面板不会再自动启动它。"
    assert started["held"] == [(script.ROOT, when)]


def test_a_stop_that_cannot_be_noted_down_still_stops(started, monkeypatch, capsys):
    def broken(root, now):
        raise OSError("disk full")

    monkeypatch.setattr(script.loop, "run", _interrupted)
    monkeypatch.setattr(script.hold, "put", broken)
    assert _main(monkeypatch, "--may-sleep") == 130
    assert capsys.readouterr().out.strip() == "停了。今天面板不会再自动启动它。"


def test_the_stop_it_notes_down_is_the_one_the_watch_obeys(monkeypatch, tmp_path):
    when = datetime(2026, 12, 30, 10, 30)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(script, "ROOT", tmp_path)
    monkeypatch.setattr(script.subprocess, "Popen", lambda cmd: None)
    monkeypatch.setattr(script.watch, "now", lambda: when)
    monkeypatch.setattr(script.loop, "run", _interrupted)
    assert _main(monkeypatch) == 130
    assert script.hold.on(tmp_path, when.date())


@pytest.mark.parametrize("args", [["--help"], ["--may"], ["now"]])
def test_asking_for_help_or_mistyping_an_option_does_not_start_anything(started, monkeypatch, args):
    with pytest.raises(SystemExit):
        _main(monkeypatch, *args)
    assert started["run"] == [] and started["awake"] == [] and started["held"] == []
