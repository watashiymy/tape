import ast
import importlib.util
import re
import sys
import unicodedata
from pathlib import Path

import pytest

from quant.report import fmt
from quant.runner import jobs

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")

def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "app" / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


guide = _load("qd_guide", "guide.py")
theme = _load("qd_theme_guide", "theme.py")


def _reference_section(title: str) -> str:
    lines = REFERENCE.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("#") and title in ln]
    assert starts, f"参考手册缺少“{title}”一节"
    i = starts[0]
    level = len(lines[i]) - len(lines[i].lstrip("#"))
    for j in range(i + 1, len(lines)):
        head = lines[j]
        if head.startswith("#") and (len(head) - len(head.lstrip("#"))) <= level:
            return "\n".join(lines[i + 1:j])
    return "\n".join(lines[i + 1:])


def _all_text() -> str:
    parts = [s.title for s in guide.SECTIONS] + [s.body for s in guide.SECTIONS]
    parts += [step for s in guide.SECTIONS for step in s.flow]
    parts += list(guide.JOB_HELP.values())
    parts += list(guide.PARAM_HELP.values())
    parts += list(guide.TABLE_HINTS.values())
    parts += list(guide.EMPTY_STATES.values())
    parts += [guide.POOL_LOAD_HINT]
    parts += [p.lead for p in guide.GUIDE_PAGES]
    parts += [v for name in dir(guide) if name.startswith("HOME_")
              for v in ([getattr(guide, name)] if isinstance(getattr(guide, name), str)
                        else list(getattr(guide, name).values()) if isinstance(getattr(guide, name), dict) else [])]
    return "\n".join(parts)


def test_facts_is_not_empty():
    assert len(guide.FACTS) >= 15, f"FACTS 只有 {len(guide.FACTS)} 项，像是被清空了"


@pytest.mark.parametrize("key", sorted(guide.FACTS))
def test_every_fact_appears_verbatim_in_the_reference(key):
    value = guide.FACTS[key]
    assert value in REFERENCE, (
        f"FACTS[{key!r}] = {value!r} 在 docs/reference.md 里找不到——"
        f"要么数字是编的，要么参考手册该同步更新了")


@pytest.mark.parametrize("key", sorted(guide.FACTS))
def test_every_fact_is_actually_used_in_the_copy(key):
    assert guide.FACTS[key] in _all_text(), \
        f"FACTS[{key!r}] = {guide.FACTS[key]!r} 定义了却没在任何文案里用到"


BACKTEST_FACTS = ("ma_total", "ma_cagr", "ma_dd", "ma_sharpe", "ma_trades",
                  "dc_total", "dc_cagr", "dc_dd", "dc_sharpe", "dc_trades",
                  "hold_total", "hold_cagr", "hold_dd",
                  "csi300_total", "csi300_cagr", "csi300_dd",
                  "backtest_start", "backtest_end", "capital", "universe_n",
                  "v4_end",
                  "v4_ma_total", "v4_ma_cagr", "v4_ma_dd", "v4_ma_sharpe", "v4_ma_trades",
                  "v4_dc_total", "v4_dc_cagr", "v4_dc_dd", "v4_dc_sharpe", "v4_dc_trades",
                  "v4_ts_total", "v4_ts_cagr", "v4_ts_dd", "v4_ts_sharpe", "v4_ts_trades",
                  "v4_hold_total", "v4_hold_cagr", "v4_hold_dd",
                  "v4_csi300_total", "v4_csi300_cagr", "v4_csi300_dd",
                  "v4_ma_base", "v4_ma_gate", "v4_ma_stop",
                  "v4_dc_base", "v4_dc_gate", "v4_dc_stop",
                  "v4_ts_base", "v4_ts_gate", "v4_ts_stop",
                  "v4_ts_base_dd", "v4_lockout_max")


@pytest.mark.parametrize("key", BACKTEST_FACTS)
def test_backtest_facts_come_from_the_reference_measured_table(key):
    section = _reference_section("① 回测")
    assert guide.FACTS[key] in section, \
        f"FACTS[{key!r}] = {guide.FACTS[key]!r} 不在参考手册的回测实测一节里"


SCAN_FACTS = ("scan_pool", "scan_seconds", "scan_minutes", "scan_signals",
              "liquidity_floor", "backtest_seconds")


@pytest.mark.parametrize("key", SCAN_FACTS)
def test_runtime_facts_come_from_the_reference_guide_section(key):
    section = _reference_section(guide.REFERENCE_SECTION)
    assert guide.FACTS[key] in section, \
        f"FACTS[{key!r}] = {guide.FACTS[key]!r} 不在参考手册“{guide.REFERENCE_SECTION}”一节里"


def _pct(text: str) -> float:
    m = re.fullmatch(r"(-?[\d.]+)%", text)
    assert m, f"{text!r} 不是百分数字面量"
    return float(m.group(1))


def test_both_strategies_really_do_lose_to_buy_and_hold():
    hold = _pct(guide.FACTS["hold_total"])
    for key in ("ma_total", "dc_total"):
        assert _pct(guide.FACTS[key]) < hold, \
            f"{key} 已经不再跑输等权买入持有（{guide.FACTS[key]} vs {guide.FACTS['hold_total']}）"
    v4_hold = _pct(guide.FACTS["v4_hold_total"])
    for key in ("v4_ma_total", "v4_dc_total", "v4_ts_total"):
        assert _pct(guide.FACTS[key]) < v4_hold, \
            f"{key} 已经不再跑输等权买入持有（{guide.FACTS[key]} vs {guide.FACTS['v4_hold_total']}）"


def test_the_drawdown_is_really_about_one_third():
    hold = abs(_pct(guide.FACTS["hold_dd"]))
    for key in ("ma_dd", "dc_dd"):
        ratio = abs(_pct(guide.FACTS[key])) / hold
        assert 0.2 <= ratio <= 0.5, \
            f"{key} 的回撤是躺平的 {ratio:.0%}，“约 1/3”这句话该改了"
    v4_hold = abs(_pct(guide.FACTS["v4_hold_dd"]))
    for key in ("v4_ma_dd", "v4_dc_dd", "v4_ts_dd"):
        ratio = abs(_pct(guide.FACTS[key])) / v4_hold
        assert 0.2 <= ratio <= 0.5, \
            f"{key} 的回撤是躺平的 {ratio:.0%}，回撤对比的文案该改了"


