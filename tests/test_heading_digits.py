import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from quant.report import fmt
from tests.conftest import PAGE_URL_PATHS, copy_app, goto_page
from tests.test_dashboard_backtest_compare import NEW, OLD, _open, _saved, _select
from tests.test_dashboard_console import _console, _finished_scan
from tests.test_dashboard_journal import _buy, _journal, _root, _sell
from tests.test_theme import _css_rule_pairs, _css_rules, theme

SERIF_RULES = {".qd-title", ".qd-section", ".qd-quote-name", ".qd-task-title", ".qd-strip-title"}
# .qd-quote-name 不在里面：它放的是股票名，名称表里查不到时会退成六位代码。
SERIF_HEAD = re.compile(r'class="(qd-(?:title|section|task-title|strip-title))">([^<]*)')


def _rem(rule: str, prop: str) -> float:
    found = re.search(rf"\b{prop}: ([\d.]+)rem;", rule)
    assert found, f"规则里没有写 {prop}: {rule}"
    return float(found.group(1))


def _bodies(at: AppTest) -> list[str]:
    return [b for e in at.get("html") if not (b := e.proto.body).lstrip().startswith("<style>")]


def _serif_heads(at: AppTest) -> list[tuple[str, str]]:
    return [found for body in _bodies(at) for found in SERIF_HEAD.findall(body)]


def _with_data(tmp_path: Path) -> Path:
    root = _root(tmp_path)
    for name in (OLD, NEW):
        _saved(root, name)
    _journal(root, _buy(), _sell())
    return root


def _page(root: Path, page: str) -> AppTest:
    at = goto_page(AppTest.from_file(str(copy_app(root)), default_timeout=30).run(), page)
    assert not at.exception, at.exception
    return at


def test_a_section_note_follows_the_title_and_comes_before_the_dot_and_the_pill():
    p = theme.pill("状态算到 2026-12-25", "idle")
    html = theme.section("当前信号池", p, note="8 只", help="怎么读这张表。", help_wide=True)
    assert html == ('<div class="qd-section">当前信号池<span class="qd-section-note">8 只</span>'
                    + theme.help_dot("怎么读这张表。", wide=True)
                    + f'<span class="qd-section-pill">{p}</span></div>')


def test_a_section_without_a_note_has_no_empty_span_for_it():
    assert theme.section("交易明细", note="") == theme.section("交易明细") == '<div class="qd-section">交易明细</div>'
    assert "qd-section-note" not in theme.section("交易明细", theme.pill("空闲", "idle"), help="说明")


def test_a_section_note_is_escaped():
    html = theme.section("回测", note='<b>x</b>" onmouseover="1')
    assert "<b>" not in html and 'onmouseover="1' not in html
    assert '<span class="qd-section-note">&lt;b&gt;x&lt;/b&gt;&quot; onmouseover=&quot;1</span>' in html


def test_the_note_is_set_in_the_body_font_so_its_digits_are_the_same_as_everywhere_else():
    assert [h for h, _ in _css_rule_pairs()].count(".qd-section-note") == 1
    rules = _css_rules()
    note, title = rules[".qd-section-note"], rules[".qd-section"]
    assert "font-family: var(--qd-sans)" in note, "不写就继承标题的宋体，数字又不是等宽的了"
    assert "font-weight: 400" in note and "color: var(--qd-muted)" in note
    assert "white-space: nowrap" in note, "日期和时间之间有空格，不能从那里折成两行"
    assert _rem(note, "margin-left") > 0, "灰字紧跟在标题后面，中间不留空就连成一串了"
    assert _rem(note, "font-size") < _rem(title, "font-size")
    assert _rem(note, "line-height") < _rem(title, "line-height"), \
        "灰字要有自己的行高：继承标题的行高，带灰字的那一行会比别的节标题高出一两个像素"


def test_only_these_rules_are_set_in_the_serif():
    serif = {head for head, body in _css_rule_pairs() if "var(--qd-serif)" in body}
    assert serif == SERIF_RULES, "新加了用宋体的样式：里面要是会出现数字，照 section 的 note 那样把数字放到正文字体里"


def test_the_digit_font_stays_out_of_the_serif_stack():
    # 它连 - . / : 也管：加进宋体栈的话，股票名里的连字符（寒武纪-U 这类）会变成一根等宽的粗横线。
    assert "TAPE Digits" not in theme.SERIF


