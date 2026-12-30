import importlib.util
import re
import tomllib
from pathlib import Path

import pytest

from quant.report import fmt, palette

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / ".streamlit" / "config.toml"
DASHBOARD = ROOT / "app" / "dashboard.py"
THEME = ROOT / "app" / "theme.py"

_SPEC = importlib.util.spec_from_file_location("qd_theme", ROOT / "app" / "theme.py")
theme = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(theme)

HEX = re.compile(r"#[0-9A-Fa-f]{3,8}\b")
# 按行首解析：theme.CSS 里每条规则的选择器要单独占一行，换成别的排版，那条规则就不会被检查到。
SELECTOR = re.compile(r"^\s*([^{}@\n][^{}\n]*?)\s*\{", re.M)


def test_config_toml_exists_and_parses():
    assert CONFIG.exists(), "缺 .streamlit/config.toml：暗色主题不会生效"
    tomllib.loads(CONFIG.read_text(encoding="utf-8"))


def test_config_toml_has_the_four_design_colors():
    cfg = tomllib.loads(CONFIG.read_text(encoding="utf-8"))["theme"]
    assert cfg["base"] == "dark"
    assert cfg["primaryColor"] == "#C8963E"
    assert cfg["backgroundColor"] == "#12141A"
    assert cfg["secondaryBackgroundColor"] == "#1A1D26"
    assert cfg["textColor"] == "#E8E4DC"


def test_theme_constants_match_config_toml():
    cfg = tomllib.loads(CONFIG.read_text(encoding="utf-8"))["theme"]
    assert theme.PRIMARY == cfg["primaryColor"]
    assert theme.BACKGROUND == cfg["backgroundColor"]
    assert theme.SURFACE == cfg["secondaryBackgroundColor"]
    assert theme.TEXT == cfg["textColor"]


def _theme_cfg() -> dict:
    return tomllib.loads(CONFIG.read_text(encoding="utf-8"))["theme"]


def _hex_values(node) -> list[str]:
    if isinstance(node, dict):
        return [h for v in node.values() for h in _hex_values(v)]
    if isinstance(node, (list, tuple)):
        return [h for v in node for h in _hex_values(v)]
    return HEX.findall(node) if isinstance(node, str) else []


def _families(stack: str) -> list[str]:
    return [part.strip().strip("'\"") for part in stack.split(",")]


def test_every_color_in_config_toml_comes_from_the_palette():
    known = {v for k, v in vars(palette).items()
             if k.isupper() and isinstance(v, str) and HEX.fullmatch(v)}
    used = _hex_values(_theme_cfg())
    assert len(used) > 4, f"主题里只有基础四色，全局主题没配上: {used}"
    assert set(used) <= known, f"config.toml 里有色板之外的色值: {sorted(set(used) - known)}"


def test_config_toml_fonts_are_the_same_stacks_as_the_css():
    cfg = _theme_cfg()
    assert _families(cfg["font"]) == _families(theme.SANS)
    assert _families(cfg["headingFont"]) == _families(theme.SERIF)
    assert _families(cfg["codeFont"]) == _families(theme.MONO)


def test_config_toml_maps_the_builtin_colors_onto_the_palette():
    cfg = _theme_cfg()
    assert cfg["redColor"] == palette.UP
    assert cfg["greenColor"] == palette.DOWN
    assert cfg["orangeColor"] == palette.PRIMARY
    assert (cfg["yellowColor"], cfg["yellowBackgroundColor"]) == (palette.WARN, palette.WARN_DIM)
    assert cfg["blueColor"] == cfg["grayColor"] == palette.NEUTRAL
    assert cfg["grayTextColor"] == palette.NEUTRAL, "不写的话框架另算一个灰，页面上多出第四种字色"
    assert cfg["linkColor"] == palette.PRIMARY
    assert cfg["codeTextColor"] == palette.TEXT
    assert cfg["codeBackgroundColor"] == palette.SURFACE


def test_config_toml_borders_are_hairlines_and_corners_are_small():
    cfg = _theme_cfg()
    assert cfg["borderColor"] == palette.HAIRLINE
    assert cfg["dataframeBorderColor"] == palette.HAIRLINE
    assert cfg["dataframeHeaderBackgroundColor"] == palette.SURFACE
    assert cfg["showWidgetBorder"] is True
    assert cfg["baseRadius"] == cfg["buttonRadius"] == "0.25rem"


def test_pages_leave_little_room_above_and_below():
    cfg = _theme_cfg()
    assert 0 < float(cfg["paddingTop"].removesuffix("rem")) <= 1
    assert 1 <= float(cfg["paddingBottom"].removesuffix("rem")) <= 2, "留多了，一屏放得下的页面也会出滚动条"


def _contrast(a: str, b: str) -> float:
    def luminance(color: str) -> float:
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("background", ["BACKGROUND", "SURFACE", "SIDEBAR", "WARN_DIM"])
def test_the_warning_color_is_readable_on_every_dark_background(background):
    assert _contrast(palette.WARN, getattr(palette, background)) >= 4.5


@pytest.mark.parametrize("other", ["PRIMARY", "UP", "DOWN"])
def test_the_warning_color_differs_in_brightness_from_amber_red_and_green(other):
    # 红绿色弱的人分不出色相，只能靠明暗；琥珀和红、绿之间的比值都不到 1.8。
    assert _contrast(palette.WARN, getattr(palette, other)) >= 1.8


def test_every_theme_key_is_an_option_streamlit_actually_has():
    from streamlit import config as st_config

    known = set(st_config.get_config_options())

    def names(node: dict, prefix: str) -> list[str]:
        out = []
        for key, value in node.items():
            out += names(value, f"{prefix}.{key}") if isinstance(value, dict) else [f"{prefix}.{key}"]
        return out

    used = names(_theme_cfg(), "theme")
    assert len(used) > 20, used
    unknown = [n for n in used if n not in known]
    assert unknown == [], f"config.toml 里有 streamlit 不认识的主题项: {unknown}"


def test_config_toml_sidebar_is_one_step_darker_with_a_hairline():
    cfg = _theme_cfg()
    assert cfg["showSidebarBorder"] is True
    assert cfg["sidebar"]["backgroundColor"] == palette.SIDEBAR
    assert cfg["sidebar"]["borderColor"] == palette.HAIRLINE


def test_direction_colors_come_from_fmt_not_redefined():
    # 用 is 不用 ==：theme 里另抄一份同样的字面量，== 也会通过。
    assert theme.UP is fmt.UP
    assert theme.DOWN is fmt.DOWN


@pytest.mark.parametrize("name", [
    "PRIMARY", "BACKGROUND", "SURFACE", "TEXT", "HAIRLINE",
    "UP", "DOWN", "PRIMARY_DIM", "MUTED_DIM", "MUTED_ON_DIM", "WARN", "WARN_DIM",
])
def test_theme_colors_are_forwarded_from_the_shared_palette(name):
    assert getattr(theme, name) is getattr(palette, name)