def test_the_overlay_attribution_table_is_self_consistent():
    for s in ("ma", "dc", "ts"):
        both, base = _pct(guide.FACTS[f"v4_{s}_total"]), _pct(guide.FACTS[f"v4_{s}_base"])
        assert both < base, \
            f"{s}: 双开（{both}%）不再低于无叠加层（{base}%），“纯代价”的文案该改了"
    all_cells = [_pct(guide.FACTS[f"v4_{s}_{c}"])
                 for s in ("ma", "dc", "ts") for c in ("base", "gate", "stop")]
    assert _pct(guide.FACTS["v4_ts_stop"]) == min(all_cells), \
        "tsmom 只开止损不再是全表最小，“对慢信号是灾难”的文案该改了"
    dc_gap = abs(_pct(guide.FACTS["v4_dc_stop"]) - _pct(guide.FACTS["v4_dc_base"]))
    assert dc_gap < 2.0, \
        f"donchian 开止损与否差了 {dc_gap:.1f} 个百分点，“几乎无感”的文案该改了"


def test_the_honest_conclusion_is_actually_written_down():
    body = guide.section("metrics").body
    assert "跑输" in body, "回测指标一节没写“跑输”这个结论"
    assert "1/3" in body, "没写“回撤只有约 1/3”这个另一面"
    assert "不是算错" in body, "没说明这是如实结果而不是算错"
    assert "蓝筹" in body and "趋势跟随" in body, "没解释为什么（长牛蓝筹对趋势跟随最不利）"


def test_scan_help_warns_that_same_sector_signals_are_one_bet():
    body = guide.section("scan").body
    assert "板块" in body, "扫描一节没讲同板块信号是同一笔押注"
    assert "amount_ratio_20d" in body or "放量倍数" in body
    assert "假突破" in body, "没讲清放量倍数为什么比涨跌幅值得看"


def test_scan_section_ranks_volume_ratio_above_pct_chg():
    body = guide.section("scan").body
    assert "涨跌幅" in body and "放量倍数" in body
    assert "最低" in body or "低于" in body, \
        "没说明涨跌幅的参考价值低于放量倍数"


EXPECTED_SECTIONS = ("tasks", "workflow", "scan", "metrics", "strategies",
                     "limits", "userdata", "safety", "cli")

# 和上面那张表不重复：把一节挪到相邻页时总顺序不变，只有这张表发现得了。
EXPECTED_PAGE_SECTIONS = {
    "guide": ("tasks", "workflow", "scan"),
    "guide_metrics": ("metrics", "strategies"),
    "guide_limits": ("limits", "userdata", "safety", "cli"),
}


def test_the_guide_pages_carry_exactly_the_designed_sections():
    assert {p.key: p.section_keys for p in guide.GUIDE_PAGES} == EXPECTED_PAGE_SECTIONS


def test_the_guide_page_is_the_first_one_and_keeps_the_old_url():
    first = guide.GUIDE_PAGES[0]
    assert first.key == "guide" and first.url_path == "guide"


def test_only_the_page_holding_the_safety_section_carries_the_warning():
    emphasized = [s.key for s in guide.SECTIONS if s.emphasis]
    assert emphasized == ["safety"]
    owner = [p.key for p in guide.GUIDE_PAGES if "safety" in p.section_keys]
    assert owner == ["guide_limits"], owner


def test_the_sections_of_the_spec_are_all_there_in_order():
    assert tuple(s.key for s in guide.SECTIONS) == EXPECTED_SECTIONS


@pytest.mark.parametrize("key", EXPECTED_SECTIONS)
def test_every_section_has_a_title_and_a_body(key):
    sec = guide.section(key)
    assert sec.title.strip(), f"{key} 没有标题"
    assert len(sec.body.strip()) > 80, f"{key} 的正文太短，像是占位符: {sec.body!r}"


def test_section_lookup_rejects_an_unknown_key():
    with pytest.raises(KeyError):
        guide.section("no-such-section")


def test_the_task_section_draws_the_closed_loop():
    flow = guide.section("tasks").flow
    assert len(flow) >= 3, f"闭环图至少要三步，实际 {flow}"
    joined = " ".join(flow)
    assert "扫描" in joined and "信号池" in joined and "信号" in joined, flow


def test_the_task_section_spells_out_who_watches_the_sell_side():
    body = guide.section("tasks").body
    assert "信号池" in body and "universe" not in body
    assert "卖出" in body, "没讲清卖出信号只对信号池里的票有效"


def test_the_workflow_section_says_to_wait_for_the_close():
    body = guide.section("workflow").body
    assert guide.FACTS["data_ready"] in body, "工作流没写“17:30 之后才有当日数据”"


def test_the_workflow_section_tells_how_long_things_take():
    body = guide.section("workflow").body
    for key in ("scan_minutes", "backtest_seconds"):
        assert guide.FACTS[key] in body, f"工作流一节没给 {key} 的耗时"


def test_the_strategy_section_contrasts_both_built_ins():
    body = guide.section("strategies").body
    for word in ("双均线", "唐奇安", "突破", "放量"):
        assert word in body, f"策略对比一节缺“{word}”"
    assert guide.FACTS["ma_trades"] in body and guide.FACTS["dc_trades"] in body, \
        "没用交易次数说明“一个迟钝一个急躁”"


def test_the_strategy_section_marks_the_evidence_strength():
    body = guide.section("strategies").body
    assert "证据强度" in body, "策略对比表没有证据强度这一行"
    assert "★★★" in body, "没标出时序动量的证据强度最强"
    assert "教学样品" in body, "没说清双均线与唐奇安只是经典教学样品"
    for absent in ("MACD", "KDJ", "RSI"):
        assert absent in body, f"没交代为什么不做 {absent}"


def test_the_limits_section_lists_the_five_named_approximations():
    body = guide.section("limits").body
    for word in ("涨跌停", "分红再投资", "无风险利率", "沪深300", "主板"):
        assert word in body, f"已知局限一节缺“{word}”"


def test_the_safety_section_is_a_block_of_its_own():
    safety = guide.section("safety")
    assert safety.emphasis is True, "安全提示必须单独成块（面板据此走 st.warning）"
    assert [s.key for s in guide.SECTIONS if s.emphasis] == ["safety"], \
        "只有安全提示该醒目；到处都是警告框等于没有警告"


def test_the_safety_section_forbids_exposing_the_panel():
    body = guide.section("safety").body
    assert "局域网" in body and "本机" in body, body
    assert "投资建议" in body, "免责声明也该在这块里"