def test_a_card_title_is_one_step_smaller_than_the_section_title_above_it():
    rules = _css_rules()
    card, section = rules[".qd-task-title"], rules[".qd-section"]
    assert _rem(card, "font-size") < _rem(section, "font-size"), \
        "卡片标题是粗体，和节标题一样大的话，反而比它上面的节标题显眼"
    assert _rem(card, "line-height") < _rem(section, "line-height")
    assert _rem(card, "font-size") == _rem(rules[".qd-strip-title"], "font-size"), \
        "同一个任务，在控制台是卡片标题，在别的页是任务条的标题，两处要一样大"


def test_no_section_title_is_put_inside_a_card_where_it_would_outrank_the_card_title(tmp_path):
    _finished_scan(tmp_path)
    at = _console(tmp_path)
    assert not at.exception, at.exception
    assert [b for b in _bodies(at) if 'class="qd-list-head"><span>本次扫描结果' in b], "扫描结果没画出来，下一条断言是空的"
    assert [text for cls, text in _serif_heads(at) if cls == "qd-section"] == ["每日流水线", "研究工具"], \
        "卡片标题比节标题小一档，卡片里再放节标题，就比卡片自己的标题还大"


def test_run_time_is_the_other_half_of_the_run_label():
    assert fmt.run_time("ma_cross_20260817_121152") == "2026-08-17 12:11"
    assert fmt.run_time("我改过名的目录") == "", "目录名里没有时间，就没有可写的"
    for name in ("ma_cross_20260817_121152", "turtle_20260817_121152"):
        assert f"{fmt.run_strategy(name)} {fmt.run_time(name)}" == fmt.run_label(name)


def test_the_report_heading_is_the_strategy_alone_with_the_time_beside_it(tmp_path):
    at = _open(_with_data(tmp_path))
    [head] = [b for b in _bodies(at) if f'class="qd-section">{fmt.run_strategy(NEW)}' in b]
    assert head == (f'<div class="qd-section">{fmt.run_strategy(NEW)}'
                    f'<span class="qd-section-note">{fmt.run_time(NEW)}</span></div>')
    assert fmt.run_time(NEW) == "2026-09-03 10:00"
    listed = at.get("dataframe")[0].value.iloc[0]
    assert (listed["策略"], listed["跑的时间"]) == (fmt.run_strategy(NEW), fmt.run_time(NEW)), "清单里照旧是两列"


def test_a_run_whose_folder_has_no_time_in_its_name_gets_a_heading_without_a_note(tmp_path):
    root = _root(tmp_path)
    _saved(root, "我改过名的目录")
    at = _open(root)
    assert '<div class="qd-section">我改过名的目录</div>' in _bodies(at)


def test_the_pool_heading_keeps_its_count_beside_the_title(tmp_path):
    at = _page(_root(tmp_path), "信号池")
    [head] = [b for b in _bodies(at) if 'class="qd-section">当前信号池' in b]
    assert re.match(r'<div class="qd-section">当前信号池<span class="qd-section-note">\d+ 只</span>'
                    r'<span class="qd-help-dot', head), head


def test_the_journal_heading_keeps_its_count_beside_the_title(tmp_path):
    at = _page(_with_data(tmp_path), "记账")
    [head] = [b for b in _bodies(at) if 'class="qd-section">历史记录' in b]
    assert head.startswith('<div class="qd-section">历史记录<span class="qd-section-note">共 2 条</span>'
                           '<span class="qd-help-dot'), head


@pytest.mark.parametrize("fill", [_with_data, _root], ids=["有数据", "刚装好"])
@pytest.mark.parametrize("page", list(PAGE_URL_PATHS))
def test_no_serif_heading_on_any_page_carries_a_digit(tmp_path, page, fill):
    heads = _serif_heads(_page(fill(tmp_path), page))
    assert "qd-title" in [cls for cls, _ in heads], heads
    assert not [text for _, text in heads if re.search(r"\d", text)], \
        f"宋体标题里有数字，和别处的数字不是一种字体；会变的数写进 section 的 note：{heads}"


def test_the_compare_view_has_no_digit_in_its_serif_headings_either(tmp_path):
    at = _select(_open(_with_data(tmp_path)), rows=[0, 1])
    heads = _serif_heads(at)
    assert ("qd-section", "两次并排比") in heads, heads
    assert not [text for _, text in heads if re.search(r"\d", text)], heads