def test_theme_muted_is_the_palette_neutral():
    assert theme.MUTED is palette.NEUTRAL


def test_theme_module_writes_no_hex_color_of_its_own():
    found = HEX.findall(THEME.read_text(encoding="utf-8"))
    assert found == [], f"theme.py 里有裸写色值: {found}"


def test_every_hex_in_css_comes_from_the_palette():
    used = set(HEX.findall(theme.CSS))
    known = {v for v in theme.PALETTE.values() if isinstance(v, str)}
    assert used <= known, f"CSS 里有色板之外的裸色值: {sorted(used - known)}"


def test_palette_is_not_empty_and_all_hex():
    assert theme.PALETTE, "色板不能是空的"
    for name, value in theme.PALETTE.items():
        assert HEX.fullmatch(value), f"{name} 不是十六进制色值: {value}"


def test_dashboard_has_no_hardcoded_hex_colors():
    found = HEX.findall(DASHBOARD.read_text(encoding="utf-8"))
    assert found == [], f"dashboard.py 里有裸写色值: {found}"


# 五处例外，都是框架不给选项的：提示条原来的位置正好盖住右上角的“更新”；主按钮上的字写死成白色，
# 压在琥珀色上看不清；页面两边的留白定成 5rem，窄窗口里内容只剩一半宽；页头的按钮比标题还高；
# 侧栏菜单的行挤在一起。
# 每一处只许改下面各自那条测试列出来的几项：框架哪天改了名字，最多是回到原样。
TOAST = ".stToastContainer"
BUTTON = '[data-testid^="stBaseButton-primary"]:enabled'
MAIN = '[data-testid="stMainBlockContainer"]'
HEAD_BUTTONS = ", ".join(f".st-key-{key} button" for key in (
    theme.UPDATE_START_KEY, theme.UPDATE_STOP_KEY, theme.WATCH_STOP_KEY, theme.WATCH_START_KEY))
NAV_LINK = f".st-key-{theme.NAV_KEY} a"


def test_css_only_targets_our_own_qd_classes():
    selectors = [s.strip() for group in SELECTOR.findall(theme.CSS)
                 for s in group.split(",")]
    assert selectors, "CSS 里一条规则都没解析出来（正则或 CSS 排版有问题）"
    keyed = (*HEAD_BUTTONS.split(", "), NAV_LINK)
    for sel in selectors:
        head = sel.split()[0]
        assert sel in keyed or head in (":root", TOAST, BUTTON, MAIN) or head.startswith(".qd-"), \
            f"选择器 {sel!r} 不是我们自己的 .qd-* 容器"


def test_messages_that_pop_up_are_only_moved_out_of_the_corner():
    rules = [body for head, body in _RULE.findall(theme.CSS) if TOAST in head]
    assert len(rules) == 1 and theme.CSS.count(TOAST) == 1, rules
    said = dict(line.strip().rstrip(";").split(": ") for line in rules[0].strip().splitlines())
    assert said == {"top": "0.25rem", "right": "auto", "left": "50%", "transform": "translateX(-50%)"}


def test_words_on_a_primary_button_are_dark_and_nothing_else_about_it_changes():
    rules = [body for head, body in _RULE.findall(theme.CSS) if head.strip() == BUTTON]
    assert len(rules) == 1 and theme.CSS.count("stBaseButton") == 1, rules
    said = dict(line.strip().rstrip(";").split(": ") for line in rules[0].strip().splitlines())
    assert list(said) == ["color"], said
    assert _contrast(said["color"], palette.PRIMARY) >= 4.5
    # 不带 :enabled 的话，点不了的按钮上那层发灰的字也会被盖成深色。
    assert BUTTON.endswith(":enabled")


def test_the_page_gutters_are_narrowed_and_nothing_else_about_the_page_changes():
    rules = [body for head, body in _RULE.findall(theme.CSS) if head.strip() == MAIN]
    assert len(rules) == 1 and theme.CSS.count("stMainBlockContainer") == 1, rules
    said = dict(line.strip().rstrip(";").split(": ") for line in rules[0].strip().splitlines())
    assert said == {"padding-left": "2rem", "padding-right": "2rem"}


def test_the_buttons_that_share_a_line_with_a_title_are_made_shorter_and_nothing_else():
    rules = [body for head, body in _RULE.findall(theme.CSS) if head.strip() == HEAD_BUTTONS]
    assert len(rules) == 1 and theme.CSS.count("st-key-") == 5, rules
    said = dict(line.strip().rstrip(";").split(": ") for line in rules[0].strip().splitlines())
    assert said == {"min-height": "2rem"}


def test_the_rows_of_the_sidebar_menu_get_their_height_and_gap_and_nothing_else():
    rules = [body for head, body in _RULE.findall(theme.CSS) if head.strip() == NAV_LINK]
    assert len(rules) == 1, rules
    said = dict(line.strip().rstrip(";").split(": ") for line in rules[0].strip().splitlines())
    assert said == {"min-height": "2rem", "margin-top": "0.25rem", "margin-bottom": "0.25rem"}


def test_the_pages_use_the_keys_the_stylesheet_finds_them_by():
    update_ui = (ROOT / "app" / "update_ui.py").read_text(encoding="utf-8")
    assert "key=theme.UPDATE_START_KEY" in update_ui and "key=theme.UPDATE_STOP_KEY" in update_ui
    assert "st.container(key=theme.NAV_KEY)" in DASHBOARD.read_text(encoding="utf-8")


def test_css_never_mentions_streamlit_internals():
    ours = theme.CSS.replace(BUTTON, "").replace(MAIN, "")
    for banned in ("st-emotion", "data-testid", "stMarkdown", "emotion-cache"):
        assert banned not in ours, f"CSS 里出现 Streamlit 内部标识 {banned}"


TYPE_SCALE = ("0.75rem", "0.8125rem", "0.875rem", "1rem", "1.125rem", "1.25rem", "1.5rem")


def _css_without_comments() -> str:
    return re.sub(r"/\*.*?\*/", "", theme.CSS, flags=re.S)


def test_font_sizes_come_from_seven_steps():
    sizes = re.findall(r"font-size: ([^;]+);", _css_without_comments())
    assert len(sizes) > 30, sizes
    # 卡片上的数值会跟着卡片变窄而缩小，封顶的那个字号也得在七档里。
    capped = [m.group(1) if (m := re.fullmatch(r"min\((\S+), \d+cqi\)", s)) else s for s in sizes]
    odd = sorted({s for s in capped if s not in TYPE_SCALE and s != "inherit"})
    assert odd == [], f"字号只用 12、13、14、16、18、20、24 像素这七档，多出来的: {odd}"


def test_line_heights_are_whole_steps_of_the_grid():
    heights = re.findall(r"line-height: ([^;]+);", _css_without_comments())
    assert len(heights) > 25, heights
    odd = sorted({h for h in heights if h not in ("1", "1.2")
                  and not (h.endswith("rem") and float(h.removesuffix("rem")) % 0.25 == 0)})
    assert odd == [], f"行高写成 0.25rem 的倍数，一行字的高度才落在 4 像素的格子上: {odd}"


