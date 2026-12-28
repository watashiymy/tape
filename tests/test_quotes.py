import ast
import importlib.util
import re
from pathlib import Path

import pytest

from quant.report import charts

ROOT = Path(__file__).resolve().parent.parent

_SPEC = importlib.util.spec_from_file_location("qd_theme_quotes", ROOT / "app" / "theme.py")
theme = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(theme)

# 引号在这个文件里一律写成转义：整批换引号时只换字面的字符，写成字面的话两种写法就只剩一种在测。
CORNER = ("\u300c", "\u300d")
CURLY = ("\u201c", "\u201d")
CURLY_SINGLE = ("\u2018", "\u2019")
CORNERS = "\u300c\u300d\u300e\u300f"

either_quote = pytest.mark.parametrize("opening, closing", [CORNER, CURLY, CURLY_SINGLE])


@either_quote
def test_a_line_break_after_a_closing_quote_adds_no_space(opening, closing):
    tip = theme.help_dot(f"点右上角的{opening}更新{closing}\n就有了")
    assert f"<p>点右上角的{opening}更新{closing}就有了</p>" in tip, tip
    bold = theme.help_dot(f"点**{opening}更新{closing}**\n就有了")
    assert f"<p>点<b>{opening}更新{closing}</b>就有了</p>" in bold, bold


@either_quote
def test_a_line_break_before_an_opening_quote_adds_no_space(opening, closing):
    tip = theme.help_dot(f"结果在\n{opening}信号{closing}页")
    assert f"<p>结果在{opening}信号{closing}页</p>" in tip, tip
    two = theme.help_dot(f"看{opening}价格日期{closing}\n{opening}最新价{closing}两列")
    assert f"<p>看{opening}价格日期{closing}{opening}最新价{closing}两列</p>" in two, two
    item = theme.help_dot(f"- 结果在\n  {opening}信号{closing}页")
    assert f"<li>结果在{opening}信号{closing}页</li>" in item, item


@either_quote
def test_a_quote_next_to_a_latin_word_keeps_the_space(opening, closing):
    before = theme.help_dot(f"看 ATR\n{opening}止损{closing}")
    assert f"<p>看 ATR {opening}止损{closing}</p>" in before, before
    after = theme.help_dot(f"{opening}止损{closing}\nATR 倍数")
    assert f"<p>{opening}止损{closing} ATR 倍数</p>" in after, after


def test_chart_margins_count_a_curly_quote_as_a_narrow_character():
    # 图里用的是等宽字体，弯引号在里面只占 0.6 个字宽；直角引号等宽字体里没有，落到中文字体上占一个字宽。
    assert charts._text_px(f"{CURLY[0]}其他{CURLY[1]}") == pytest.approx(12 * (2 + 2 * 0.6))
    assert charts._text_px(f"{CORNER[0]}其他{CORNER[1]}") == pytest.approx(12 * 4)


_FOLDERS = ("app", "src", "scripts", "tests")
_FILES = ("README.md", "docs/reference.md", "docs/custom-strategy.md", "pyproject.toml",
          ".streamlit/config.toml", "config/settings.yaml")
# 录下来的旧日志和外部回包、第三方的发行文件，不是我们的文案。
_NOT_OURS = ("tests/fixtures/", "app/static/", "app/kline_component/lightweight-charts")


def _our_text() -> dict[str, str]:
    paths = [ROOT / name for name in _FILES]
    for folder in _FOLDERS:
        paths += [p for p in (ROOT / folder).rglob("*") if p.suffix in (".py", ".js", ".html", ".md")]
    found = {}
    for path in paths:
        name = path.relative_to(ROOT).as_posix()
        if not name.startswith(_NOT_OURS):
            found[name] = path.read_text(encoding="utf-8")
    return found


def test_corner_and_curly_quotes_are_not_mixed():
    text = _our_text()
    assert len(text) > 200 and "app/guide.py" in text, "没扫到文件，下面的断言就是空跑"
    if any(ch in text["app/guide.py"] for ch in CORNERS):
        return
    left = {name: n for name, body in text.items() if (n := sum(body.count(ch) for ch in CORNERS))}
    assert left == {}, f"帮助中心已经用弯引号了，这些文件里还有直角引号：{left}"


_HAN = r"[\u3400-\u9fff\u3000-\u303f\uff00-\uffef]"
_STRAIGHT_AS_CHINESE = re.compile(rf'(?<={_HAN})"[^"]*{_HAN}[^"]*"|"[^"]*{_HAN}[^"]*"(?={_HAN})')


@pytest.mark.parametrize("sentence, caught", [
    ('涨跌幅只告诉你"今天涨了"，', True),
    ('**"前 N 日"窗口自己挪一天**', True),
    ('而"止损后要等\n基础信号重新出现"对一年期动量', True),
    ('[{"name": "等权买入持有"}]', False),
    ('<span title="该文件产生于记录范围之前">', False),
    ('会变成字符串 "nan"。', False),
])
def test_a_straight_quote_inside_a_chinese_sentence_is_told_from_one_in_code(sentence, caught):
    assert bool(_STRAIGHT_AS_CHINESE.search(sentence)) is caught


def _said(source: str) -> list[str]:
    return [n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _prose(markdown: str) -> str:
    kept, fenced = [], False
    for line in markdown.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            kept.append(re.sub(r"`[^`\n]*`", "", line))
    return "\n".join(kept)


def test_straight_quotes_are_not_used_as_chinese_quotes():
    found = {}
    for name, body in _our_text().items():
        if name.endswith(".md"):
            texts = [_prose(body)]
        elif name.endswith(".py") and not name.startswith("tests/"):
            texts = _said(body)
        else:
            continue
        if hits := [m.group(0) for text in texts for m in _STRAIGHT_AS_CHINESE.finditer(text)]:
            found[name] = hits
    assert found == {}, f"中文句子里的引号写弯引号，这些地方用了英文直引号：{found}"