def test_the_safety_section_does_not_call_the_factory_default_safe():
    body = guide.section("safety").body
    assert "出厂默认" in body, "没点明“只监听本机”是本仓库的配置而非出厂默认"
    for lie in ("默认只监听本机", "保持默认即可"):
        assert lie not in body, f"安全提示又写回了那句假话“{lie}”"


def test_no_user_facing_copy_claims_the_default_bind_is_safe():
    literals = [n.value for n in ast.walk(
        ast.parse((ROOT / "app" / "dashboard.py").read_text(encoding="utf-8")))
        if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    for lie in ("默认只监听本机", "保持默认即可"):
        assert [s for s in literals if lie in s] == [], \
            f"面板文案里还留着那句假话“{lie}”"
        for line in (README + "\n" + REFERENCE).splitlines():
            if lie in line:
                assert "假话" in line, f"文档里有一处没标注勘误的“{lie}”: {line}"


USER_FILES = ("journal/trades.csv", "config/universe.local.yaml")


def test_the_userdata_section_names_the_two_files_that_belong_to_the_user():
    body = guide.section("userdata").body
    for path in USER_FILES:
        assert path in body, f"“你的数据与备份”一节没提到 {path}"
    assert ".bak" not in body, "备份文件名不该再要求使用者认识——有“恢复上一版”按钮"


def test_the_userdata_section_says_these_files_are_not_in_git():
    body = guide.section("userdata").body
    assert "版本控制" in body or "git" in body, body
    assert "备份" in body, "没说清撤销靠的是 .bak 备份（不再是 git 历史）"


def test_the_userdata_section_tells_you_how_to_move_to_a_new_machine():
    body = guide.section("userdata").body
    assert "新机器" in body or "换机器" in body or "换电脑" in body, body
    assert "拷" in body or "复制" in body, body


def test_the_userdata_section_mentions_the_default_pool_without_naming_its_file():
    body = guide.section("userdata").body
    assert "默认池子" in body, body
    assert "settings.yaml" not in body, body


@pytest.mark.parametrize("lie", ["写进 config/settings.yaml",
                                 "写入 config/settings.yaml",
                                 "写进 `config/settings.yaml`",
                                 "写入 `config/settings.yaml`"])
def test_no_copy_still_claims_the_pool_is_written_to_settings_yaml(lie):
    hits = [s for s in _app_copy_literals() if lie in s]
    assert hits == [], f"面板文案里还有一处“{lie}”（已经不是事实）：{hits}"
    for line in (README + "\n" + REFERENCE).splitlines():
        assert lie not in line, f"文档里还有一处“{lie}”：{line}"


def _app_copy_literals() -> list[str]:
    out: list[str] = []
    for path in sorted((ROOT / "app").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {
            id(n.body[0].value)
            for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr)
            and isinstance(n.body[0].value, ast.Constant)
            and isinstance(n.body[0].value.value, str)}
        out += [n.value for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and id(n) not in docs]
    return out


def test_the_docstring_filter_actually_filters_something():
    literals = _app_copy_literals()
    assert any(guide.JOURNAL_EMPTY == s for s in literals), \
        "连 JOURNAL_EMPTY 都没扫到：字面量收集坏了，那条勘误断言已经是空跑"
    doc = ast.get_docstring(ast.parse((ROOT / "app" / "kline_view.py").read_text(encoding="utf-8")),
                            clean=False)
    assert doc, "app/kline_view.py 没有模块 docstring 了：换一个还有 docstring 的文件来验"
    assert doc not in literals, "app/kline_view.py 的模块 docstring 没被排除：docstring 过滤失效了"


def test_the_reference_has_the_same_userdata_section():
    section = _reference_section("你的数据")
    for path in ("journal/trades.csv", "journal/trades.csv.bak",
                 "config/universe.local.yaml"):
        assert path in section, f"参考手册的“你的数据”一节没提到 {path}"
    assert "版本控制" in section, section
    assert "新机器" in section or "换机器" in section, section


def test_the_cli_section_points_at_the_readme_instead_of_listing_commands():
    body = guide.section("cli").body
    assert "等价" in body, "没说明命令行与按钮等价"
    assert "README" in body, "没说命令去哪看"
    for script in ("run_market_scan.py", "run_daily_signal.py", "run_backtest.py", "run_dashboard.py"):
        assert script not in body, f"命令行一节不该再列脚本名 {script}"


def test_the_cli_section_warns_that_terminal_jobs_dodge_the_mutex():
    body = guide.section("cli").body
    assert "看不见" in body and "同时只跑一个" in body, body
    assert "baostock" not in body, body


def test_every_job_has_its_help_text():
    assert set(guide.JOB_HELP) == set(jobs.JOBS), \
        f"JOB_HELP 与 JOBS 不一致: {set(guide.JOB_HELP) ^ set(jobs.JOBS)}"


@pytest.mark.parametrize("name", sorted(jobs.JOBS))
def test_job_help_answers_all_four_questions(name):
    text = guide.JOB_HELP[name]
    assert len(text.strip()) > 60, f"{name} 的帮助太短: {text!r}"
    assert "**结果在哪**" in text, f"{name} 的帮助没说结果在哪看"
    assert "output/" not in text, f"{name} 的帮助不该写产物路径（实现细节）"
    assert "**多久**" in text, f"{name} 的帮助没说大概多久"
    assert "**做什么**" in text, f"{name} 的帮助没说这个任务做什么"


def test_every_param_of_every_job_has_a_tooltip():
    expected = {(job.name, p.name) for job in jobs.JOBS.values() for p in job.params if p.on_console}
    assert set(guide.PARAM_HELP) == expected, \
        f"PARAM_HELP 与参数 schema 不一致: {set(guide.PARAM_HELP) ^ expected}"


@pytest.mark.parametrize("key", sorted(
    {(job.name, p.name) for job in jobs.JOBS.values() for p in job.params if p.on_console}))
def test_param_tooltip_says_what_blank_means(key):
    text = guide.PARAM_HELP[key]
    assert text.strip(), f"{key} 的 tooltip 是空的"
    if key[1] != "refresh":
        assert "留空" in text, f"{key} 的 tooltip 没说留空是什么意思: {text!r}"


def test_limit_tooltip_states_the_real_ceiling_and_the_full_pool_size():
    text = guide.PARAM_HELP[("market_scan", "limit")]
    assert f"{jobs.LIMIT_MAX:,}" in text, f"没写真实上限 {jobs.LIMIT_MAX}: {text!r}"
    assert guide.FACTS["scan_pool"] in text, f"没写全量池子有多大: {text!r}"


def test_strategy_tooltip_lists_the_registered_strategies_by_display_name():
    from quant.strategy import strategy_label

    text = guide.PARAM_HELP[("backtest", "strategy")]
    for key in jobs.JOBS["backtest"].params[0].choices:
        assert strategy_label(key) in text, f"策略 tooltip 缺 {strategy_label(key)}: {text!r}"


def test_strategy_copy_uses_display_names_and_never_internal_keys():
    from quant.strategy import REGISTRY, strategy_label

    body = guide.section("strategies").body
    tooltip = guide.PARAM_HELP[("backtest", "strategy")]
    for key in REGISTRY:
        label = strategy_label(key)
        assert label in body, f"策略对比一节缺显示名 {label}"
        assert label in tooltip, f"策略 tooltip 缺显示名 {label}"
        assert key not in _all_text(), f"面板文案里出现了内部键 {key}"


def test_refresh_tooltip_warns_it_costs_a_full_redownload():
    text = guide.PARAM_HELP[("backtest", "refresh")]
    assert "缓存" in text and "重拉" in text, text


TABLE_KINDS = ("trades", "yearly", "skipped", "scan", "signal", "universe",
               "journal", "closings", "by_source", "runs")


@pytest.mark.parametrize("kind", TABLE_KINDS)
def test_every_table_has_a_one_line_column_hint(kind):
    hint = guide.TABLE_HINTS[kind]
    assert 10 < len(hint) < 200, f"{kind} 的表格说明长度不合理: {hint!r}"


def test_table_hints_cover_exactly_the_known_tables():
    assert set(guide.TABLE_HINTS) == set(TABLE_KINDS)


def test_trades_hint_explains_every_sell_reason_and_the_ones_still_held():
    hint = guide.TABLE_HINTS["trades"]
    for label in fmt.EXIT_LABELS.values():
        assert f"**{label}**" in hint, hint
    assert fmt.NOT_SOLD in hint and f"显示 {fmt.MISSING} 的" in hint, hint


EMPTY_KINDS = ("backtest", "signal", "scan")


@pytest.mark.parametrize("kind", EMPTY_KINDS)
def test_empty_states_guide_instead_of_just_reporting(kind):
    text = guide.EMPTY_STATES[kind]
    assert "——点" in text, f"{kind} 的空态没说该点哪里"
    assert "scripts/" not in text, f"{kind} 的空态不该再给命令行（实现细节，参考手册有）"


@pytest.mark.parametrize("kind, facts", [("backtest", ("backtest_seconds", "universe_n")),
                                         ("signal", ("data_ready",)),
                                         ("scan", ("scan_pool", "scan_minutes", "scan_cold"))])
def test_empty_states_only_point_the_way_and_leave_the_numbers_to_the_button(kind, facts):
    text = guide.EMPTY_STATES[kind]
    for key in facts:
        assert guide.FACTS[key] not in text, f"{kind} 的空态又带上了 {key}：{text}"
    assert len(text) < 60, f"{kind} 的空态太长（{len(text)} 字）：{text}"


def test_the_button_hover_carries_what_the_empty_state_no_longer_says():
    for name, text, facts in (
            ("回测条", guide.BAR_START_HELP["backtest"], ("backtest_seconds", "universe_n")),
            ("控制台·信号跟踪", guide.CONSOLE_START_HELP["daily_signal"], ("data_ready",)),
            ("控制台·扫描", guide.CONSOLE_START_HELP["market_scan"], ("scan_pool", "scan_minutes", "scan_cold"))):
        for key in facts:
            assert guide.FACTS[key] in text, f"{name} 按钮的悬停说明里缺 {key}：{text}"


def test_the_scan_empty_state_still_warns_before_a_full_run():
    text = guide.EMPTY_STATES["scan"]
    assert "很久" in text and f"“{guide.CONSOLE_TRIAL_LABEL}”" in text, text


def test_empty_states_cover_exactly_the_known_kinds():
    assert set(guide.EMPTY_STATES) == {*EMPTY_KINDS, "kline"}


@pytest.mark.parametrize("kind, where", [
    ("backtest", f"上方的“{guide.CONSOLE_START['backtest']}”"), ("signal", f"右上角的“{guide.UPDATE_START}”"),
    ("scan", f"右上角的“{guide.UPDATE_START}”"), ("kline", f"右上角的“{guide.UPDATE_START}”")])
def test_empty_states_quote_the_button_that_is_really_on_the_page(kind, where):
    text = guide.EMPTY_STATES[kind]
    assert where in text, text
    assert "“开始”" not in text, f"{kind} 的空态还在引一个不存在的按钮: {text}"


def test_bar_help_says_default_settings_and_where_to_change_them():
    text = guide.BAR_START_HELP["backtest"]
    assert "默认" in text and "“任务控制台”" in text, text


def test_journal_table_hint_keeps_the_one_thing_people_get_wrong():
    hint = guide.TABLE_HINTS["journal"]
    assert "“保存修改”" in hint, hint
    assert "不会" in hint and "重算" in hint, hint
    assert "记录号" not in hint, "“改动按记录号定位”是实现上的保证，使用者用不上这句话"


def test_journal_table_hint_says_where_the_delete_button_is():
    hint = guide.TABLE_HINTS["journal"]
    assert "垃圾桶" in hint and "最前面" in hint and "确认" in hint, hint
    assert "勾" not in hint and "再保存" not in hint, hint


def test_the_delete_confirmation_copy_is_short_and_plain():
    assert guide.JOURNAL_DELETE_ASK.endswith("？")
    assert "一起保存" in guide.JOURNAL_DELETE_ALSO_SAVES.format(n=2)
    fading = guide.JOURNAL_DELETE_FADING.format(n=1)
    assert "换不回来" in fading and "“取消”" in fading and "“恢复上一版”" in fading, fading
    assert "“恢复上一版”" in guide.JOURNAL_DELETE_UNDO
    # 它会紧跟在“……就换不回来了”那句后面：不点名“这一条”，两句读着自相矛盾。
    assert guide.JOURNAL_DELETE_UNDO.startswith("这一条"), guide.JOURNAL_DELETE_UNDO
    assert (guide.JOURNAL_DELETE_CANCEL, guide.JOURNAL_DELETE_OK) == ("取消", "删除")
    for text in (guide.JOURNAL_DELETE_ASK, guide.JOURNAL_DELETE_ALSO_SAVES, guide.JOURNAL_DELETE_FADING,
                 guide.JOURNAL_DELETE_UNDO, guide.JOURNAL_DELETE_GONE):
        for banned in ("备份", ".bak", "trade_id", "记录号", "落盘", "写盘"):
            assert banned not in text, f"确认框里的话是给使用者看的，不该有“{banned}”: {text}"


def test_the_restore_confirmation_copy_is_short_and_plain():
    texts = [guide.JOURNAL_RESTORE_ASK, guide.JOURNAL_RESTORE_BACK, guide.JOURNAL_RESTORE_GONE,
             guide.JOURNAL_RESTORE_REVERTED, guide.JOURNAL_RESTORE_COLUMNS, guide.JOURNAL_RESTORE_LOSES,
             guide.JOURNAL_RESTORE_UNDO, guide.JOURNAL_RESTORE_SAME, guide.JOURNAL_RESTORE_UNREADABLE]
    assert guide.JOURNAL_RESTORE_ASK.endswith("？")
    assert "还没保存" in guide.JOURNAL_RESTORE_LOSES and "就没有了" in guide.JOURNAL_RESTORE_LOSES
    assert "再点一次" in guide.JOURNAL_RESTORE_UNDO and "“恢复上一版”" in guide.JOURNAL_RESTORE_UNDO
    for text in texts:
        for banned in ("备份", ".bak", "trade_id", "记录号", "落盘", "写盘", "覆盖"):
            assert banned not in text, f"确认框里的话是给使用者看的，不该有“{banned}”: {text}"


def test_the_save_button_no_longer_claims_to_delete():
    text = guide.JOURNAL_EDIT_HINT
    assert "删除" not in text and "勾" not in text, text
    assert "不会" in text and "重算" in text and "什么都没改时不会写入" in text, text


def test_journal_export_help_covers_both_buttons_and_says_what_gets_exported():
    assert set(guide.JOURNAL_EXPORT_HELP) == {"csv", "xlsx"}
    for text in guide.JOURNAL_EXPORT_HELP.values():
        assert "筛选" in text, f"没说导出的是筛选后的行: {text}"


def test_the_way_to_undo_is_explained_on_the_restore_button_itself():
    text = guide.JOURNAL_RESTORE_HELP
    assert "上一版" in text and "只留一版" in text and "再点一次" in text, text
    assert "记一笔" in text and "保存修改" in text and "删除" in text, text
    assert ".bak" not in text, text
    for gone in ("JOURNAL_BACKUP_NOTE", "JOURNAL_BACKUP_NOTE_EMPTY"):
        assert not hasattr(guide, gone), f"{gone}：表格下面那行常驻的灰字已经拿掉"
    assert "备份" in guide.JOURNAL_EXPORT_HELP["csv"], "“长期备份用导出”这半句挪到了导出按钮上"


def test_journal_filtered_line_says_what_was_filtered_and_how_many_are_left():
    text = guide.JOURNAL_FILTERED.format(shown=1, total=7, summary="类型 卖出")
    assert "1 / 7" in text and "类型 卖出" in text, text
    assert "导出" not in text, text


CONSOLE_CARDS = ("market_scan", "daily_signal", "backtest", "market_breadth")
WITH_RESULTS = CONSOLE_CARDS[:3]


def test_trial_limit_fact_is_the_runner_constant():
    assert guide.FACTS["trial_limit"] == str(jobs.TRIAL_LIMIT)


def test_every_console_card_has_a_start_label():
    assert set(guide.CONSOLE_START) == set(CONSOLE_CARDS)
    for name in CONSOLE_CARDS:
        assert guide.CONSOLE_START[name].startswith("开始"), guide.CONSOLE_START[name]


def test_the_console_cards_keep_no_always_on_explanation():
    assert not hasattr(guide, "CONSOLE_LEAD")


def test_the_help_dot_carries_what_the_card_face_no_longer_says():
    assert guide.FACTS["scan_minutes"] in guide.JOB_HELP["market_scan"]
    assert guide.FACTS["data_ready"] in guide.JOB_HELP["market_scan"]
    assert guide.FACTS["data_ready"] in guide.JOB_HELP["daily_signal"]
    assert guide.FACTS["backtest_seconds"] in guide.JOB_HELP["backtest"]
    assert "不产生今天的信号" in guide.JOB_HELP["backtest"], \
        "回测不在每日那条链上——这句是它单独成区的全部理由"


def test_trial_copy_names_the_real_limit_and_what_it_leaves_alone():
    n = guide.FACTS["trial_limit"]
    assert guide.CONSOLE_TRIAL_LABEL == f"试跑 {n} 只"
    assert "不会覆盖" in guide.CONSOLE_TRIAL_HELP, "试跑不覆盖同一天的全量结果，这句得说"
    assert f"“{guide.CONSOLE_TRIAL_LABEL}”" in guide.CONSOLE_FIRST_RUN


def test_copy_that_tells_you_what_to_click_quotes_the_real_button_labels():
    workflow = guide.section("workflow").body
    assert f"右上角的“{guide.UPDATE_START}”" in workflow
    assert f"右上角的“{guide.UPDATE_START}”" in guide.section("tasks").body
    assert f"“{guide.CONSOLE_TRIAL_LABEL}”" in workflow
    assert f"“{guide.CONSOLE_TRIAL_LABEL}”" in guide.EMPTY_STATES["scan"]
    assert f"“{guide.CONSOLE_TRIAL_LABEL}”" in guide.PARAM_HELP[("market_scan", "limit")]
    for name in WITH_RESULTS:
        assert f"“{guide.CONSOLE_RESULT}”" in guide.JOB_HELP[name], \
            f"{name} 的说明没指到卡片里那个结果折叠区"


def test_the_manual_lists_every_job_and_how_long_it_takes():
    for job in jobs.JOBS.values():
        assert f"**{job.label}**" in guide.section("tasks").body, job.label
        assert f"\n| {job.label}" in guide.section("workflow").body, job.label


def test_no_copy_points_at_the_button_that_left_the_home_page():
    for name, text in (_user_copy() | {"reference": REFERENCE}).items():
        assert "“更新收盘数据”" not in text and "“开始准备”" not in text, name


def test_no_copy_still_tells_you_to_type_the_trial_size_by_hand():
    for name, text in _user_copy().items():
        assert "填 300" not in text, f"{name} 还在教人手填试跑只数"


def test_copy_quotes_buttons_by_their_words_not_by_glyphs():
    for name, text in _user_copy().items():
        for glyph in ("▶", "⏹", "↻", "↶"):
            assert glyph not in text, f"{name} 里还在用字符 {glyph} 指代按钮"


def test_no_copy_still_quotes_a_button_called_just_start():
    for name, text in _user_copy().items():
        assert "“开始”" not in text, f"{name} 还在引一个叫“开始”的按钮"
    assert "“开始”" not in README + REFERENCE, "文档里还在引一个叫“开始”的按钮"


def test_scan_help_admits_the_first_run_takes_much_longer():
    for text in (guide.JOB_HELP["market_scan"], guide.CONSOLE_START_HELP["market_scan"]):
        assert "第一次" in text and guide.FACTS["scan_cold"] in text, text


def test_the_first_run_callout_only_says_what_to_click():
    text = guide.CONSOLE_FIRST_RUN
    assert f"“{guide.CONSOLE_TRIAL_LABEL}”" in text and len(text) < 40, text
    assert "比全量快" not in text and "比全量快" in guide.CONSOLE_TRIAL_HELP


def test_closing_the_browser_is_safe_is_said_on_the_stop_button():
    assert "关掉浏览器" in guide.CONSOLE_BACKGROUND_NOTE and "不会中断" in guide.CONSOLE_BACKGROUND_NOTE
    assert not hasattr(guide, "PIPELINE_MANUAL_NOTE"), "“人工步骤”那行后面的半句解释已经拿掉"


def test_the_stop_button_says_what_stopping_this_job_costs():
    for job in jobs.JOBS:
        assert guide.stop_help(job).startswith(guide.CONSOLE_BACKGROUND_NOTE), job
    assert "丢掉这趟已扫出的信号" in guide.stop_help("market_scan")
    assert "不会丢" in guide.stop_help("market_breadth") and "接着补" in guide.stop_help("market_breadth")
    assert guide.stop_help("backtest") == guide.stop_help("daily_signal") == guide.CONSOLE_BACKGROUND_NOTE
    assert set(guide.CONSOLE_STOP_NOTES) <= set(jobs.JOBS), "键得是真的任务名"


def test_console_start_help_covers_every_card():
    assert set(guide.CONSOLE_START_HELP) == set(CONSOLE_CARDS)
    assert guide.FACTS["scan_cold"] in guide.CONSOLE_START_HELP["market_scan"], "第一次要久得多，得说"
    assert f"“{guide.CONSOLE_OPTIONS}”" in guide.CONSOLE_START_HELP["market_scan"]
    assert "不产生今天的信号" in guide.CONSOLE_START_HELP["backtest"]
    assert guide.FACTS["breadth_first_run"] in guide.CONSOLE_START_HELP["market_breadth"], "第一次要久得多，得说"


def test_param_labels_carry_no_bracketed_explanations():
    for job in jobs.JOBS.values():
        for spec in job.params:
            assert "（" not in spec.label and "(" not in spec.label, f"{job.name}.{spec.name}: {spec.label}"
    assert guide.CONSOLE_PARAM_PLACEHOLDER[("market_scan", "limit")] == "留空 = 全量"
    assert "留空 = 全量" in guide.PARAM_HELP[("market_scan", "limit")], "细说仍在悬停说明里"


def test_copy_that_says_it_is_explained_in_the_log_says_where_the_log_is():
    where = f"“{guide.CONSOLE_LOG}”"
    for name, text in (("workflow", guide.section("workflow").body),
                       ("job_help", guide.JOB_HELP["daily_signal"]),
                       ("param_help", guide.PARAM_HELP[("daily_signal", "date")])):
        assert f"{where}里说明" in text, f"{name} 没说清日志在哪: {text}"
        assert "在日志里说明" not in text, f"{name} 还是只说“在日志里”: {text}"


def test_the_console_keeps_no_second_copy_of_the_flow():
    for gone in ("CONSOLE_FLOW", "CONSOLE_FLOW_NOTE", "CONSOLE_TOOLS_NOTE"):
        assert not hasattr(guide, gone), f"{gone} 已经没有任何页面在用"


IMPLEMENTATION_TOKENS = (r"config/", r"output/", r"data/", r"journal/", r"scripts/",
                         r"\.csv", r"\.yaml", r"\.json", r"\.parquet", r"\.bak",
                         r"--[a-z]", r"baostock", r"[Ss]treamlit", r"parquet",
                         r"v0\.", r"§")


def _user_copy() -> dict[str, str]:
    out = {f"section:{s.key}": s.body for s in guide.SECTIONS if s.key != "userdata"}
    out |= {f"title:{s.key}": s.title for s in guide.SECTIONS}
    out |= {f"flow:{i}": step for s in guide.SECTIONS for i, step in enumerate(s.flow)}
    out |= {f"lead:{p.key}": p.lead for p in guide.GUIDE_PAGES}
    out |= {f"job_help:{k}": v for k, v in guide.JOB_HELP.items()}
    out |= {f"param_help:{k}": v for k, v in guide.PARAM_HELP.items()}
    out |= {f"table_hint:{k}": v for k, v in guide.TABLE_HINTS.items()}
    out |= {f"empty:{k}": v for k, v in guide.EMPTY_STATES.items()}
    for name in dir(guide):
        if not name.isupper() or name.startswith("_") or name in ("FACTS", "REFERENCE_SECTION"):
            continue
        value = getattr(guide, name)
        if isinstance(value, str):
            out[name] = value
        elif isinstance(value, dict):
            out |= {f"{name}[{k}]": v for k, v in value.items() if isinstance(v, str)}
        elif isinstance(value, (tuple, list)):
            out |= {f"{name}[{i}]": v for i, v in enumerate(value) if isinstance(v, str)}
    out["pool_source_note:default"] = guide.pool_source_note(None)
    return out


def test_user_copy_scan_includes_dict_and_tuple_constants():
    copy = _user_copy()
    assert copy["HOME_HELP[above_ma]"] == guide.HOME_HELP["above_ma"]
    assert copy["HOME_THERMO_LABELS[limit_up]"] == guide.HOME_THERMO_LABELS["limit_up"]
    assert copy["HOME_STATE_TEXT[closed]"] == guide.HOME_STATE_TEXT["closed"]
    assert copy["HOME_COUNT_LABELS[0]"] == guide.HOME_COUNT_LABELS[0]


@pytest.mark.parametrize("token", IMPLEMENTATION_TOKENS)
def test_user_facing_copy_has_no_implementation_details(token):
    hits = {name: text for name, text in _user_copy().items() if re.search(token, text)}
    assert hits == {}, f"面板文案里出现了实现细节 {token!r}：{list(hits)}"


def _raw_asterisks(text: str) -> list[str]:
    """Markdown 认不出、会原样显示出来的 **：紧挨着字、里面又是标点开头（的**“更新”**），就认不出。"""
    def punct(ch):
        return unicodedata.category(ch)[0] in "PS"

    out, inside = [], False
    for m in re.finditer(r"\*\*", text):
        before, after = text[:m.start()][-1:] or " ", text[m.end():][:1] or " "
        opens = not after.isspace() and (not punct(after) or before.isspace() or punct(before))
        closes = not before.isspace() and (not punct(before) or after.isspace() or punct(after))
        if closes if inside else opens:
            inside = not inside
        else:
            out.append(text[max(0, m.start() - 8):m.end() + 8])
    return out


def test_bold_markers_never_show_up_as_asterisks():
    assert _raw_asterisks("点**“更新”**就行") and not _raw_asterisks("点“**更新**”就行，**马上**生效")
    hits = {name: bad for name, text in _user_copy().items() if (bad := _raw_asterisks(text))}
    assert hits == {}


def test_the_userdata_section_names_only_the_two_user_files():
    body = guide.section("userdata").body
    stripped = body
    for path in USER_FILES:
        stripped = stripped.replace(path, "")
    for token in ("config/", "output/", "data/", "journal/", ".csv", ".yaml", ".bak"):
        assert token not in stripped, f"“你的数据与备份”一节除那两个文件外还写了 {token!r}"


def test_no_copy_talks_about_the_document_itself():
    for name, text in _user_copy().items():
        for phrase in ("这一页讲", "上一版这里", "假话", "测试钉", "不是 bug"):
            assert phrase not in text, f"{name} 里还在讲文档自己：“{phrase}”"


def test_guide_module_does_not_import_streamlit():
    src = (ROOT / "app" / "guide.py").read_text(encoding="utf-8")
    assert "import streamlit" not in src, "guide.py 不该依赖 streamlit"


def test_guide_module_has_no_hardcoded_percentages_outside_facts():
    src = (ROOT / "app" / "guide.py").read_text(encoding="utf-8")
    facts_block = src.split("FACTS", 1)[1].split("\n}", 1)[0]
    outside = src.replace(facts_block, "")
    # 只查两位数以上的百分数：0.1% 这类是滑点、利率的说明，不是实测结论。
    strong = [m for m in re.findall(r"-?\d{2,}\.\d%", outside)]
    assert strong == [], f"正文里硬写了实测百分数（应走 FACTS）: {strong}"


def test_flow_renders_every_step_with_arrows_between():
    html = theme.flow(("扫描发现", "加入 universe", "信号跟踪跟踪卖出"))
    assert 'class="qd-flow"' in html
    assert html.count('class="qd-flow-step"') == 3
    assert html.count('class="qd-flow-arrow"') == 2, "三步之间应有两个箭头"


def test_flow_escapes_its_steps():
    assert "<b>" not in theme.flow(("<b>x</b>",))


def test_flow_of_one_step_has_no_arrow():
    assert "qd-flow-arrow" not in theme.flow(("只有一步",))


def test_flow_of_nothing_renders_nothing():
    assert theme.flow(()) == ""


@pytest.mark.parametrize("cls", ["qd-flow", "qd-flow-step", "qd-flow-arrow"])
def test_flow_classes_have_css_rules(cls):
    assert f".{cls} {{" in theme.CSS


import re as _re


def test_home_state_text_covers_every_state_enum():
    from quant.market.session import State
    assert set(guide.HOME_STATE_TEXT) == {s.value for s in State}


def test_home_help_covers_the_terms_on_the_page():
    for key in ("limit_up", "limit_down", "zb_rate", "max_lbc", "above_ma", "high_low"):
        assert 10 < len(guide.HOME_HELP[key]) < 200, key


def test_home_section_help_covers_the_three_blocks_that_used_to_carry_grey_text():
    assert set(guide.HOME_SECTION_HELP) == {"index", "dist", "trend"}
    assert "延迟" in guide.HOME_SECTION_HELP["index"]
    dist = guide.HOME_SECTION_HELP["dist"]
    assert "{sealed}" in dist and "23 档" in dist and "平盘" in dist, dist
    trend = guide.HOME_SECTION_HELP["trend"]
    assert "不含 ST" in trend and "上半幅" in trend and "下半幅" in trend and "50%" in trend, trend
    for gone in ("HOME_FOOTER", "HOME_BUCKET_NOTE", "HOME_TREND_CHART_NOTE", "HOME_SCOPE_TREND"):
        assert not hasattr(guide, gone), f"{gone}：那行常驻的灰字已经收进帮助圆点"


def test_the_trend_pill_only_says_which_day_the_data_is_from():
    assert guide.HOME_TREND_ASOF.format(day="2026-09-24") == "收盘数据截至 2026-09-24"


def test_above_ma_help_is_a_template_for_each_window():
    text = guide.HOME_HELP["above_ma"]
    assert "{n}" in text and "近 {n} 日" in text
    assert "近 60 日" in text.format(n=60)
    assert "小图" not in text and "虚线" not in text, "图表自带坐标轴与说明，帮助里不再讲小图"


def test_high_low_total_is_a_template():
    assert guide.HOME_HL_TOTAL.format(n=4922) == "共 4,922 只"


@pytest.mark.parametrize("name", [
    "HOME_MINE_FOUND", "HOME_ZB_COUNT", "HOME_HL_TOTAL", "SIGNALS_SCAN_COUNT", "SCORE_LEFT_OUT",
    "RUNS_TABLE_TITLE", "POOL_AS_OF", "POOL_FETCHED", "JOURNAL_SAME_PROBLEM", "JOURNAL_RESTORE_BACK",
    "JOURNAL_RESTORE_GONE", "JOURNAL_RESTORE_REVERTED", "JOURNAL_RESTORE_LOSES",
    "JOURNAL_DELETE_ALSO_SAVES", "JOURNAL_DELETE_FADING", "JOURNAL_LOG_COUNT", "JOURNAL_FILTERED",
    "JOURNAL_IMPORT_FRESH", "JOURNAL_IMPORT_BOOKED", "JOURNAL_IMPORT_BROKEN", "JOURNAL_IMPORT_SKIPPED",
    "JOURNAL_IMPORT_MORE", "JOURNAL_IMPORT_DO", "JOURNAL_IMPORT_DONE", "JOURNAL_IMPORT_UNSAVED",
])
def test_a_count_that_can_pass_a_thousand_is_written_with_separators(name):
    counts = {"n": 12345, "signals": 12345, "stocks": 12345, "shown": 12345, "total": 12345}
    words = {"reasons": "", "day": "", "message": "", "summary": "", "what": ""}
    assert "12,345" in getattr(guide, name).format(**counts, **words), name


def test_every_reason_a_signal_was_left_out_counts_with_separators():
    for key, text in guide.SCORE_REASONS.items():
        assert "12,345 条" in text.format(n=12345, days=20), key


def test_trend_chart_copy_exists():
    assert guide.HOME_TREND_SPAN_LABEL == "显示最近"
    assert not hasattr(guide, "HOME_RECENT_DAYS") and not hasattr(guide, "HOME_ABOVE_MA_NOTE"), "小图的注脚常量已删"


def test_breadth_job_help_says_which_page_uses_it_and_has_no_stray_space():
    text = guide.JOB_HELP["market_breadth"]
    assert "需要 约" not in text, "FACTS 值自带“约”，前面不能再有空格"
    assert "首页的“趋势宽度”" in text, text


def test_every_help_text_renders_cleanly_in_a_help_dot():
    texts = list(guide.JOB_HELP.values()) + list(guide.HOME_HELP.values())
    texts += [v.format(sealed=guide.HOME_SEALED_CLOSE) for v in guide.HOME_SECTION_HELP.values()]
    texts += list(guide.TABLE_HINTS.values()) + [guide.JOURNAL_PNL_HINT]
    texts += [guide.JOURNAL_REPORT_INTRO, guide.JOURNAL_OUTSIDE_POOL_HELP, guide.JOURNAL_WEIGHTS_HELP]
    texts += [guide.STOP_BREACH_HELP, guide.PRICES_HELP]
    for t in texts:
        html = theme.help_dot(t, wide=True)
        assert "**" not in html and "\n" not in html, t[:24]
        assert html.count("<b>") == html.count("</b>"), t[:24]


HOME_FORBIDDEN = ("今天", "今日")


def test_home_copy_never_says_today():
    texts = {name: getattr(guide, name) for name in dir(guide) if name.startswith("HOME_")}
    texts["job_help:market_breadth"] = guide.JOB_HELP["market_breadth"]
    flat = {}
    for name, v in texts.items():
        if isinstance(v, str):
            flat[name] = v
        elif isinstance(v, dict):
            flat |= {f"{name}[{k}]": s for k, s in v.items() if isinstance(s, str)}
    for name, text in flat.items():
        for w in HOME_FORBIDDEN:
            assert w not in text, f"{name} 里出现了“{w}”：{text!r}"


def test_breadth_facts_reference_the_single_source():
    from quant import market
    assert guide.FACTS["breadth_ready"] == market.BREADTH_READY.strftime("%H:%M")
    assert "分钟" in guide.FACTS["breadth_first_run"]


def test_the_report_page_intro_keeps_every_limit_the_expander_used_to_state():
    intro = guide.JOURNAL_REPORT_INTRO
    for fragment in ("按你记的账", "不是券商数据", "配股", "股数调整", "税务", "佣金"):
        assert fragment in intro, f"页名后面的圆点里缺“{fragment}”"
    assert "行情" in guide.JOURNAL_PNL_HINT and "不按 0 算" in guide.JOURNAL_PNL_HINT
    assert "行情" not in intro, "行情那一条在仪表盘的圆点里，这里再说就是同屏第二遍"
    html = theme.help_dot(intro, wide=True)
    assert html.count("<li>") == 2 and html.count("<p>") == 2, html
    assert not hasattr(guide, "JOURNAL_LIMITS"), "折叠区用的那段话已经没有人用了，别留着"


def test_the_stray_holding_line_is_short_and_explains_itself_in_the_dot():
    line = guide.JOURNAL_OUTSIDE_POOL.format(names="美的集团（000333）")
    assert line == "美的集团（000333）不在信号池里，收不到卖出信号。加进去之后，也要策略自己先持有、再转为空仓才会报。"
    tip = guide.JOURNAL_OUTSIDE_POOL_HELP
    assert "信号跟踪" in tip and "信号池" in tip and "可以不管" in tip
    assert guide.JOURNAL_OUTSIDE_POOL_LINK == "去信号池" and guide.JOURNAL_FIX_LINK == "去记账"


def test_the_report_page_tips_explain_two_lots_without_the_word_lot():
    closings, dashboard = guide.TABLE_HINTS["closings"], guide.JOURNAL_PNL_HINT
    for word in ("批次", "配对", "告警", "吃掉"):
        assert word not in closings and word not in dashboard, word
    assert "分两次买进" in closings and "两行" in closings
    assert "分两次买进" in dashboard and "算两笔" in dashboard
    assert "买入记录号" in closings, "那一列的名字还得对得上表头"
    assert "页面最上方" in closings, "账上找不到买入的那部分列在哪，要指对地方"
    assert guide.JOURNAL_SAME_PROBLEM.format(message="某句话。", n=2) == "某句话。（这样的记录有 2 笔）"


def test_the_weight_forms_are_named_in_chinese_and_bars_come_first():
    assert list(guide.JOURNAL_WEIGHTS_FORMS.items()) == [("bars", "占比条"), ("donut", "环形图")]
    assert guide.JOURNAL_WEIGHTS_TITLE == "持仓占比（按市值）"
    assert guide.JOURNAL_WEIGHTS_OTHERS.format(n=3) == "其他 3 只"
    assert guide.JOURNAL_WEIGHTS_BY_COST == "按成本"


def test_the_weights_dot_explains_both_forms_and_the_cost_flag():
    tip = guide.JOURNAL_WEIGHTS_HELP
    for name in guide.JOURNAL_WEIGHTS_FORMS.values():
        assert f"**{name}**" in tip, name
    assert "不超过六只时一只一块" in tip and "前五只" in tip and "其他" in tip, \
        "正好六只时是六块都画（第六只不并），别写成“最多画五只”"
    assert guide.JOURNAL_WEIGHTS_BY_COST in tip and "成本" in tip and "虚高" in tip
    html = theme.help_dot(tip, wide=True)
    assert html.count("<li>") == 2 and "**" not in html