def test_lengths_sit_on_the_four_pixel_grid():
    rest = "\n".join(line for line in _css_without_comments().splitlines() if "font-size:" not in line)
    rems = [abs(float(n)) for n in re.findall(r"(-?\d*\.?\d+)rem", rest)]
    assert len(rems) > 100, len(rems)
    assert sorted({r for r in rems if r * 8 % 1}) == [], "有长度不是 2 像素的倍数"
    nudges = {r for r in rems if r * 4 % 1}
    assert nudges <= {0.125, 0.375}, f"0.25rem 的倍数之外，只留微调用的这两个: {sorted(nudges)}"
    assert set(re.findall(r"(\d*\.?\d+)px", rest)) <= {"1", "2"}, "像素值只用来画 1、2 像素的线"
    assert not re.search(r"\d(?:em|pt)\b", rest), "长度一律用 rem"


def test_text_is_never_tracked_out_slanted_or_given_a_fourth_weight():
    for banned in ("letter-spacing", "italic", "uppercase"):
        assert banned not in theme.CSS, banned
    # 宋体只有常规和粗体两种，写 500、600 实际出来的还是这两种之一；苹方最粗到 600。
    assert set(re.findall(r"font-weight: (\d+);", theme.CSS)) == {"400", "500", "700"}


@pytest.mark.parametrize("name", ["TEXT", "NEUTRAL", "PRIMARY", "UP", "DOWN"])
def test_every_text_color_is_readable_on_the_page(name):
    assert _contrast(getattr(palette, name), palette.BACKGROUND) >= 4.5


def test_css_has_no_animation():
    for banned in ("@keyframes", "animation:", "transition:"):
        assert banned not in theme.CSS, f"CSS 里出现动画声明 {banned}"


def test_the_number_font_ships_with_the_app_and_nothing_comes_from_the_network():
    faces = _theme_cfg()["fontFaces"]
    assert tomllib.loads(CONFIG.read_text(encoding="utf-8"))["server"]["enableStaticServing"] is True
    for face in faces:
        # 网址里的 app/static/ 指主脚本旁边的 static 目录，正好和仓库里的路径一样。
        assert face["url"].startswith("app/static/")
        assert (ROOT / face["url"]).read_bytes()[:4] == b"wOF2", face
    assert "SIL OPEN FONT LICENSE" in (ROOT / "app/static/fonts/OFL.txt").read_text(encoding="utf-8")
    for outside in ("@import", "http:", "https:"):
        assert outside not in theme.CSS, f"样式里还在引用外面的东西: {outside}"


def test_the_number_font_covers_every_weight_and_the_digits_only_name():
    faces = _theme_cfg()["fontFaces"]
    digits = _families(theme.SANS)[0]
    got = {(f["family"], f["weight"]): f["url"].rsplit("-", 1)[1] for f in faces}
    assert got == {(family, weight): f"{name}.woff2" for family in ("IBM Plex Mono", digits)
                   for weight, name in ((400, "Regular"), (500, "Medium"), (600, "SemiBold"))}
    # 不限定范围的话，中文之外的字全会变成等宽体。范围是 0–9 加上数里的标点 % + , - . / :
    # 少了标点，表格里的数就是一半等宽、一半不等宽，和卡片上的大数字对不上。
    assert {f.get("unicodeRange") for f in faces if f["family"] == digits} == {"U+0025, U+002B-003A"}


@pytest.mark.parametrize("stack,first,generic", [
    ("SERIF", ["Songti SC"], "serif"),
    ("SANS", ["TAPE Digits", "PingFang SC"], "sans-serif"),
])
def test_cjk_stacks_lead_with_the_system_font(stack, first, generic):
    families = _families(getattr(theme, stack))
    assert families[:len(first)] == first, f"{stack} 里的汉字应该先用系统字体"
    assert families[-1] == generic, f"{stack} 必须以通用族 {generic} 收尾"


def test_mono_leads_with_the_bundled_family_and_keeps_a_system_fallback():
    assert theme.MONO.startswith('"IBM Plex Mono"'), "MONO 首选应是 IBM Plex Mono"
    assert "Menlo" in theme.MONO, "MONO 缺系统兜底 Menlo"
    assert theme.MONO.rstrip().endswith("monospace"), "MONO 必须以通用族收尾"


def test_mono_stack_is_forwarded_from_the_shared_palette():
    assert theme.MONO is palette.MONO


def test_css_uses_the_font_stacks():
    for stack in ("SERIF", "SANS", "MONO"):
        assert getattr(theme, stack) in theme.CSS, f"CSS 没用到 {stack} 字体栈"


def test_numbers_use_tabular_figures():
    assert "tabular-nums" in theme.CSS


