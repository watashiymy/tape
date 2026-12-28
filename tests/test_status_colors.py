import re
from pathlib import Path

import pytest

from quant.report import fmt, palette
from tests.test_theme import _contrast, _css_rule_pairs, _css_rules, theme

ROOT = Path(__file__).resolve().parent.parent
PILLS = ("running", "progress", "success", "failed", "idle", "stale")


def _colors(rule: str) -> dict[str, str]:
    return dict(re.findall(r"^\s*(color|background): (#[0-9A-Fa-f]{6});$", rule, re.M))


def test_every_kind_of_pill_has_exactly_one_rule():
    heads = [head for head, _ in _css_rule_pairs()]
    for kind in PILLS:
        assert heads.count(f".qd-pill-{kind}") == 1, kind


def test_no_pill_is_red_or_green():
    rules = {head: body for head, body in _css_rules().items() if head.startswith(".qd-pill")}
    assert {f".qd-pill-{kind}" for kind in PILLS} <= set(rules), sorted(rules)
    for head, body in rules.items():
        for banned in (palette.UP, palette.DOWN, "var(--qd-up)", "var(--qd-down)"):
            assert banned not in body, f"{head} 用了涨跌的颜色"


def test_success_looks_like_idle_and_failure_looks_like_old_data():
    rules = _css_rules()
    assert rules[".qd-pill-success"] == rules[".qd-pill-idle"]
    assert rules[".qd-pill-failed"] == rules[".qd-pill-stale"]
    assert _colors(rules[".qd-pill-idle"]) == {"color": palette.MUTED_ON_DIM, "background": palette.MUTED_DIM}
    assert _colors(rules[".qd-pill-stale"]) == {"color": palette.WARN}, "黄字黄框，不垫底色"


@pytest.mark.parametrize("kind", [k for k in PILLS if k != "progress"])
def test_the_words_on_every_pill_are_readable(kind):
    said = _colors(_css_rules()[f".qd-pill-{kind}"])
    # 没有自己的底色的，字是压在页面上的。
    assert _contrast(said["color"], said.get("background", palette.BACKGROUND)) >= 4.5, said


def test_the_progress_line_rides_on_the_running_pill_and_brings_no_color_of_its_own():
    assert _colors(_css_rules()[".qd-pill-progress"]) == {}
    assert 'class="qd-pill qd-pill-running qd-pill-progress"' in theme.progress_pill("扫描 60%", 0.6)


def test_plain_gray_is_too_faint_on_a_gray_pill_and_the_lighter_one_is_still_a_gray():
    assert _contrast(palette.NEUTRAL, palette.MUTED_DIM) < 4.5 <= _contrast(palette.MUTED_ON_DIM, palette.MUTED_DIM)
    assert _contrast(palette.MUTED_ON_DIM, palette.TEXT) >= 2, "再亮就和正文分不开了"


def test_weight_bars_are_gray_like_the_volume_bars_in_the_scan_table():
    fill = _css_rules()[".qd-weights-fill"]
    assert "background: var(--qd-muted);" in fill, fill
    assert f"--qd-muted: {palette.NEUTRAL};" in theme.CSS
    assert fmt.scan_column_config()["amount_ratio_20d"]["type_config"]["color"] == palette.NEUTRAL


def test_pages_never_paint_words_red_or_green_or_show_a_green_box():
    sources = sorted((ROOT / "app").glob("*.py")) + sorted((ROOT / "src" / "quant").rglob("*.py"))
    assert len(sources) > 60, len(sources)
    for path in sources:
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(ROOT)
        assert not re.search(r":(red|green)(-background|-badge)?\[", text), f"{where} 用 Markdown 给文字上了红或绿"
        assert not re.search(r"""\bcolor=["'](red|green)["']""", text), f"{where} 里有红或绿的内置徽标"
        assert not re.search(r"\bst\.success\(", text), f"{where} 用了绿色的成功提示框"
