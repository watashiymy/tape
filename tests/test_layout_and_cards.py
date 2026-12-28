import importlib.util
import math
import re
import sys
import unicodedata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = (ROOT / "app" / "dashboard.py").read_text(encoding="utf-8")


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "app" / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


theme = _load("qd_theme_layout", "theme.py")
guide = _load("qd_guide_layout", "guide.py")

_RULE = re.compile(r"^\s*([^{}@\n][^{}\n]*?)\s*\{([^}]*)\}", re.M)


def _rules() -> dict[str, str]:
    return {m.group(1).strip(): m.group(2) for m in _RULE.finditer(theme.CSS)}


def test_the_sidebar_is_set_narrower_than_the_frameworks_300():
    assert "initial_sidebar_state=theme.SIDEBAR_WIDTH" in DASHBOARD
    assert isinstance(theme.SIDEBAR_WIDTH, int) and 200 <= theme.SIDEBAR_WIDTH < 300


# 在页面上量出来的：侧栏 240 宽时，搜索框里能写字的地方是 122 像素，侧栏每宽 1 像素它也宽 1 像素。
# 字号 14 像素：汉字和全角标点一个 14，数字字体管着的半角符号一个 8.4。
def _hint_width(text: str) -> float:
    return sum(14 if unicodedata.east_asian_width(ch) in "WF" else 8.4 for ch in text)


def test_the_search_hint_is_not_cut_off_in_the_sidebar():
    room = theme.SIDEBAR_WIDTH - 118
    assert _hint_width(guide.SEARCH_PLACEHOLDER) <= room, guide.SEARCH_PLACEHOLDER
    assert _hint_width("代码、名称或拼音首字母") > room, "原来那句就是这样被裁掉的，这个算法要看得出来"


def test_card_row_wraps_the_cards_in_order():
    assert theme.card_row(["<i>甲</i>", "<i>乙</i>"]) == '<div class="qd-card-row"><i>甲</i><i>乙</i></div>'


def _columns(width: float) -> int:
    rule = _rules()[".qd-card-row"]
    found = re.search(r"grid-template-columns: repeat\(auto-fit, "
                      r"minmax\(clamp\((\d+)%, \((\d+)rem - 100%\) \* (\d+), (\d+)%\), 1fr\)\);", rule)
    assert found and "display: grid" in rule, rule
    low, edge, steep, high = map(int, found.groups())
    gap = 16 * float(re.search(r"column-gap: ([\d.]+)rem;", rule).group(1))
    track = max(width * low / 100, min((edge * 16 - width) * steep, width * high / 100))
    return math.floor((width + gap) / (track + gap))


@pytest.mark.parametrize("width, columns", [(564, 3), (720, 3), (895, 3), (896, 6), (976, 6),
                                            (1136, 6), (1616, 6), (2256, 6)])
def test_six_cards_take_one_row_when_wide_and_two_rows_of_three_when_narrow(width, columns):
    assert _columns(width) == columns


def test_the_card_row_is_not_a_query_container():
    assert "container-type" not in _rules()[".qd-card-row"], "那样“？”的提示框会被后面的内容盖住"


HIDDEN = ".qd-card .qd-help-dot, .qd-metric .qd-help-dot"


def test_dots_on_number_cards_stay_out_of_sight_until_asked_for():
    rules = _rules()
    assert rules[HIDDEN].split() == ["opacity:", "0;"]
    shown = [head for head, body in rules.items() if "qd-help-dot" in head and "opacity: 1" in body]
    assert len(shown) == 1, shown
    assert {part.strip() for part in shown[0].split(",")} == {
        ".qd-card:hover .qd-help-dot", ".qd-metric:hover .qd-help-dot",
        ".qd-card .qd-help-dot:focus-visible", ".qd-metric .qd-help-dot:focus-visible"}


def test_hidden_dots_can_still_be_reached_with_the_keyboard():
    for head, body in _rules().items():
        if "qd-help-dot" in head and "qd-help-tip" not in head:
            assert "display: none" not in body and "visibility" not in body, f"{head}：藏起来的圆点按 Tab 走不到"
    assert 'tabindex="0"' in theme.stat_card("涨停", "51", help="说明")


def test_dots_beside_headings_and_notices_are_not_hidden():
    for part in HIDDEN.split(","):
        assert part.split()[0] in (".qd-card", ".qd-metric")
    for html in (theme.section("标题", help="说明"), theme.page_head("页名", help="说明"),
                 theme.notice("一句话", help="说明"), theme.task_head("任务", help="说明")):
        assert "qd-help-dot" in html and 'class="qd-card' not in html and 'class="qd-metric' not in html


def test_the_chart_headers_tip_hangs_from_the_row_not_from_the_dot():
    rules = _rules()
    assert "position: relative" in rules[".qd-quote"]
    assert rules[".qd-quote .qd-help-dot"].split() == ["position:", "static;"]
    tip, end = rules[".qd-quote .qd-help-tip"], rules[".qd-quote .qd-help-end .qd-help-tip"]
    assert "top: 100%" in tip and "left: 0;" in tip
    assert "left: auto" in end and "right: 0;" in end
    head = theme.quote("某股甲", "600000", "10.00", "+1.00%", help="说明")
    assert "qd-help-dot" in head and "qd-help-end" not in head
    assert "qd-help-end" in theme.quote("某股甲", "600000", "10.00", "+1.00%", help="说明", help_align="end")


# 表头那一行左边是侧栏加页边距，右边到窗口减页边距；“信号”页的表头在右栏，右边也到那里。
# 所以提示框从行的哪一头展开，都要在这两条线之间放得下。
def test_the_chart_headers_tip_fits_between_the_sidebar_and_the_window_edge():
    def px(rule: str, prop: str) -> float:
        return 16 * float(re.search(rf"(?<!-){prop}: ([\d.]+)rem;", _rules()[rule]).group(1))

    margin, width = px('[data-testid="stMainBlockContainer"]', "padding-left"), px(".qd-quote .qd-help-tip", "width")
    assert theme.SIDEBAR_WIDTH + margin + width <= 1024 - margin