def test_inject_is_the_single_entry_and_uses_st_html(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(theme.st, "html",
                        lambda body, **kwargs: calls.append(body))
    theme.inject()
    styles = [c for c in calls if c.startswith("<style>")]
    assert len(styles) == 1, f"样式应恰好注入一次: {len(styles)}"
    assert len(calls) == 1, f"inject 不该再发第二件东西（热键 JS 已删）: {len(calls)}"
    assert styles[0].endswith("</style>")
    assert theme.CSS in styles[0]


def test_dashboard_injects_the_theme():
    src = DASHBOARD.read_text(encoding="utf-8")
    assert "theme.inject()" in src, "dashboard.py 必须调用 theme.inject()"


def test_pill_wraps_text_in_the_two_classes():
    html = theme.pill("运行中", "running")
    assert 'class="qd-pill qd-pill-running"' in html
    assert ">运行中<" in html


def test_pill_escapes_its_text():
    html = theme.pill("<img src=x onerror=1>", "idle")
    assert "<img" not in html
    assert "&lt;img" in html


def test_pill_of_unknown_kind_falls_back_to_idle():
    assert "qd-pill-idle" in theme.pill("怪状态", "no-such-kind")


def test_pill_carries_an_optional_native_tooltip():
    html = theme.pill("范围未知", "idle", "该文件产生于记录范围之前")
    assert 'title="该文件产生于记录范围之前"' in html


def test_a_pill_without_a_tooltip_has_no_title_attribute():
    assert "title=" not in theme.pill("空闲", "idle")


def test_pill_escapes_its_tooltip():
    html = theme.pill("范围未知", "idle", '" onmouseover=alert(1) x="')
    assert 'title="&quot; onmouseover=alert(1) x=&quot;"' in html


@pytest.mark.parametrize("kind", ["running", "success", "failed", "idle"])
def test_every_pill_kind_has_a_css_rule(kind):
    assert f".qd-pill-{kind} {{" in theme.CSS


def test_the_mark_of_old_data_is_in_the_warning_color():
    rule = theme.CSS.split(".qd-pill-stale {")[1].split("}")[0]
    assert rule.count(palette.WARN) == 2, rule


def test_page_head_is_the_title_with_a_help_dot():
    dot = theme.help_dot("看历史检验结果", wide=True)
    assert theme.page_head("回测报告", help="看历史检验结果") == (
        f'<div class="qd-head"><span class="qd-title">回测报告{dot}</span></div>')


def test_head_status_is_a_pill_then_a_tip_that_opens_to_the_left():
    p = theme.pill("空闲", "idle")
    assert theme.head_status(p, help="说明") == (
        f'<div class="qd-head-status">{p}{theme.help_dot("说明", align="end", wide=True)}</div>')


def test_progress_pill_draws_the_ratio_as_a_line_under_the_words():
    html = theme.progress_pill("扫描 60%", 0.6)
    assert "qd-pill-running" in html and 'style="background-size: 60% 2px"' in html, html
    assert ">扫描 60%</span>" in html
    assert "style=" not in theme.progress_pill("信号跟踪", None), "没有总量的任务不画进度线"
    assert "&lt;b&gt;" in theme.progress_pill("<b>", None)


def test_page_head_has_no_always_visible_subtitle():
    html = theme.page_head("回测报告", help="看历史检验结果")
    assert "qd-sub" not in html and ".qd-sub" not in theme.CSS
    outside_tip = html.replace(theme.help_dot("看历史检验结果", wide=True), "")
    assert "看历史检验结果" not in outside_tip


def test_page_head_without_help_has_no_dot():
    assert theme.page_head("回测报告") == (
        '<div class="qd-head"><span class="qd-title">回测报告</span></div>')
    assert "qd-help-dot" not in theme.page_head("回测报告", help="  ")


def test_page_head_escapes_title_and_help():
    html = theme.page_head("<b>x</b>", help="<i>y</i>")
    assert "<b>" not in html and "<i>" not in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html and "&lt;i&gt;y&lt;/i&gt;" in html


def test_section_is_a_serif_hairline_heading():
    html = theme.section("交易明细")
    assert 'class="qd-section"' in html and ">交易明细<" in html
    assert "border-bottom" in theme.CSS.split(".qd-section {")[1].split("}")[0]


def test_section_escapes_its_title():
    assert "<script" not in theme.section("<script>x</script>")


def test_metric_puts_the_value_in_a_mono_class():
    html = theme.metric("总收益率", "+116.10%")
    assert 'class="qd-metric-label"' in html and "总收益率" in html
    assert 'class="qd-metric-value"' in html and "+116.10%" in html


def test_metric_color_is_applied_inline_when_given():
    html = theme.metric("总收益率", "+116.10%", fmt.UP)
    assert f"color: {fmt.UP}" in html


def test_metric_without_color_has_no_inline_style():
    html = theme.metric("夏普比率(rf=0)", "0.96")
    assert "style=" not in html


def test_metric_carries_its_explanation_in_the_dot_after_the_label():
    html = theme.metric("夏普比率", "0.96", help="按无风险利率为 0 算。", help_align="end")
    label = html.split('class="qd-metric-value"')[0]
    assert "夏普比率" in label and "按无风险利率为 0 算" in label and "qd-help-end" in label
    assert "qd-help-dot" not in theme.metric("胜率", "28.73%")


def test_metric_escapes_label_and_value():
    html = theme.metric("<b>l</b>", "<b>v</b>")
    assert "<b>" not in html


def test_metric_color_only_takes_palette_values():
    with pytest.raises(ValueError):
        theme.metric("总收益率", "+1%", "red; background: url(x)")


def test_pair_line_greys_out_what_both_runs_share():
    html = theme.pair_line("甲", palette.PRIMARY, [("双均线 <交叉>", False), ("A 组 <2 只>", True)])
    assert f'<span class="qd-pair-key" style="background: {palette.PRIMARY}"></span>甲</span>' in html
    assert '<span>双均线 &lt;交叉&gt;</span><span class="qd-pair-same">A 组 &lt;2 只&gt;</span>' in html
    with pytest.raises(ValueError):
        theme.pair_line("甲", "red; background: url(x)", [])


def test_compare_table_has_one_cell_per_head_and_escapes_every_part():
    html = theme.compare_table(("甲", "<乙>"), [("<总收益率>", "", [("1.00%", None), ("<b>", fmt.UP)]),
                                               ("夏普比率", "怎么算的", [("0.10", None), ("0.20", None)])])
    assert re.findall(r'<th class="qd-compare-head">(.*?)</th>', html) == ["甲", "&lt;乙&gt;"]
    assert html.count("<tr>") == 3 and html.count('class="qd-compare-value"') == 4
    assert '<th class="qd-compare-label">&lt;总收益率&gt;</th>' in html
    assert f'<td class="qd-compare-value" style="color: {fmt.UP}">&lt;b&gt;</td>' in html
    assert html.count("qd-help-dot") == 1 and "怎么算的" in html, "没有说明的那一行不画问号"
    with pytest.raises(ValueError):
        theme.compare_table(("甲",), [("总收益率", "", [("1", "red")])])


def test_html_builders_never_emit_streamlit_internals():
    blobs = [theme.pill("x", "idle"), theme.page_head("a", help="b"), theme.section("c"),
             theme.head_status(theme.progress_pill("x", 0.5), help="y"), theme.head_line(),
             theme.metric("d", "e"), theme.help_dot("f")]
    for html in blobs:
        for banned in ("st-emotion", "data-testid", "emotion-cache"):
            assert banned not in html


def test_config_toml_pins_the_v050_security_defaults():
    cfg = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    assert cfg.get("server", {}).get("address") == "127.0.0.1", \
        "回环绑定的默认值没了——面板能执行本机命令，少这一条就是全网卡监听"
    assert cfg.get("browser", {}).get("gatherUsageStats") is False, \
        "使用统计上报又打开了——这台机器上同时存着用户的真实成交记录"


def test_config_toml_turns_off_the_clear_cache_hotkey_via_toolbar_mode():
    cfg = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    assert cfg.get("client", {}).get("toolbarMode") == "viewer", \
        "toolbarMode 不是 viewer：Cmd+C 又会弹 Clear cache 对话框"


def test_manual_tag_escapes_its_text():
    assert "<img" not in theme.manual_tag('<img src=x onerror=alert(1)>')
    assert "&lt;img" in theme.manual_tag('<img src=x onerror=alert(1)>')


def test_rail_is_a_bare_container_with_a_down_arrow_in_css():
    assert theme.rail() == '<div class="qd-rail"></div>'
    assert ".qd-rail::after" in theme.CSS and '"↓"' in theme.CSS
    assert '"→"' not in theme.CSS, "横箭头还留在 CSS 里——卡片已经不横排了"
    assert "@media" not in theme.CSS, "那条窄屏媒体查询只为换箭头而存在，一并删掉"


def test_manual_row_wraps_tag_and_text_and_has_css():
    html = theme.manual_row("人工步骤", "加进信号池：<b>x</b>")
    assert 'class="qd-manual-row"' in html and 'class="qd-manual"' in html
    assert "&lt;b&gt;" in html and "<b>" not in html
    for cls in ("qd-manual-row", "qd-manual-text"):
        assert f".{cls} {{" in theme.CSS


def test_task_head_is_title_then_help_dot_then_pill():
    html = theme.task_head("全市场扫描", theme.pill("成功", "success"), help="做什么。")
    assert html.startswith('<div class="qd-task-title">全市场扫描<span class="qd-help-dot'), html
    assert html.index("qd-help-dot") < html.index("qd-pill-success"), "圆点紧跟标题，在状态之前"
    assert html.endswith("</span></div>")


def test_task_head_without_help_or_pill_is_just_the_title():
    assert theme.task_head("回测") == '<div class="qd-task-title">回测</div>'


def test_task_head_passes_the_help_modifiers_through():
    html = theme.task_head("回测", help="做什么。", help_align="end", help_wide=True)
    assert "qd-help-end" in html and "qd-help-wide" in html


def test_task_head_escapes_its_title():
    assert "<img" not in theme.task_head("<img src=x>")
    assert "&lt;img" in theme.task_head("<img src=x>")


def test_task_meta_is_a_lead_line_over_a_keyed_status_line():
    assert theme.task_meta("做什么。", "最新结果", "最近一次 2026-11-13") == (
        '<div class="qd-task-lead">做什么。</div>'
        '<div class="qd-task-status"><span class="qd-task-status-key">最新结果</span>'
        '最近一次 2026-11-13</div>')


def test_task_meta_without_a_status_leaves_no_empty_line():
    assert theme.task_meta("做什么。") == '<div class="qd-task-lead">做什么。</div>'
    assert "qd-task-status" not in theme.task_meta("做什么。", "最新结果", "")


def test_help_line_is_a_short_label_followed_by_a_dot():
    html = theme.help_line("读表说明", "**盈亏**只在平仓那一笔上有值。")
    assert html == ('<div class="qd-help-line">读表说明'
                    + theme.help_dot("**盈亏**只在平仓那一笔上有值。") + "</div>")
    assert ".qd-help-line {" in theme.CSS


def test_help_line_without_help_is_empty():
    assert theme.help_line("读表说明", "") == "" and theme.help_line("读表说明", "  ") == ""


def test_help_line_escapes_its_label():
    assert "<b>" not in theme.help_line("<b>x</b>", "y")


def test_task_meta_without_a_lead_is_the_status_line_alone():
    assert theme.task_meta("", "最新结果", "最近一次 2026-11-13") == (
        '<div class="qd-task-status"><span class="qd-task-status-key">最新结果</span>'
        '最近一次 2026-11-13</div>')


def test_task_meta_with_nothing_to_say_is_empty():
    assert theme.task_meta("") == ""
    assert theme.task_meta("", "核对", "") == ""


def test_the_status_line_keeps_its_gap_only_below_a_lead():
    rules = _css_rules()
    assert "margin-top" not in rules[".qd-task-status"], rules[".qd-task-status"]
    assert "margin-top" in rules[".qd-task-lead + .qd-task-status"]


def test_task_meta_escapes_every_part():
    html = theme.task_meta("<b>a</b>", "<i>k</i>", "<u>s</u>")
    assert "<b>" not in html and "<i>" not in html and "<u>" not in html


def test_callout_is_a_block_that_only_understands_bold():
    html = theme.callout("**第一次用？** 先点 <b>试跑</b>")
    assert html.startswith('<div class="qd-callout">') and html.endswith("</div>")
    assert "<b>第一次用？</b>" in html
    assert "&lt;b&gt;试跑" in html and "<b>试跑" not in html


def test_task_css_rules_exist_for_the_new_builders():
    for cls in (".qd-task-title", ".qd-task-lead", ".qd-task-status", ".qd-task-status-key",
                ".qd-callout"):
        assert cls + " {" in theme.CSS, cls


def test_task_builders_never_emit_streamlit_internals():
    blobs = [theme.task_head("a", theme.pill("b", "idle"), help="c"),
             theme.task_meta("d", "e", "f"), theme.callout("g"), theme.rail()]
    for html in blobs:
        for banned in ("st-emotion", "data-testid", "emotion-cache", "st-key"):
            assert banned not in html


def test_stat_card_renders_label_value_and_optional_image():
    html = theme.stat_card("上证指数", "3939.76", sub="-12.37 · -0.31%", color=theme.DOWN,
                           img="data:image/svg+xml;base64,QUJD", note="成交 7767亿")
    assert 'class="qd-card"' in html and "上证指数" in html and "3939.76" in html
    assert f'<div class="qd-card-sub" style="color: {theme.DOWN}">' in html, "有副文时颜色上副文"
    assert '<img class="qd-card-img" src="data:image/svg+xml;base64,QUJD"' in html
    assert "<svg" not in html, "小图必须走 img data URI，st.html 会删内联 svg"


def test_stat_card_colors_the_value_when_there_is_no_sub():
    html = theme.stat_card("涨停", "51", color=theme.UP)
    assert f'<div class="qd-card-value" style="color: {theme.UP}">51</div>' in html


def test_stat_card_can_be_image_only():
    html = theme.stat_card("", "", img="data:image/svg+xml;base64,QUJD")
    assert "qd-card-label" not in html and "qd-card-value" not in html and "qd-card-img" in html


def test_stat_card_rejects_non_data_uri_images_and_off_palette_colors():
    import pytest
    with pytest.raises(ValueError):
        theme.stat_card("x", "1", img="https://evil/x.svg")
    with pytest.raises(ValueError):
        theme.stat_card("x", "1", color="#123456")


def test_stat_card_escapes_everything():
    html = theme.stat_card("<b>", "<i>", sub="<u>", note="<s>")
    assert "<b>" not in html and "<i>" not in html and "<u>" not in html and "<s>" not in html


def test_status_line_only_uses_running_or_idle():
    import pytest
    html = theme.status_line("交易中 · 14:35:03", running=True, extra="数据延迟")
    assert 'qd-pill-running' in html and "数据延迟" in html
    assert 'qd-pill-idle' in theme.status_line("已收盘 · 2026-09-24", running=False)
    for kind in ("success", "failed"):
        assert f"qd-pill-{kind}" not in html


def test_home_css_rules_exist_for_the_new_builders():
    for cls in (".qd-card", ".qd-card-label", ".qd-card-value", ".qd-card-sub", ".qd-card-img",
                ".qd-card-note", ".qd-status"):
        assert cls + " {" in theme.CSS, cls


_RULE = re.compile(SELECTOR.pattern + r"([^}]*)\}", re.M)


def _css_rule_pairs() -> list[tuple[str, str]]:
    return [(m.group(1).strip(), m.group(2)) for m in _RULE.finditer(theme.CSS)]


def _css_rules() -> dict[str, str]:
    """选择器重复时只剩最后一条：断言某条规则之前，先用 _css_rule_pairs 确认它只出现一次。"""
    return dict(_css_rule_pairs())


def test_help_dot_structure_and_modifiers():
    plain = theme.help_dot("一句话。")
    assert plain == ('<span class="qd-help-dot" tabindex="0">?'
                     '<span class="qd-help-tip"><p>一句话。</p></span></span>')
    assert 'class="qd-help-dot qd-help-end"' in theme.help_dot("x", align="end")
    assert 'class="qd-help-dot qd-help-wide"' in theme.help_dot("x", wide=True)
    assert 'class="qd-help-dot qd-help-end qd-help-wide"' in theme.help_dot("x", align="end", wide=True)
    assert "qd-help-end" not in theme.help_dot("x", align="middle"), "未知方向按 start"
    assert "<svg" not in plain


def test_help_dot_escapes_before_it_formats():
    html = theme.help_dot('" onmouseover=alert(1) x="<script>x</script>**粗**')
    assert "<script" not in html
    assert 'onmouseover=alert(1) x="' not in html, "引号没转义就能跳出属性"
    assert "&quot; onmouseover=alert(1)" in html
    assert "<b>粗</b>" in html, "转义之后才认加粗"


def test_help_dot_markdown_subset():
    text = ("**信号跟踪**——盯着信号池，这是唯一会提示你**卖出**的任务。\n\n"
            "- **做什么**：只看信号池里的标的，\n  与前一交易日比对。\n"
            "- **多久**：通常十几秒。\n")
    html = theme.help_dot(text)
    assert "<p><b>信号跟踪</b>——盯着信号池，这是唯一会提示你<b>卖出</b>的任务。</p>" in html, html
    assert ("<ul><li><b>做什么</b>：只看信号池里的标的，与前一交易日比对。</li>"
            "<li><b>多久</b>：通常十几秒。</li></ul>") in html, html
    assert "**" not in html and "\n" not in html


def test_help_dot_joins_single_newlines_inside_a_paragraph():
    assert "<p>one two</p><p>next</p>" in theme.help_dot("one\ntwo\n\nnext")
    assert "<p>第一行第二行</p><p>第二段</p>" in theme.help_dot("第一行\n第二行\n\n第二段"), \
        "换行两边都是全角字时直接相接：Chrome 会把软换行渲染成空格，中文里不该冒出空格"
    assert "<p>约 60 只</p>" in theme.help_dot("约 60\n只"), "一边是半角（数字、字母）照样当空格"
    assert "<p><b>已扫出的信号</b>（结果整轮跑完才保存）</p>" in theme.help_dot(
        "**已扫出的信号**\n（结果整轮跑完才保存）"), "看的是 ** 里面的字，不是星号"


def test_help_dot_bold_stays_within_one_line():
    assert theme.help_dot("a ** b\n**c** d").endswith(
        '<span class="qd-help-tip"><p>a ** b <b>c</b> d</p></span></span>')


def test_help_dot_parser_edge_branches():
    assert "<p>indented next</p>" in theme.help_dot("  indented\nnext"), \
        "前面没有列表时，缩进行只是普通段落行（不能去找上一个列表项）"
    assert "<ul><li>甲</li></ul><p>段落</p>" in theme.help_dot("- 甲\n段落"), \
        "列表后面紧跟不缩进的行：先收尾列表、再起段落，顺序不能颠倒"


def test_help_dot_empty_text_gives_no_dot():
    assert theme.help_dot("") == ""
    assert theme.help_dot(" \n\n  ") == ""


def test_help_dot_css_rules():
    rules = _css_rules()
    dot, tip = rules[".qd-help-dot"], rules[".qd-help-tip"]
    for prop in ("position: relative", "font-family: var(--qd-sans)", "line-height: 1"):
        assert prop in dot, prop
    for prop in ("display: none", "position: absolute", "font-family: var(--qd-sans)",
                 "font-weight: 400", "white-space: normal", "background: var(--qd-surface)"):
        assert prop in tip, prop
    assert re.search(r"z-index:\s*[1-9]", tip), "层级要为正，否则被后面的元素容器盖住"
    assert f"--qd-surface: {theme.SURFACE};" in theme.CSS
    heads = list(rules)
    assert ".qd-help-end .qd-help-tip" in heads and ".qd-help-wide .qd-help-tip" in heads
    shown = [h for h in heads if "qd-help-tip" in h and "display: block" in rules[h]]
    assert len(shown) == 1 and ":hover" in shown[0] and ":focus-visible" in shown[0], shown
    help_heads = [h for h in heads if "qd-help" in h]
    assert not [h for h in help_heads if re.search(r":focus(?!-visible)", h)], \
        "只能用 :focus-visible：鼠标点一下也会触发 :focus，提示框就钉住不走了"
    assert ".qd-help-dot .qd-help-tip ul" in heads, "列表缩进要两级类名，压过 st.html 外层的 ul 内边距"
    for tag in ("p", "ul"):
        assert "font-size: inherit" in rules[f".qd-help-dot .qd-help-tip {tag}"], \
            f"Streamlit 全局给 p、ol、ul、dl 定了 1rem，{tag} 不写 inherit 就拿不到提示框的字号"
    all_help = [h for h, _ in _css_rule_pairs() if "qd-help" in h]
    assert len(all_help) == len(set(all_help)), "同一个 .qd-help 选择器写了两条，上面的查法只看到最后一条"
    assert ".qd-help {" not in theme.CSS, "旧的 .qd-help 规则没人用，删掉免得新类误继承"


def test_stat_card_without_help_is_byte_identical():
    want = ('<div class="qd-card"><div class="qd-card-label">涨停</div><div class="qd-card-fit">'
            f'<div class="qd-card-value" style="color: {theme.UP}">51</div></div></div>')
    assert theme.stat_card("涨停", "51", color=theme.UP) == want


def test_card_value_shrinks_with_the_card_instead_of_running_into_the_next_one():
    rules = dict(_css_rule_pairs())
    assert "container-type: inline-size" in rules[".qd-card-fit"]
    assert "container-type" not in rules[".qd-card"]
    size = re.search(r"font-size: min\(1\.25rem, (\d+)cqi\)", rules[".qd-card-value"])
    assert size, rules[".qd-card-value"]
    chars = len("13316.97")
    assert chars * 0.6 * int(size.group(1)) <= 100, "等宽字体一个字宽 0.6em，五位数的指数要放得下"


def test_stat_card_help_dot_sits_inside_the_label():
    html = theme.stat_card("炸板率", "12.3%", help="炸板 = 盘中碰到过涨停、收盘没封住。", help_align="end")
    dot = theme.help_dot("炸板 = 盘中碰到过涨停、收盘没封住。", align="end")
    assert f'<div class="qd-card-label">炸板率{dot}</div>' in html, html


def test_image_only_card_ignores_help():
    html = theme.stat_card("", "", img="data:image/svg+xml;base64,QUJD", help="x")
    assert "qd-help-dot" not in html and "qd-card-label" not in html
    assert "qd-help-dot" not in theme.stat_card("", "5", help="x"), "没有标签就没有挂圆点的地方"


def test_stat_card_sub_tuple_is_one_line_per_part():
    html = theme.stat_card("深证成指", "13316.97", sub=("-319.10", "-2.34%"), color=theme.DOWN)
    line = f'<div class="qd-card-sub" style="color: {theme.DOWN}">'
    assert html.count(line) == 2, html
    assert f"{line}-319.10</div>{line}-2.34%</div>" in html
    assert '<div class="qd-card-value">13316.97</div>' in html, "有副文时颜色上副文、不上数值"
    escaped = theme.stat_card("x", "1", sub=("<u>", "<i>"))
    assert "<u>" not in escaped and "<i>" not in escaped


def test_stat_card_sub_str_is_not_split_into_characters():
    html = theme.stat_card("站上 20 日线", "41.4%", sub="2,070 / 5,004")
    assert html.count('class="qd-card-sub"') == 1 and ">2,070 / 5,004<" in html


def test_section_without_help_is_byte_identical():
    p = theme.pill("空闲", "idle")
    assert theme.section("回测", p) == f'<div class="qd-section">回测<span class="qd-section-pill">{p}</span></div>'
    assert theme.section("回测") == '<div class="qd-section">回测</div>'


def test_section_help_dot_follows_the_title_before_the_pill():
    p = theme.pill("空闲", "idle")
    html = theme.section("信号跟踪", p, help="**信号跟踪**——x", help_align="end", help_wide=True)
    dot = theme.help_dot("**信号跟踪**——x", align="end", wide=True)
    assert html == f'<div class="qd-section">信号跟踪{dot}<span class="qd-section-pill">{p}</span></div>'


def test_page_head_keeps_title_and_status_on_one_line():
    heads = [h for h, _ in _css_rule_pairs()]
    for sel in (".qd-head", ".qd-title", ".qd-head-status", ".qd-head-line"):
        assert heads.count(sel) == 1, sel
    assert ".qd-sub" not in heads
    rules = _css_rules()
    assert "flex-wrap" not in rules[".qd-head"], rules[".qd-head"]
    assert "white-space: nowrap" in rules[".qd-title"] and "flex-shrink: 0" in rules[".qd-title"]
    assert "white-space: nowrap" in rules[".qd-head-status"], rules[".qd-head-status"]


def test_job_strip_is_title_then_pill_then_the_latest_result():
    html = theme.job_strip("信号跟踪", theme.pill("成功", "success"), "最新一份是 2026-09-11")
    assert html.startswith('<div class="qd-strip"><span class="qd-strip-title">信号跟踪</span>'), html
    assert html.index("qd-strip-title") < html.index("qd-pill-success") < html.index("qd-strip-status")
    assert '<span class="qd-strip-status">最新一份是 2026-09-11</span>' in html
    assert html.endswith("</div>")


def test_job_strip_leaves_out_what_it_was_not_given():
    assert theme.job_strip("回测") == \
        '<div class="qd-strip"><span class="qd-strip-title">回测</span></div>'
    assert "qd-strip-status" not in theme.job_strip("回测", theme.pill("空闲", "idle"))


def test_job_strip_escapes_title_and_status():
    html = theme.job_strip("<b>x</b>", "", "<script>1</script>")
    assert "<b>" not in html and "<script>" not in html
    assert "&lt;b&gt;" in html and "&lt;script&gt;" in html


@pytest.mark.parametrize("cls", ["qd-strip", "qd-strip-title", "qd-strip-status"])
def test_job_strip_classes_have_css_rules(cls):
    assert re.search(rf"^\.{cls} \{{", theme.CSS, re.M), f"{cls} 没有对应的 CSS 规则"


def test_notice_is_a_plain_line_that_only_understands_bold():
    html = theme.notice("**招商银行（600036）** 卖出 <b>1000</b> 股")
    assert html.startswith('<div class="qd-notice">') and html.endswith("</div>")
    assert "<b>招商银行（600036）</b>" in html
    assert "&lt;b&gt;1000" in html and "<b>1000" not in html
    assert "qd-help-dot" not in html, "没给说明就不出圆点"


def test_notice_can_carry_a_help_dot_after_the_sentence():
    html = theme.notice("美的集团（000333）不在信号池里。", help="第一段。\n\n第二段。")
    assert html == ('<div class="qd-notice">美的集团（000333）不在信号池里。'
                    + theme.help_dot("第一段。\n\n第二段。", wide=True) + "</div>")


def test_notice_of_nothing_is_nothing():
    assert theme.notice("") == "" and theme.notice("  \n") == ""
    assert theme.notice("", help="有说明也一样") == ""


def test_notice_is_quiet_by_design():
    rules = _css_rules()
    body = rules[".qd-notice"]
    assert "background" not in body and "border" not in body, body
    assert "color: var(--qd-text)" in body
    assert "background: var(--qd-warn)" in rules[".qd-notice::before"]
    assert "margin-top" in rules[".qd-notice + .qd-notice"]


def test_a_plain_notice_keeps_the_brand_colored_dot():
    html = theme.notice("信号平均和对照差不多。", plain=True)
    assert html == '<div class="qd-notice qd-notice-plain">信号平均和对照差不多。</div>'
    assert "background: var(--qd-primary)" in _css_rules()[".qd-notice-plain::before"]
    # 两条规则的优先级相同，写在后面的才生效。
    heads = [h for h, _ in _css_rule_pairs()]
    assert heads.index(".qd-notice-plain::before") > heads.index(".qd-notice::before")


def test_a_notice_anchors_its_tip_to_the_row_not_to_the_dot():
    rules = _css_rules()
    assert "position: relative" in rules[".qd-notice"], "这一行自己得是定位的参照"
    assert "position: static" in rules[".qd-notice .qd-help-dot"]
    tip = rules[".qd-notice .qd-help-tip"]
    assert "top: 100%" in tip and "left:" in tip and "max-width:" in tip, tip
    assert "right:" not in tip
    assert "position: relative" in rules[".qd-help-dot"]
    heads = [h for h, _ in _css_rule_pairs()]
    assert heads.count(".qd-notice .qd-help-tip") == 1 and heads.count(".qd-notice .qd-help-dot") == 1


_URI = "data:image/svg+xml;base64,PHN2Zy8+"


def test_subhead_is_a_plain_title_with_an_optional_dot():
    assert theme.subhead("持仓占比（按市值）") == '<div class="qd-minihead">持仓占比（按市值）</div>'
    with_dot = theme.subhead("持仓占比", help="一句话。")
    assert with_dot == '<div class="qd-minihead">持仓占比' + theme.help_dot("一句话。", wide=True) + "</div>"
    assert "&lt;b&gt;" in theme.subhead("<b>x</b>")


def test_weight_bars_width_is_the_share_itself_not_relative_to_the_largest():
    html = theme.weight_bars([("000333 美的集团", 0.45, "45.0%", "12,000 元", ""),
                              ("600519 贵州茅台", 0.305, "30.5%", "6,005 元", "按成本")])
    assert html.startswith('<div class="qd-weights">') and html.endswith("</div>")
    assert re.findall(r'class="qd-weights-fill" style="width: ([\d.]+)%"', html) == ["45.0", "30.5"]
    assert html.count('class="qd-weights-track"') == 2, "每根条后面都有那道表示全部持仓的底"
    assert '<span class="qd-weights-name">000333 美的集团</span>' in html
    assert '<span class="qd-weights-pct">45.0%</span><span class="qd-weights-value">12,000 元</span>' in html


def test_weight_bars_keep_the_cost_flag_in_its_own_cell():
    html = theme.weight_bars([("甲", 0.6, "60.0%", "600 元", ""), ("乙", 0.4, "40.0%", "400 元", "按成本")])
    assert html.count('class="qd-weights-flag"') == 2
    assert '<span class="qd-weights-value">600 元</span><span class="qd-weights-flag"></span>' in html
    assert '<span class="qd-weights-value">400 元</span><span class="qd-weights-flag">按成本</span>' in html
    cells = re.findall(r'<span class="(qd-weights-(?:name|track|pct|value|flag))"', html)
    assert cells == ["qd-weights-name", "qd-weights-track", "qd-weights-pct", "qd-weights-value",
                     "qd-weights-flag"] * 2, "每行五个格子，顺序与网格的五栏一致"
    assert "repeat" not in _css_rules()[".qd-weights"]
    assert _css_rules()[".qd-weights"].count("max-content") == 4, "名称、百分比、金额、标记四栏随内容宽，条占剩下的"


def test_weight_bars_clamp_the_width_and_escape_the_text():
    html = theme.weight_bars([("<b>甲</b>", 1.7, "170%", "1 元", ""), ("乙", -0.2, "-20%", "1 元", "")])
    assert re.findall(r'style="width: ([\d.]+)%"', html) == ["100.0", "0.0"], "宽度只在 0 到 100% 之间"
    assert "&lt;b&gt;甲" in html and "<b>甲" not in html
    assert theme.weight_bars([]) == "", "没有持仓时连元素都不放"


def test_weight_donut_puts_the_ring_beside_a_list_in_the_same_order():
    html = theme.weight_donut(_URI, [(0, "000333 美的集团", "60.0%", "600 元", ""),
                                    (1, "600519 贵州茅台", "30.0%", "300 元", "按成本"),
                                    (None, "其他 3 只", "10.0%", "100 元", "")])
    assert html.startswith(f'<div class="qd-donut"><img class="qd-donut-img" src="{_URI}" alt="">')
    names = re.findall(r'class="qd-donut-name">([^<]*)<', html)
    assert names == ["000333 美的集团", "600519 贵州茅台", "其他 3 只"], "清单的顺序就是圆环上顺时针的顺序"
    keys = re.findall(r'<span class="(qd-donut-key[^"]*)"></span>', html)
    assert keys == ["qd-donut-key qd-donut-key-0", "qd-donut-key qd-donut-key-1", "qd-donut-key"]
    assert '<span class="qd-donut-value">300 元</span><span class="qd-donut-flag">按成本</span>' in html
    assert html.count('class="qd-donut-flag"') == 3


def test_weight_donut_falls_back_to_gray_beyond_the_ramp():
    html = theme.weight_donut(_URI, [(5, "第六只", "5.0%", "5 元", ""), (-1, "怪", "1.0%", "1 元", ""),
                                    ("0", "字符串", "1.0%", "1 元", "")])
    assert re.findall(r'<span class="(qd-donut-key[^"]*)"></span>', html) == ["qd-donut-key"] * 3
    rules = _css_rules()
    for i, color in enumerate(theme.PRIMARY_RAMP):
        assert color in rules[f".qd-donut-key-{i}"], f"第 {i} 档的色块要用色板里的第 {i} 档"
    assert f".qd-donut-key-{len(theme.PRIMARY_RAMP)}" not in rules
    assert "var(--qd-muted)" in rules[".qd-donut-key"], "没有档位的色块是灰的"


def test_weight_donut_refuses_anything_but_an_svg_data_uri_and_escapes_text():
    with pytest.raises(ValueError):
        theme.weight_donut("https://example.com/x.svg", [(0, "甲", "1%", "1 元", "")])
    html = theme.weight_donut(_URI, [(0, "<i>甲</i>", "1%", "1 元", "")])
    assert "&lt;i&gt;甲" in html and "<i>甲" not in html
    assert theme.weight_donut(_URI, []) == ""


def test_the_two_weight_forms_are_laid_out_to_give_way_not_to_clip():
    rules = _css_rules()
    assert "minmax(3rem, 1fr)" in rules[".qd-weights"]
    assert "var(--qd-hairline)" in rules[".qd-weights-track"] and "var(--qd-muted)" in rules[".qd-weights-fill"]
    assert "min-width" in rules[".qd-weights-fill"], "占比再小的一只也留一丝，不让它彻底看不见"
    donut = rules[".qd-donut"]
    assert "flex-wrap: wrap" in donut and "justify-content: center" in donut
    img = rules[".qd-donut-img"]
    assert "flex: none" in img and "width: 10rem" in img and "height: 10rem" in img, "圆环定宽定高，不被挤扁"
    for cls in (".qd-weights-pct", ".qd-weights-value", ".qd-donut-pct", ".qd-donut-value"):
        assert "text-align: right" in rules[cls] and "nowrap" in rules[cls], cls


def test_the_ramp_colors_are_part_of_the_palette_the_css_may_use():
    for i, color in enumerate(theme.PRIMARY_RAMP):
        assert theme.PALETTE[f"PRIMARY_RAMP_{i}"] == color
    assert theme.PRIMARY_RAMP[0] == theme.PRIMARY


def test_record_lines_is_a_list_with_one_escaped_line_per_record():
    html = theme.record_lines(["2026-08-03 买入 <b>美的集团</b>", "第二条"])
    assert html.startswith('<ul class="qd-lines">') and html.endswith("</ul>")
    assert html.count("<li>") == 2
    assert "&lt;b&gt;美的集团&lt;/b&gt;" in html and "<b>" not in html
    assert ".qd-lines {" in theme.CSS


def test_record_lines_of_nothing_is_empty():
    assert theme.record_lines([]) == ""


def test_a_title_that_shares_its_line_with_a_button_leaves_the_rule_to_the_row_below():
    assert theme.section("盘中提醒", bare=True) == '<div class="qd-section qd-section-bare">盘中提醒</div>'
    assert theme.section_rule() == '<div class="qd-section-rule"></div>'
    bare = theme.CSS.split(".qd-section-bare {")[1].split("}")[0]
    rule = theme.CSS.split(".qd-section-rule {")[1].split("}")[0]
    said = dict(line.strip().rstrip(";").split(": ") for line in bare.strip().splitlines())
    assert said == {"line-height": "2rem", "border-bottom": "0", "padding-bottom": "0", "margin-bottom": "0"}
    assert dict(line.strip().rstrip(";").split(": ") for line in rule.strip().splitlines()) == {
        "border-bottom": "1px solid var(--qd-hairline)", "margin": "0.25rem 0 0.5rem"}
