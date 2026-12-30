import ast
import importlib.util
import os
import sys
from pathlib import Path

import pytest

# 自己算 ROOT，不用脚本里的那个：脚本的 ROOT 要是错了，拿它来比就测不出来。
ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "run_dashboard.py"

_SPEC = importlib.util.spec_from_file_location("run_dashboard", SCRIPT)
run_dashboard = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(run_dashboard)


def test_argv_is_the_streamlit_command_with_loopback_pinned():
    assert run_dashboard.build_argv() == [
        "streamlit", "run", str(ROOT / "app" / "dashboard.py"), "--server.address", "127.0.0.1"]


def test_extra_options_are_appended_after_the_address():
    argv = run_dashboard.build_argv(["--server.port", "8502"])
    assert argv[:5] == run_dashboard.build_argv()
    assert argv[5:] == ["--server.port", "8502"]


def test_the_dashboard_path_exists():
    assert run_dashboard.DASHBOARD == ROOT / "app" / "dashboard.py"
    assert run_dashboard.DASHBOARD.is_file()


def _capture_streamlit_main(monkeypatch) -> dict:
    import streamlit.web.cli as cli
    seen: dict = {}

    def fake_main():
        seen["cwd"] = Path(os.getcwd())
        seen["argv"] = list(sys.argv)
        return 0

    monkeypatch.setattr(cli, "main", fake_main)
    return seen


def test_main_pins_cwd_to_the_repo_root_then_hands_over_to_streamlit(tmp_path, monkeypatch):
    seen = _capture_streamlit_main(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["run_dashboard.py"])
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        run_dashboard.main(["--server.port", "8502"])
    assert e.value.code == 0
    assert seen["cwd"] == ROOT
    assert seen["argv"] == run_dashboard.build_argv(["--server.port", "8502"])


def test_main_without_explicit_argv_forwards_the_command_line(monkeypatch):
    seen = _capture_streamlit_main(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["run_dashboard.py", "--server.headless", "true"])
    with pytest.raises(SystemExit):
        run_dashboard.main()
    assert seen["argv"] == run_dashboard.build_argv(["--server.headless", "true"])


def test_main_starts_the_watch_keeper_for_this_project_before_the_panel(monkeypatch):
    import streamlit.web.cli as cli
    from quant.watch import keeper
    order = []
    monkeypatch.setattr(keeper, "keep", lambda root: order.append(("keep", root)))
    monkeypatch.setattr(cli, "main", lambda: order.append(("panel",)) or 0)
    with pytest.raises(SystemExit):
        run_dashboard.main([])
    assert order == [("keep", ROOT), ("panel",)]


def test_a_keeper_that_cannot_start_does_not_keep_the_panel_from_starting(monkeypatch, capsys):
    from quant.watch import keeper

    def broken(root):
        raise RuntimeError("boom")

    monkeypatch.setattr(keeper, "keep", broken)
    seen = _capture_streamlit_main(monkeypatch)
    with pytest.raises(SystemExit) as e:
        run_dashboard.main([])
    assert e.value.code == 0 and seen["argv"] == run_dashboard.build_argv()
    assert "RuntimeError: boom" in capsys.readouterr().err


def test_streamlit_is_not_imported_at_module_top_level():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    offenders = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            offenders += [a.name for a in node.names if a.name.split(".")[0] == "streamlit"]
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "streamlit":
            offenders.append(node.module)
    assert not offenders, offenders
