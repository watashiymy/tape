import sys
from datetime import date, datetime
from pathlib import Path

import pytest

from quant.runner import progress
from quant.runner.jobs import JOBS, Job, build_argv, parse_argv
from quant.strategy import REGISTRY

ROOT = Path(__file__).resolve().parent.parent


def test_four_jobs_only():
    assert set(JOBS) == {"market_scan", "daily_signal", "backtest", "market_breadth"}
    assert all(isinstance(j, Job) and j.label for j in JOBS.values())


def test_scripts_exist_and_parsers_bound():
    assert JOBS["market_scan"].parser is progress.parse_market_scan
    assert JOBS["daily_signal"].parser is progress.parse_daily_signal
    assert JOBS["backtest"].parser is progress.parse_backtest
    assert JOBS["market_breadth"].parser is progress.parse_market_breadth
    for job in JOBS.values():
        assert Path(job.script).is_file(), job.script


def test_argv_is_a_list_of_str_with_venv_python():
    argv = build_argv("market_scan", {})
    assert argv[0] == sys.executable
    assert Path(argv[2]) == ROOT / "scripts" / "run_market_scan.py"
    assert all(isinstance(a, str) for a in argv)


def test_python_runs_unbuffered():
    for name in JOBS:
        assert build_argv(name)[1] == "-u"


def test_no_params_means_bare_command():
    assert build_argv("daily_signal", {}) == build_argv("daily_signal")
    assert len(build_argv("daily_signal")) == 3


def test_unknown_job_rejected():
    with pytest.raises(ValueError):
        build_argv("rm", {})


def test_config_never_exposed():
    for name in JOBS:
        assert "--config" not in build_argv(name, {})
        assert all(p.flag != "--config" for p in JOBS[name].params)
    for bad in ["/etc/passwd", "config/settings.yaml"]:
        with pytest.raises(ValueError):
            build_argv("market_scan", {"config": bad})


def test_unknown_param_rejected():
    with pytest.raises(ValueError):
        build_argv("market_scan", {"strategy": "ma_cross"})
    with pytest.raises(ValueError):
        build_argv("daily_signal", {"limit": 10})


def test_limit_ok():
    assert build_argv("market_scan", {"limit": 30})[-2:] == ["--limit", "30"]
    assert build_argv("market_scan", {"limit": 10000})[-1] == "10000"


def test_limit_omitted_when_none():
    assert "--limit" not in build_argv("market_scan", {"limit": None})


def test_trial_limit_is_a_legal_limit_and_actually_small():
    from quant.runner.jobs import LIMIT_MAX, TRIAL_LIMIT

    assert build_argv("market_scan", {"limit": TRIAL_LIMIT})[-2:] == ["--limit", str(TRIAL_LIMIT)]
    assert 1 <= TRIAL_LIMIT <= 500 < LIMIT_MAX


# bool 是 int 的子类，不单独挡的话 True 会变成 --limit 1。
@pytest.mark.parametrize("bad", [0, -1, 10001, 99999, 3.5, True, False,
                                 "30", "30; rm -rf /", "", "1e3", [30]])
def test_limit_rejected(bad):
    with pytest.raises(ValueError):
        build_argv("market_scan", {"limit": bad})


def test_date_ok_as_str_and_as_date_object():
    assert build_argv("market_scan", {"date": "2026-08-24"})[-2:] == ["--date", "2026-08-24"]
    assert build_argv("market_scan", {"date": date(2026, 8, 24)})[-1] == "2026-08-24"


def test_date_accepts_datetime_by_taking_its_date_part():
    assert build_argv("market_scan", {"date": datetime(2026, 8, 24, 15, 30)})[-1] == "2026-08-24"


def test_date_omitted_when_none():
    assert "--date" not in build_argv("market_scan", {"date": None})


