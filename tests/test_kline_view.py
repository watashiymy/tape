import importlib.util
import json
import sys
from pathlib import Path

from quant.data.pipeline import prepare_bars
from quant.report import kline
from tests.conftest import make_bars

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "app" / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


kline_view = _load("qd_kline_view", "kline_view.py")
HOST = kline_view.COMPONENT_DIR
INDEX = (HOST / "index.html").read_text(encoding="utf-8")
DRAW = (HOST / "kline.js").read_text(encoding="utf-8")


def test_the_chart_library_comes_with_its_licence():
    library = (HOST / kline.LIBRARY).read_text(encoding="utf-8")
    assert len(library) > 100_000 and "Lightweight Charts" in library[:400]
    assert "Apache License" in (HOST / "LICENSE").read_text(encoding="utf-8")
    assert "TradingView" in (HOST / "NOTICE").read_text(encoding="utf-8")


def test_the_attribution_logo_stays_on():
    assert "attributionLogo: true" in DRAW


def test_the_host_page_loads_nothing_from_the_network():
    assert "http" not in INDEX and "http" not in DRAW
    for name in (kline.LIBRARY, "kline.js"):
        assert f'<script src="{name}"></script>' in INDEX and (HOST / name).is_file(), name


def test_the_host_page_speaks_the_minimal_component_protocol():
    for token in ("streamlit:componentReady", "streamlit:render", "streamlit:setFrameHeight",
                  "isStreamlitMessage", "args.spec", "args.theme", "args.reserve"):
        assert token in DRAW, f"kline.js 缺 {token}"


def test_every_field_of_the_spec_is_drawn():
    bars = prepare_bars(make_bars([dict(date=f"2024-01-{d:02d}", open=10, high=11, low=9, close=10.5,
                                        volume=1e6, amount=1e7) for d in range(2, 8)]))[0]
    for name in kline.spec(bars, key="600519"):
        assert f"data.{name}" in DRAW, f"spec 里的 {name} 没人用"
    for name in kline.theme():
        assert f"look.{name}" in DRAW, f"theme 里的 {name} 没人用"


def test_render_hands_the_spec_and_the_colors_to_one_lasting_frame(monkeypatch):
    calls = []
    monkeypatch.setattr(kline_view, "_component", lambda: lambda **kw: calls.append(kw))
    kline_view.render({"t": []}, reserve=80)
    [kw] = calls
    json.dumps(kw)
    assert kw["spec"] == {"t": []} and kw["theme"] == kline.theme()
    assert kw["reserve"] == 80 and kw["key"] == "kline" and kw["default"] is None