@pytest.mark.parametrize("bad", [
    "2026-01-01; rm -rf /",
    "2026-01-01 && cat /etc/passwd",
    "$(date)",
    "--config=/etc/passwd",
    "2026-13-45",
    "2026-02-30",
    "20260824",
    "2026-8-24",
    " 2026-08-24",
    "2026-08-24\n--config=/etc/passwd",
    20260824,
])
def test_date_rejected(bad):
    with pytest.raises(ValueError):
        build_argv("market_scan", {"date": bad})


def test_strategy_must_come_from_registry():
    for name in REGISTRY:
        assert build_argv("backtest", {"strategy": name})[-2:] == ["--strategy", name]
    spec = next(p for p in JOBS["backtest"].params if p.flag == "--strategy")
    assert set(spec.choices) == set(REGISTRY)


@pytest.mark.parametrize("bad", ["ma_corss", "ma_cross; rm -rf /", "--config=/etc/passwd",
                                 "", "*", 1, ["ma_cross"]])
def test_strategy_rejected(bad):
    with pytest.raises(ValueError):
        build_argv("backtest", {"strategy": bad})


def test_strategy_omitted_when_none_means_all():
    assert "--strategy" not in build_argv("backtest", {"strategy": None})


def test_refresh_flag_takes_no_value():
    argv = build_argv("backtest", {"refresh": True})
    assert argv[-1] == "--refresh"
    assert "--refresh" not in build_argv("backtest", {"refresh": False})


@pytest.mark.parametrize("bad", ["true", "1", 1, "; rm -rf /"])
def test_refresh_rejected(bad):
    with pytest.raises(ValueError):
        build_argv("backtest", {"refresh": bad})


def test_combined_params():
    argv = build_argv("market_scan", {"limit": 30, "date": "2026-08-24"})
    assert argv[3:] == ["--limit", "30", "--date", "2026-08-24"]


def test_rejected_input_never_reaches_argv():
    for payload, params in [("rm -rf", {"date": "2026-01-01; rm -rf /"}),
                            ("passwd", {"config": "/etc/passwd"})]:
        with pytest.raises(ValueError) as e:
            build_argv("market_scan", params)
        assert payload not in " ".join(build_argv("market_scan", {}))
        assert str(e.value)


def test_parse_argv_round_trips_through_the_same_gate():
    for name, params in [("market_scan", {"limit": 30, "date": "2026-08-24"}),
                         ("market_scan", {}),
                         ("daily_signal", {}),
                         ("backtest", {"strategy": next(iter(REGISTRY)), "refresh": True})]:
        argv = build_argv(name, params)
        assert build_argv(name, parse_argv(name, argv)) == argv


def test_parse_argv_returns_typed_params():
    assert parse_argv("market_scan", build_argv("market_scan", {"limit": 30})) == {"limit": 30}
    assert parse_argv("backtest", build_argv("backtest", {"refresh": True})) == {"refresh": True}


@pytest.mark.parametrize("argv", [
    [sys.executable, "-u", "-c", "print('pwned')"],
    [sys.executable, "-u", "/bin/sh", "-c", "rm -rf /"],
    ["/bin/sh", "-u", str(ROOT / "scripts" / "run_market_scan.py")],
    [sys.executable, str(ROOT / "scripts" / "run_market_scan.py")],
    [sys.executable, "-u", str(ROOT / "scripts" / "run_market_scan.py"),
     "--config", "/etc/passwd"],
    [sys.executable, "-u", str(ROOT / "scripts" / "run_market_scan.py"),
     "--limit", "30; rm -rf /"],
    [sys.executable, "-u", str(ROOT / "scripts" / "run_market_scan.py"),
     "--limit", "99999"],
    [sys.executable, "-u", str(ROOT / "scripts" / "run_market_scan.py"), "--limit"],
    [sys.executable, "-u", str(ROOT / "scripts" / "run_market_scan.py"),
     "--date", "2026-13-45"],
    [],
    None,
    5,
])
def test_parse_argv_rejects_tampered_argv(argv):
    with pytest.raises(ValueError):
        build_argv("market_scan", parse_argv("market_scan", argv))


def test_parse_argv_rejects_another_jobs_script():
    with pytest.raises(ValueError):
        parse_argv("market_scan", build_argv("backtest", {}))
