# tests/test_guide.py — v0.2.1 M3「使用说明」页与就地帮助的**文案层**（纯字符串，无 UI）
#
# 这个文件守的是一条纪律：**说明里的每个数字都必须是实测的**。
# 说明页要讲"两个策略都跑输躺平"这种结论，编错一个百分点，用户就会照着一个不存在的
# 事实做判断——比崩页更糟（崩页看得见，假数字看不见）。做法是：
#   1. 所有数字集中在 guide.FACTS 一个字典里，正文只能通过它取值（不许就地硬写）；
#   2. 每个值都必须在参考手册 docs/reference.md 里逐字出现（它是维护中的事实来源；
#      2026-12-23 之前这些内容写在 README.md 里，README 现在只是简介）；
#   3. 回测那几项还要落在参考手册**既有**的实测表格一节里——那一节不是本里程碑写的，
#      所以这条断言不是自说自话；
#   4. "回撤只有约 1/3" 这类**推导出来的**结论按数值验算，将来换数据池时会自己红。
import ast
import importlib.util
import re
import sys
from pathlib import Path

import pytest

from quant.runner import jobs

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")

def _load(name: str, filename: str):
    """按路径加载 app/ 下的模块（app/ 不是包，只有 `streamlit run` 会把它放进
    sys.path）。**必须先塞进 sys.modules 再 exec**：guide.py 里用了 @dataclass，
    而 dataclasses 会去 sys.modules 里回查 cls.__module__ 解析类型注解，
    没注册就直接 AttributeError: 'NoneType' object has no attribute '__dict__'。"""
    spec = importlib.util.spec_from_file_location(name, ROOT / "app" / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


guide = _load("qd_guide", "guide.py")
theme = _load("qd_theme_guide", "theme.py")


def _reference_section(title: str) -> str:
    """取参考手册中某个标题（## 或 ###）到下一个同级/更高级标题之间的正文。
    与 tests/test_dashboard_control_bar.py 同一个解析口径。"""
    lines = REFERENCE.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("#") and title in ln]
    assert starts, f"参考手册缺少「{title}」一节"
    i = starts[0]
    level = len(lines[i]) - len(lines[i].lstrip("#"))
    for j in range(i + 1, len(lines)):
        head = lines[j]
        if head.startswith("#") and (len(head) - len(head.lstrip("#"))) <= level:
            return "\n".join(lines[i + 1:j])
    return "\n".join(lines[i + 1:])


def _all_text() -> str:
    """说明页正文 + 全部就地帮助文案，拼成一整块用于全局断言。"""
    parts = [s.title for s in guide.SECTIONS] + [s.body for s in guide.SECTIONS]
    parts += [step for s in guide.SECTIONS for step in s.flow]
    parts += list(guide.JOB_HELP.values())
    parts += list(guide.PARAM_HELP.values())
    parts += list(guide.TABLE_HINTS.values())
    parts += list(guide.EMPTY_STATES.values())
    # 信号池页候选清单的代价（v0.2.2 M3 §3.4；"改了什么时候生效"那句并进了 TABLE_HINTS）。
    parts += [guide.POOL_LOAD_HINT]
    parts += [p.lead for p in guide.GUIDE_PAGES]
    parts += [v for name in dir(guide) if name.startswith("HOME_")
              for v in ([getattr(guide, name)] if isinstance(getattr(guide, name), str)
                        else list(getattr(guide, name).values()) if isinstance(getattr(guide, name), dict) else [])]
    return "\n".join(parts)


# ================================================================ 数字纪律

def test_facts_is_not_empty():
    """下面几条断言全靠遍历 FACTS，空字典会让它们变成永远通过的空跑。"""
    assert len(guide.FACTS) >= 15, f"FACTS 只有 {len(guide.FACTS)} 项，像是被清空了"


@pytest.mark.parametrize("key", sorted(guide.FACTS))
def test_every_fact_appears_verbatim_in_the_reference(key):
    """说明页与参考手册不许各说一套。改了参考手册的实测数字，这条会立刻红，
    提醒你同步说明页（反过来也一样）。"""
    value = guide.FACTS[key]
    assert value in REFERENCE, (
        f"FACTS[{key!r}] = {value!r} 在 docs/reference.md 里找不到——"
        f"要么数字是编的，要么参考手册该同步更新了")


@pytest.mark.parametrize("key", sorted(guide.FACTS))
def test_every_fact_is_actually_used_in_the_copy(key):
    """FACTS 不是摆设：留着没人用的「事实」会慢慢腐烂成假数字。"""
    assert guide.FACTS[key] in _all_text(), \
        f"FACTS[{key!r}] = {guide.FACTS[key]!r} 定义了却没在任何文案里用到"


BACKTEST_FACTS = ("ma_total", "ma_cagr", "ma_dd", "ma_sharpe", "ma_trades",
                  "dc_total", "dc_cagr", "dc_dd", "dc_sharpe", "dc_trades",
                  "hold_total", "hold_cagr", "hold_dd",
                  "csi300_total", "csi300_cagr", "csi300_dd",
                  "backtest_start", "backtest_end", "capital", "universe_n",
                  # —— v0.4 当前默认口径（三策略 + 双叠加层）与叠加层归因（M4）。
                  #    基线那组永不重算；这组随"真实重跑"更新，两套都得钉在
                  #    参考手册「① 回测」一节里，防止说明页与参考手册各说一套。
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
    """回测那几项必须落在参考手册**既有**的「① 回测」一节里（含实测结果表格）。
    那一节不是本里程碑写的，所以这条不是自说自话——真在跟一份独立的记录对账。"""
    section = _reference_section("① 回测")
    assert guide.FACTS[key] in section, \
        f"FACTS[{key!r}] = {guide.FACTS[key]!r} 不在参考手册的回测实测一节里"


SCAN_FACTS = ("scan_pool", "scan_seconds", "scan_minutes", "scan_signals",
              "liquidity_floor", "backtest_seconds")


@pytest.mark.parametrize("key", SCAN_FACTS)
def test_runtime_facts_come_from_the_reference_guide_section(key):
    """扫描池大小、实测耗时这些数字来自真实运行日志，落在参考手册的说明页一节。"""
    section = _reference_section(guide.REFERENCE_SECTION)
    assert guide.FACTS[key] in section, \
        f"FACTS[{key!r}] = {guide.FACTS[key]!r} 不在参考手册「{guide.REFERENCE_SECTION}」一节里"


def _pct(text: str) -> float:
    m = re.fullmatch(r"(-?[\d.]+)%", text)
    assert m, f"{text!r} 不是百分数字面量"
    return float(m.group(1))


def test_both_strategies_really_do_lose_to_buy_and_hold():
    """说明页写着"两个策略都大幅跑输躺平"。这是**推导出来的**结论，
    换测试池/换数据之后可能不再成立——那时这条断言会红，逼人改文案而不是留着假话。
    v0.4 口径（三策略 + 叠加层）跑输得更狠，一并验算。"""
    hold = _pct(guide.FACTS["hold_total"])
    for key in ("ma_total", "dc_total"):
        assert _pct(guide.FACTS[key]) < hold, \
            f"{key} 已经不再跑输等权买入持有（{guide.FACTS[key]} vs {guide.FACTS['hold_total']}）"
    v4_hold = _pct(guide.FACTS["v4_hold_total"])
    for key in ("v4_ma_total", "v4_dc_total", "v4_ts_total"):
        assert _pct(guide.FACTS[key]) < v4_hold, \
            f"{key} 已经不再跑输等权买入持有（{guide.FACTS[key]} vs {guide.FACTS['v4_hold_total']}）"


def test_the_drawdown_is_really_about_one_third():
    """同理验算"回撤只有它的约 1/3"。落在 1/5 ~ 1/2 之间才说得上"约 1/3"。
    v0.4 口径的三个回撤同样落在这个带内（0.35 ~ 0.43），文案沿用同一句话。"""
    hold = abs(_pct(guide.FACTS["hold_dd"]))
    for key in ("ma_dd", "dc_dd"):
        ratio = abs(_pct(guide.FACTS[key])) / hold
        assert 0.2 <= ratio <= 0.5, \
            f"{key} 的回撤是躺平的 {ratio:.0%}，「约 1/3」这句话该改了"
    v4_hold = abs(_pct(guide.FACTS["v4_hold_dd"]))
    for key in ("v4_ma_dd", "v4_dc_dd", "v4_ts_dd"):
        ratio = abs(_pct(guide.FACTS[key])) / v4_hold
        assert 0.2 <= ratio <= 0.5, \
            f"{key} 的回撤是躺平的 {ratio:.0%}，回撤对比的文案该改了"


def test_the_overlay_attribution_table_is_self_consistent():
    """归因表的核心结论是**推导**出来的，逐条验算，防止哪次重跑后文案变成假话：

    1. 双开 < 无叠加层（"叠加层在这个池子上是纯代价"）——三个策略都成立才许这么写；
    2. tsmom 的"只开止损"是全表最小值（"对慢信号是灾难"那段的数字支撑）；
    3. donchian 的"只开止损"≈ 无叠加层（差距 < 2 个百分点，"止损对它几乎无感"）。
    """
    for s in ("ma", "dc", "ts"):
        both, base = _pct(guide.FACTS[f"v4_{s}_total"]), _pct(guide.FACTS[f"v4_{s}_base"])
        assert both < base, \
            f"{s}: 双开（{both}%）不再低于无叠加层（{base}%），「纯代价」的文案该改了"
    all_cells = [_pct(guide.FACTS[f"v4_{s}_{c}"])
                 for s in ("ma", "dc", "ts") for c in ("base", "gate", "stop")]
    assert _pct(guide.FACTS["v4_ts_stop"]) == min(all_cells), \
        "tsmom 只开止损不再是全表最小，「对慢信号是灾难」的文案该改了"
    dc_gap = abs(_pct(guide.FACTS["v4_dc_stop"]) - _pct(guide.FACTS["v4_dc_base"]))
    assert dc_gap < 2.0, \
        f"donchian 开止损与否差了 {dc_gap:.1f} 个百分点，「几乎无感」的文案该改了"


def test_the_honest_conclusion_is_actually_written_down():
    """§3.1 第 4 条要求"如实写明实测结论"。最容易的偷懒是只列表格不下结论。"""
    body = guide.section("metrics").body
    assert "跑输" in body, "回测指标一节没写「跑输」这个结论"
    assert "1/3" in body, "没写「回撤只有约 1/3」这个另一面"
    assert "不是算错" in body, "没说明这是如实结果而不是算错"
    assert "蓝筹" in body and "趋势跟随" in body, "没解释为什么（长牛蓝筹对趋势跟随最不利）"


def test_scan_help_warns_that_same_sector_signals_are_one_bet():
    """§3.1 第 3 条点名要讲的陷阱：同板块多只信号本质是同一笔押注。
    机械规则完全不知道行业，用户全买就是把仓位押在一个 beta 上。"""
    body = guide.section("scan").body
    assert "板块" in body, "扫描一节没讲同板块信号是同一笔押注"
    assert "amount_ratio_20d" in body or "放量倍数" in body
    assert "假突破" in body, "没讲清放量倍数为什么比涨跌幅值得看"


def test_scan_section_ranks_volume_ratio_above_pct_chg():
    """§3.1 第 3 条的重点：amount_ratio_20d 比 pct_chg 更值得看。
    两列都提到了但没说清优先级，等于没讲。"""
    body = guide.section("scan").body
    assert "涨跌幅" in body and "放量倍数" in body
    assert "最低" in body or "低于" in body, \
        "没说明涨跌幅的参考价值低于放量倍数"


# ================================================================ 八个小节（§3.1）

# 2026-09-05：「自定义策略」一节搬到 docs/custom-strategy.md（写代码的说明不进面板），
# 面板正文剩九节。
EXPECTED_SECTIONS = ("tasks", "workflow", "scan", "metrics", "strategies",
                     "limits", "userdata", "safety", "cli")

# 分页表来自 v0.5.0 设计 §5（哪一页装哪几节）。**必须单独钉一张字面量表**：
# 把某一节挪到相邻页时全局顺序不变，import 期的并集校验与 test_dashboard_guide
# 里那个 zip 都察觉不到——只有这张表能。分页依据是引用关系不是字数：
# strategies 引用 metrics 的归因表，拆开就成断链。
EXPECTED_PAGE_SECTIONS = {
    "guide": ("tasks", "workflow", "scan"),
    "guide_metrics": ("metrics", "strategies"),
    "guide_limits": ("limits", "userdata", "safety", "cli"),
}


def test_the_guide_pages_carry_exactly_the_designed_sections():
    assert {p.key: p.section_keys for p in guide.GUIDE_PAGES} == EXPECTED_PAGE_SECTIONS


def test_the_guide_page_is_the_first_one_and_keeps_the_old_url():
    """手册的第一页仍是「使用说明」，url_path 仍是 guide——老书签与文档里到处写的
    那个名字（2026-09-05 起它不再是落地页，但页序与地址都不动）。"""
    first = guide.GUIDE_PAGES[0]
    assert first.key == "guide" and first.url_path == "guide"


def test_only_the_page_holding_the_safety_section_carries_the_warning():
    """全手册恰好一节 emphasis，它必须落在某一页上（不能被分页漏掉）。"""
    emphasized = [s.key for s in guide.SECTIONS if s.emphasis]
    assert emphasized == ["safety"]
    owner = [p.key for p in guide.GUIDE_PAGES if "safety" in p.section_keys]
    assert owner == ["guide_limits"], owner


def test_the_sections_of_the_spec_are_all_there_in_order():
    """§3.1 定的八节，顺序是设计过的（先讲是什么，再讲怎么读，最后安全与命令行）。
    v0.3.2 在「已知局限」与「安全提示」之间插入「你的数据在哪」——它讲的是
    "哪些文件是你的、不进 git、备份在哪"，与紧随其后的安全提示是同一类话题。
    v0.4.0 在「策略对比」之后插入过「自定义策略」，2026-09-05 搬去 docs/（写代码的
    说明不进面板）。"""
    assert tuple(s.key for s in guide.SECTIONS) == EXPECTED_SECTIONS


@pytest.mark.parametrize("key", EXPECTED_SECTIONS)
def test_every_section_has_a_title_and_a_body(key):
    sec = guide.section(key)
    assert sec.title.strip(), f"{key} 没有标题"
    assert len(sec.body.strip()) > 80, f"{key} 的正文太短，像是占位符: {sec.body!r}"


def test_section_lookup_rejects_an_unknown_key():
    """key 是测试与面板共用的定位手段，拼错必须响亮失败而不是静默返回 None
    （那会在面板上渲染出一片空白，谁都注意不到）。"""
    with pytest.raises(KeyError):
        guide.section("no-such-section")


def test_the_task_section_draws_the_closed_loop():
    """§3.1 第 1 条要求配一张闭环图：扫描发现 → 加入 universe → 信号跟踪跟踪卖出。"""
    flow = guide.section("tasks").flow
    assert len(flow) >= 3, f"闭环图至少要三步，实际 {flow}"
    joined = " ".join(flow)
    assert "扫描" in joined and "信号池" in joined and "信号" in joined, flow


def test_the_task_section_spells_out_who_watches_the_sell_side():
    """最容易踩的坑：扫描报了 BUY，人买了，票没进信号池，从此没人管卖出。
    用使用者的词「信号池」，不用内部键 universe（2026-09-05）。"""
    body = guide.section("tasks").body
    assert "信号池" in body and "universe" not in body
    assert "卖出" in body, "没讲清卖出信号只对信号池里的票有效"


def test_the_workflow_section_says_to_wait_for_the_close():
    """收盘前跑必然失败（baostock 当日数据约 17:30 后才更新）。
    这是新用户第一次一定会撞的墙，工作流一节必须写在最前面。"""
    body = guide.section("workflow").body
    assert guide.FACTS["data_ready"] in body, "工作流没写「17:30 之后才有当日数据」"


def test_the_workflow_section_tells_how_long_things_take():
    """§3.2：空态与工作流都要给预计耗时，否则用户会以为面板卡死了。"""
    body = guide.section("workflow").body
    for key in ("scan_minutes", "backtest_seconds"):
        assert guide.FACTS[key] in body, f"工作流一节没给 {key} 的耗时"


def test_the_strategy_section_contrasts_both_built_ins():
    """§3.1 第 5 条：双均线（看相对位置、不看量、迟钝）vs 唐奇安（看突破、
    必须放量、反应快、出场急）。只列参数不讲性格就等于没写。"""
    body = guide.section("strategies").body
    for word in ("双均线", "唐奇安", "突破", "放量"):
        assert word in body, f"策略对比一节缺「{word}」"
    assert guide.FACTS["ma_trades"] in body and guide.FACTS["dc_trades"] in body, \
        "没用交易次数说明「一个迟钝一个急躁」"


def test_the_strategy_section_marks_the_evidence_strength():
    """v0.4.0 M3（设计 §3.2）：对比表要**标注证据强度**——时序动量 ★★★，
    双均线与唐奇安是经典教学样品。

    这不是排版讲究：三个策略并排列出来，用户默认会以为它们地位相同，
    于是把"教科书上有"当成"有效"。同一节还要写明为什么 MACD/KDJ/RSI 不做，
    否则"少了功能"与"故意不做"分不开。
    """
    body = guide.section("strategies").body
    assert "证据强度" in body, "策略对比表没有证据强度这一行"
    assert "★★★" in body, "没标出时序动量的证据强度最强"
    assert "教学样品" in body, "没说清双均线与唐奇安只是经典教学样品"
    for absent in ("MACD", "KDJ", "RSI"):
        assert absent in body, f"没交代为什么不做 {absent}"


def test_the_limits_section_lists_the_five_named_approximations():
    """§3.1 第 6 条点名的五项：涨跌停近似、除权按分红再投资、夏普 rf=0、
    沪深300 不含分红、扫描池仅主板非 ST。"""
    body = guide.section("limits").body
    for word in ("涨跌停", "分红再投资", "无风险利率", "沪深300", "主板"):
        assert word in body, f"已知局限一节缺「{word}」"


def test_the_safety_section_is_a_block_of_its_own():
    """§3.1 第 7 条：安全提示单独成块、醒目。emphasis=True 让面板用 st.warning 渲染。"""
    safety = guide.section("safety")
    assert safety.emphasis is True, "安全提示必须单独成块（面板据此走 st.warning）"
    assert [s.key for s in guide.SECTIONS if s.emphasis] == ["safety"], \
        "只有安全提示该醒目；到处都是警告框等于没有警告"


def test_the_safety_section_forbids_exposing_the_panel():
    """面板能执行本机命令，暴露到局域网就等同于挂了个远程命令执行接口。
    2026-09-05 起这一节面向使用者：说"只在本机用、别暴露到局域网"，命令行开关与
    lsof 证据留在参考手册；免责声明也在这块里。"""
    body = guide.section("safety").body
    assert "局域网" in body and "本机" in body, body
    assert "投资建议" in body, "免责声明也该在这块里"


def test_the_safety_section_does_not_call_the_factory_default_safe():
    """v0.2.1 M3 实跑纠正的一处**假话**：原文案写着"streamlit run 默认只监听本机，
    保持默认即可"，实测出厂默认监听所有网卡（*:8501）。v0.5.0 起本仓库用
    .streamlit/config.toml 把默认绑到 127.0.0.1，所以现在可以说"从项目根目录启动就只
    监听本机"，但必须点明那是**本仓库的配置、不是出厂默认**，不许再写回那句假话。
    """
    body = guide.section("safety").body
    assert "出厂默认" in body, "没点明「只监听本机」是本仓库的配置而非出厂默认"
    for lie in ("默认只监听本机", "保持默认即可"):
        assert lie not in body, f"安全提示又写回了那句假话「{lie}」"


def test_no_user_facing_copy_claims_the_default_bind_is_safe():
    """同一句假话不许从别处复活。

    只查**渲染给用户看的字符串**（面板走 AST 取字面量、README 与参考手册取正文行）：
    注释与"这里原先写着 X，实测是假话"这种勘误说明必须允许存在，
    否则下一个人不知道为什么要写得这么啰嗦，很容易"精简"回去。
    """
    literals = [n.value for n in ast.walk(
        ast.parse((ROOT / "app" / "dashboard.py").read_text(encoding="utf-8")))
        if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    for lie in ("默认只监听本机", "保持默认即可"):
        assert [s for s in literals if lie in s] == [], \
            f"面板文案里还留着那句假话「{lie}」"
        # README 与参考手册里只允许出现在"原先写着……是假话"那句勘误里
        for line in (README + "\n" + REFERENCE).splitlines():
            if lie in line:
                assert "假话" in line, f"文档里有一处没标注勘误的「{lie}」: {line}"


# ---------------------------------------------------------------- 你的数据在哪（v0.3.2 §5）
#
# 这一节是本次改动的**用户可见面**：两份用户数据被移出版本控制之后，用户必须知道
# 它们在哪、不受 git 保护、备份在哪、换机器怎么带走。不写清楚的后果很具体：
# 换电脑时只 clone 了仓库，以为"东西都在"，结果一笔交易记录都没有。

#: 使用者要认识的两个文件——也是面板正文里**唯一**允许出现的文件路径（2026-09-05）：
#: "换电脑要拷什么"的答案本身就是路径。备份文件不在此列：它由「恢复上一版」按钮代劳。
USER_FILES = ("journal/trades.csv", "config/universe.local.yaml")


def test_the_userdata_section_names_the_two_files_that_belong_to_the_user():
    """两个路径都要出现在正文里：日志、本地信号池。少写一个，用户换电脑时就会漏带一个。"""
    body = guide.section("userdata").body
    for path in USER_FILES:
        assert path in body, f"「你的数据与备份」一节没提到 {path}"
    assert ".bak" not in body, "备份文件名不该再要求使用者认识——有「恢复上一版」按钮"


def test_the_userdata_section_says_these_files_are_not_in_git():
    """"git 历史等于免费撤销"这条自 v0.3.2 起对这两份文件**不再成立**。
    用户必须知道，否则他会继续指望一个不存在的安全网。"""
    body = guide.section("userdata").body
    assert "版本控制" in body or "git" in body, body
    assert "备份" in body, "没说清撤销靠的是 .bak 备份（不再是 git 历史）"


def test_the_userdata_section_tells_you_how_to_move_to_a_new_machine():
    """§5（E）点名要有这一条：换机器时把哪几个文件拷过去。"""
    body = guide.section("userdata").body
    assert "新机器" in body or "换机器" in body or "换电脑" in body, body
    assert "拷" in body or "复制" in body, body


def test_the_userdata_section_mentions_the_default_pool_without_naming_its_file():
    """删掉本地池子文件就回到默认池子——这一点要说；但默认池子存在哪个文件是
    实现细节（参考手册「你的数据在哪」有），面板正文里不出现（2026-09-05）。"""
    body = guide.section("userdata").body
    assert "默认池子" in body, body
    assert "settings.yaml" not in body, body


@pytest.mark.parametrize("lie", ["写进 config/settings.yaml",
                                 "写入 config/settings.yaml",
                                 "写进 `config/settings.yaml`",
                                 "写入 `config/settings.yaml`"])
def test_no_copy_still_claims_the_pool_is_written_to_settings_yaml(lie):
    """v0.3.2 起面板写的是本地覆盖文件。任何还说"改动写进 settings.yaml"的文案
    都是**假话**——照它做（比如手改 settings.yaml 的 universe 期待生效）不会有任何
    效果，也不会有任何报错。同 v0.2.1 那次"默认绑定是安全的"勘误一个套路：
    渲染给用户看的字符串里一处都不许留。

    只查字符串字面量（走 AST）与 README、参考手册的正文，不查注释——注释里解释
    "以前写的是 settings.yaml，现在改了"是正当的。
    """
    hits = [s for s in _app_copy_literals() if lie in s]
    assert hits == [], f"面板文案里还有一处「{lie}」（已经不是事实）：{hits}"
    for line in (README + "\n" + REFERENCE).splitlines():
        assert lie not in line, f"文档里还有一处「{lie}」：{line}"


def _app_copy_literals() -> list[str]:
    """app/ 里所有**渲染给用户看的**字符串字面量（docstring 除外）。

    docstring 要排除：注释与 docstring 里解释"v0.3.2 之前写的是 settings.yaml、
    现在改成本地文件"是正当的，那是给维护者看的。
    每个文件**只 parse 一次**——分两次 parse 的话 `id()` 分属两棵不同的树，
    docstring 一个都排除不掉，测试会变成"永远通过"。
    """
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
    """上一条的自检：docstring 排除逻辑一旦失效（例如两次 parse 导致 id 全不匹配），
    那条断言就会开始扫 docstring 里的勘误说明并**误红**；反过来，若它把所有字面量
    都当 docstring 排除掉，那条断言就变成永远通过。两个方向都要有个哨兵。"""
    literals = _app_copy_literals()
    assert any(guide.JOURNAL_EMPTY == s for s in literals), \
        "连 JOURNAL_EMPTY 都没扫到：字面量收集坏了，那条勘误断言已经是空跑"
    assert not any(s.startswith("信号池的读写编排") for s in literals), \
        "app/pool.py 的模块 docstring 没被排除：docstring 过滤失效了"


def test_the_reference_has_the_same_userdata_section():
    """参考手册是面板之外讲这件事的地方（新机器上面板还没起来的时候，能看的只有文档）。
    面板里写了而手册没写，等于对着一个打不开面板的人说"看面板"。"""
    section = _reference_section("你的数据")
    for path in ("journal/trades.csv", "journal/trades.csv.bak",
                 "config/universe.local.yaml"):
        assert path in section, f"参考手册的「你的数据」一节没提到 {path}"
    assert "版本控制" in section, section
    assert "新机器" in section or "换机器" in section, section


def test_the_cli_section_points_at_the_readme_instead_of_listing_commands():
    """2026-09-05 起面板不再教命令行：具体命令在参考手册（README 里有链接），这一节只说"等价、去哪看"。"""
    body = guide.section("cli").body
    assert "等价" in body, "没说明命令行与按钮等价"
    assert "README" in body, "没说命令去哪看"
    for script in ("run_market_scan.py", "run_daily_signal.py", "run_backtest.py", "run_dashboard.py"):
        assert script not in body, f"命令行一节不该再列脚本名 {script}"


def test_the_cli_section_warns_that_terminal_jobs_dodge_the_mutex():
    """命令行起的任务面板看不见、也不受"同时只跑一个"保护，两边会互相踢掉数据连接
    ——这是真会踩的坑。用使用者的话说，不提 baostock。"""
    body = guide.section("cli").body
    assert "看不见" in body and "同时只跑一个" in body, body
    assert "baostock" not in body, body


# ================================================================ 就地帮助（§3.2）

def test_every_job_has_its_help_text():
    """每个任务一段就地说明（控制台卡片标题旁的圆点、首页按钮的悬停提示）。
    JOBS 里加了新任务却忘了写说明，这条会红。"""
    assert set(guide.JOB_HELP) == set(jobs.JOBS), \
        f"JOB_HELP 与 JOBS 不一致: {set(guide.JOB_HELP) ^ set(jobs.JOBS)}"


@pytest.mark.parametrize("name", sorted(jobs.JOBS))
def test_job_help_answers_all_four_questions(name):
    """§3.2：这个任务做什么、大概多久、产物在哪。参数含义由 PARAM_HELP 分别回答。"""
    text = guide.JOB_HELP[name]
    assert len(text.strip()) > 60, f"{name} 的帮助太短: {text!r}"
    assert "**结果在哪**" in text, f"{name} 的帮助没说结果在哪看"
    assert "output/" not in text, f"{name} 的帮助不该写产物路径（实现细节）"
    assert "**多久**" in text, f"{name} 的帮助没说大概多久"
    assert "**做什么**" in text, f"{name} 的帮助没说这个任务做什么"


def test_every_param_of_every_job_has_a_tooltip():
    """参数控件的 help=。加了新参数忘了写 tooltip，这条会红——
    一个没有解释的 `--limit` 输入框，用户只能猜。"""
    expected = {(job.name, p.name) for job in jobs.JOBS.values() for p in job.params}
    assert set(guide.PARAM_HELP) == expected, \
        f"PARAM_HELP 与参数 schema 不一致: {set(guide.PARAM_HELP) ^ expected}"


@pytest.mark.parametrize("key", sorted(
    {(job.name, p.name) for job in jobs.JOBS.values() for p in job.params}))
def test_param_tooltip_says_what_blank_means(key):
    """四个控件的值都可以留空，而留空的语义各不相同（全量 / 最近交易日 / 全部策略）。
    不说清楚，用户第一次点开始就会误跑一次 0.5-2 小时的全量扫描。"""
    text = guide.PARAM_HELP[key]
    assert text.strip(), f"{key} 的 tooltip 是空的"
    if key[1] != "refresh":         # flag 型控件不勾就是不勾，没有"留空"一说
        assert "留空" in text, f"{key} 的 tooltip 没说留空是什么意思: {text!r}"


def test_limit_tooltip_states_the_real_ceiling_and_the_full_pool_size():
    """--limit 的上限由 jobs.LIMIT_MAX 定；文案写错就是骗人。
    同时要说清"留空 = 全量约 3010 只"，让人知道自己在点多大的活。"""
    text = guide.PARAM_HELP[("market_scan", "limit")]
    assert str(jobs.LIMIT_MAX) in text, f"没写真实上限 {jobs.LIMIT_MAX}: {text!r}"
    assert guide.FACTS["scan_pool"] in text, f"没写全量池子有多大: {text!r}"


def test_strategy_tooltip_lists_the_registered_strategies_by_display_name():
    """策略下拉的选项来自注册表；tooltip 里如果漏了某个策略的显示名，
    用户会以为面板少了功能。"""
    from quant.strategy import strategy_label

    text = guide.PARAM_HELP[("backtest", "strategy")]
    for key in jobs.JOBS["backtest"].params[0].choices:
        assert strategy_label(key) in text, f"策略 tooltip 缺 {strategy_label(key)}: {text!r}"


def test_strategy_copy_uses_display_names_and_never_internal_keys():
    """2026-09-05：面板文案只用显示名。内部键（ma_cross / donchian / tsmom）是文件名
    与命令行认的东西，使用者不需要认识它——参考手册里 label 与键成对出现，面板里不。
    注册表驱动：新策略漏更新文案这条会红。"""
    from quant.strategy import REGISTRY, strategy_label

    body = guide.section("strategies").body
    tooltip = guide.PARAM_HELP[("backtest", "strategy")]
    for key in REGISTRY:
        label = strategy_label(key)
        assert label in body, f"策略对比一节缺显示名 {label}"
        assert label in tooltip, f"策略 tooltip 缺显示名 {label}"
        assert key not in _all_text(), f"面板文案里出现了内部键 {key}"


def test_refresh_tooltip_warns_it_costs_a_full_redownload():
    """--refresh 会丢掉缓存重拉十年日线。不警告的话它看起来只是个无害的勾选框。"""
    text = guide.PARAM_HELP[("backtest", "refresh")]
    assert "缓存" in text and "重拉" in text, text


# 九张表：三张回测产物表 + 信号跟踪 + 信号池（v0.2.2 M3）
# + 交易日志的三张（v0.3.0 M3：日志本身 / 逐笔平仓 / 按来源分组）+ 回测一览。
# 「当前持仓」那张没有总说明（2026-11-16）：它要说的两件事一件在列头上、一件在页顶的已知局限里。
TABLE_KINDS = ("trades", "skipped", "scan", "signal", "universe",
               "journal", "closings", "by_source", "runs")


@pytest.mark.parametrize("kind", TABLE_KINDS)
def test_every_table_has_a_one_line_column_hint(kind):
    """§3.2：每张数据表格有一段就地说明，解释关键列。2026-11-16 起它不再是表格上方常驻的
    灰字，而是区块小标题后面帮助圆点里的话（没有小标题的表挂在列头上）——内容的要求不变。"""
    hint = guide.TABLE_HINTS[kind]
    assert 10 < len(hint) < 200, f"{kind} 的表格说明长度不合理: {hint!r}"


def test_table_hints_cover_exactly_the_known_tables():
    """双向相等：漏写说明会漏，多写了（表删了说明没删）也会漏。"""
    assert set(guide.TABLE_HINTS) == set(TABLE_KINDS)


def test_trades_hint_explains_the_empty_pnl_column():
    """盈亏只在平仓那一笔上有值，买入行是空的。不解释就会被当成"数据丢了"。"""
    hint = guide.TABLE_HINTS["trades"]
    assert "平仓" in hint and "空" in hint, hint


EMPTY_KINDS = ("backtest", "signal", "scan")


@pytest.mark.parametrize("kind", EMPTY_KINDS)
def test_empty_states_guide_instead_of_just_reporting(kind):
    """§3.2：空态文案要有指导性——说清点哪个按钮。「暂无数据」四个字什么也没告诉人。"""
    text = guide.EMPTY_STATES[kind]
    assert "开始" in text, f"{kind} 的空态没指路到「开始」按钮"
    assert "scripts/" not in text, f"{kind} 的空态不该再给命令行（实现细节，参考手册有）"


@pytest.mark.parametrize("kind, facts", [("backtest", ("backtest_seconds", "universe_n")),
                                         ("signal", ("data_ready",)),
                                         ("scan", ("scan_pool", "scan_minutes", "scan_cold"))])
def test_empty_states_only_point_the_way_and_leave_the_numbers_to_the_button(kind, facts):
    """2026-11-16 第二轮：空态只说点哪里。多久、什么时候跑、第一次要多久这些解释不再跟在
    后面的括号里——它们在那个按钮自己的悬停说明上（下一条钉着）。把数字抄回空态，这条就红。"""
    text = guide.EMPTY_STATES[kind]
    for key in facts:
        assert guide.FACTS[key] not in text, f"{kind} 的空态又带上了 {key}：{text}"
    assert len(text) < 60, f"{kind} 的空态太长（{len(text)} 字）：{text}"


@pytest.mark.parametrize("job, facts", [("backtest", ("backtest_seconds", "universe_n")),
                                        ("daily_signal", ("data_ready",)),
                                        ("market_scan", ("scan_pool", "scan_minutes", "scan_cold"))])
def test_the_button_hover_carries_what_the_empty_state_no_longer_says(job, facts):
    """从空态里拿掉的话不能凭空消失：多久、什么时候跑，在任务条那个按钮的悬停说明里。"""
    text = guide.BAR_START_HELP[job]
    for key in facts:
        assert guide.FACTS[key] in text, f"{job} 按钮的悬停说明里缺 {key}：{text}"


def test_the_scan_empty_state_still_warns_before_a_full_run():
    """三句里只有这一句多留半句：全量扫描是半小时到两小时的事，点之前值得知道有个试跑。"""
    text = guide.EMPTY_STATES["scan"]
    assert "很久" in text and f"「{guide.CONSOLE_TRIAL_LABEL}」" in text, text


def test_empty_states_cover_exactly_the_three_products():
    assert set(guide.EMPTY_STATES) == set(EMPTY_KINDS)


@pytest.mark.parametrize("kind, job", [("backtest", "backtest"), ("signal", "daily_signal"),
                                       ("scan", "market_scan")])
def test_empty_states_quote_the_button_that_is_really_on_the_page(kind, job):
    """2026-11-16 起三页顶部任务条上的按钮与控制台同名（开始回测 / 开始跟踪 / 开始扫描）。
    空态还叫人找「开始」的话，页面上已经没有这个按钮了。"""
    text = guide.EMPTY_STATES[kind]
    assert f"「{guide.CONSOLE_START[job]}」" in text, text
    assert "「开始」" not in text, f"{kind} 的空态还在引一个不存在的按钮: {text}"


def test_the_scan_empty_state_says_the_button_is_at_the_top_of_the_page():
    """扫描区块在「信号」页的页尾，它的按钮却在页顶那条任务条上——说"上方"，
    人会在这句话旁边找。"""
    assert "页顶" in guide.EMPTY_STATES["scan"], guide.EMPTY_STATES["scan"]


# ================================================================ 各页顶部的任务条（2026-11-16）

def test_every_bar_button_has_its_hover_help():
    """任务条上三个按钮的悬停说明，键与控制台的三张卡片一致。"""
    assert set(guide.BAR_START_HELP) == set(guide.CONSOLE_START)


@pytest.mark.parametrize("name", sorted(guide.BAR_START_HELP))
def test_bar_help_says_default_settings_and_where_to_change_them(name):
    """原先常驻在条下面的那两行灰字说的就是这两件事：按默认参数跑、想改去控制台。
    现在挂在按钮上——话不能丢。"""
    text = guide.BAR_START_HELP[name]
    assert "默认" in text and "「任务控制台」" in text, text


def test_bar_help_carries_the_measured_durations():
    """时长只许来自 FACTS（与参考手册的实测表格逐字对账）。"""
    scan = guide.BAR_START_HELP["market_scan"]
    assert guide.FACTS["scan_pool"] in scan and guide.FACTS["scan_minutes"] in scan
    assert guide.FACTS["scan_cold"] in scan, "第一次要久得多——只说前半截会让人守着等十八分钟"
    assert guide.FACTS["backtest_seconds"] in guide.BAR_START_HELP["backtest"]


# ================================================================ 记账页（2026-11-16 改版）

def test_journal_table_hint_keeps_the_one_thing_people_get_wrong():
    """表格上方只留一句。怎么改、怎么删之外，必须留着最容易想当然的那件事：
    改了股数或成交价，金额与费用不会跟着重算。"""
    hint = guide.TABLE_HINTS["journal"]
    assert "「保存修改」" in hint, hint
    assert "不会" in hint and "重算" in hint, hint
    assert "记录号" not in hint, "「改动按记录号定位」是实现上的保证，使用者用不上这句话"


def test_journal_table_hint_says_where_the_delete_button_is():
    """怎么删：点那一行最前面的垃圾桶，会先让人确认。2026-11-18 之前写的是「勾上最左边的『删除』再保存」
    ——那一列勾选框没有了，删除也不再经过「保存修改」，这句话不许还留着旧说法。"""
    hint = guide.TABLE_HINTS["journal"]
    assert "垃圾桶" in hint and "最前面" in hint and "确认" in hint, hint
    assert "勾" not in hint and "再保存" not in hint, hint


def test_the_delete_confirmation_copy_is_short_and_plain():
    """确认框里的几句话：问的是这一条；另两句各说一件到了这一步才有的事（会一起保存什么、
    什么会换不回来）；最后一句说删错了怎么办。按钮只有两个字。"""
    assert guide.JOURNAL_DELETE_ASK.endswith("？")
    assert "一起保存" in guide.JOURNAL_DELETE_ALSO_SAVES.format(n=2)
    fading = guide.JOURNAL_DELETE_FADING.format(n=1)
    assert "换不回来" in fading and "「取消」" in fading and "「恢复上一版」" in fading, fading
    assert "「恢复上一版」" in guide.JOURNAL_DELETE_UNDO
    # 最后那句点名说的是「这一条」：它有时紧跟在"下面这 1 条从此换不回来了"后面（真机上看到的），
    # 不点名的话，一句说换不回来、下一句说可以换回，读着像自相矛盾。
    assert guide.JOURNAL_DELETE_UNDO.startswith("这一条"), guide.JOURNAL_DELETE_UNDO
    assert (guide.JOURNAL_DELETE_CANCEL, guide.JOURNAL_DELETE_OK) == ("取消", "删除")
    for text in (guide.JOURNAL_DELETE_ASK, guide.JOURNAL_DELETE_ALSO_SAVES, guide.JOURNAL_DELETE_FADING,
                 guide.JOURNAL_DELETE_UNDO, guide.JOURNAL_DELETE_GONE):
        for banned in ("备份", ".bak", "trade_id", "记录号", "落盘", "写盘"):
            assert banned not in text, f"确认框里的话是给使用者看的，不该有「{banned}」: {text}"


def test_the_save_button_no_longer_claims_to_delete():
    """「保存修改」只写改动（2026-11-18 起删除有自己的按钮）。它的悬停说明里不许还写着"勾选的删除"。"""
    text = guide.JOURNAL_EDIT_HINT
    assert "删除" not in text and "勾" not in text, text
    assert "不会" in text and "重算" in text and "什么都没改时不会写入" in text, text


def test_journal_export_help_covers_both_buttons_and_says_what_gets_exported():
    assert set(guide.JOURNAL_EXPORT_HELP) == {"csv", "xlsx"}
    for text in guide.JOURNAL_EXPORT_HELP.values():
        assert "筛选" in text, f"没说导出的是筛选后的行: {text}"


def test_the_way_to_undo_is_explained_on_the_restore_button_itself():
    """撤销手段在哪、怎么用：在「恢复上一版」自己的悬停说明里，说的是按钮、不是备份文件。
    2026-11-16 第二轮之前历史表下面另有一行常驻的灰字讲同一件事——那一行拿掉了。"""
    text = guide.JOURNAL_RESTORE_HELP
    assert "上一版" in text and "只留一版" in text and "再点一次" in text, text
    # 什么时候会留上一版：三种写入都点名（删除自 2026-11-18 起不再是"保存"的一部分）
    assert "记一笔" in text and "保存修改" in text and "删除" in text, text
    assert ".bak" not in text, text
    for gone in ("JOURNAL_BACKUP_NOTE", "JOURNAL_BACKUP_NOTE_EMPTY"):
        assert not hasattr(guide, gone), f"{gone}：表格下面那行常驻的灰字已经拿掉"
    assert "备份" in guide.JOURNAL_EXPORT_HELP["csv"], "「长期备份用导出」这半句挪到了导出按钮上"


def test_journal_filtered_line_says_what_was_filtered_and_how_many_are_left():
    """筛选收起来之后，筛了什么、剩几条必须写在明面上（会变的事实）。
    "导出也只含这些"是解释，在两个导出按钮的悬停说明里（上面那条钉着），不在这一行。"""
    text = guide.JOURNAL_FILTERED.format(shown=1, total=7, summary="类型 卖出")
    assert "1 / 7" in text and "类型 卖出" in text, text
    assert "导出" not in text, text


# ================================================================ 控制台改版（2026-11-16）
#
# 卡片上常驻的字只有按钮上的字与首次引导；「做什么 / 什么时候跑 / 多久」在标题旁的帮助圆点里
# （2026-11-16 第二轮之前卡片上另有一句常驻的说明，用户让拿掉了）。
# 它们同样是使用者照着做判断的话——时长与时刻必须取自 FACTS，
# 正文里教人"点哪个按钮"时引的必须是按钮上真正的字。

#: 控制台上有卡片的三个任务（market_breadth 的控件在首页）。
CONSOLE_CARDS = ("market_scan", "daily_signal", "backtest")


def test_trial_limit_fact_is_the_runner_constant():
    """按钮上写着"试跑 300 只"，传给任务的就得是 300：两处只认 jobs.TRIAL_LIMIT 一个数。"""
    assert guide.FACTS["trial_limit"] == str(jobs.TRIAL_LIMIT)


def test_every_console_card_has_a_start_label():
    assert set(guide.CONSOLE_START) == set(CONSOLE_CARDS)
    for name in CONSOLE_CARDS:
        assert guide.CONSOLE_START[name].startswith("开始"), guide.CONSOLE_START[name]


def test_the_console_cards_keep_no_always_on_explanation():
    """卡片标题下那句常驻的「做什么 / 什么时候跑」拿掉了（用户：解释性文字读起来是有成本的，
    用「？」提示就行）。常量一并删掉——留着没人用的文案会慢慢过期，也免得谁顺手又摆回卡片上。"""
    assert not hasattr(guide, "CONSOLE_LEAD")


def test_the_help_dot_carries_what_the_card_face_no_longer_says():
    """从卡片上拿掉的话不能凭空消失：「多久」与「什么时候跑」在标题旁帮助圆点的 JOB_HELP 里。"""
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
    assert f"「{guide.CONSOLE_TRIAL_LABEL}」" in guide.CONSOLE_FIRST_RUN


def test_copy_that_tells_you_what_to_click_quotes_the_real_button_labels():
    """正文里教人点哪个按钮，引的必须是按钮上真正的字——按钮改了名，这里会红。"""
    workflow = guide.section("workflow").body
    assert f"「{guide.CONSOLE_START['market_scan']}」" in workflow
    assert f"「{guide.CONSOLE_TRIAL_LABEL}」" in workflow
    assert f"「{guide.CONSOLE_TRIAL_LABEL}」" in guide.EMPTY_STATES["scan"]
    assert f"「{guide.CONSOLE_TRIAL_LABEL}」" in guide.PARAM_HELP[("market_scan", "limit")]
    for name in CONSOLE_CARDS:
        assert f"「{guide.CONSOLE_RESULT}」" in guide.JOB_HELP[name], \
            f"{name} 的说明没指到卡片里那个结果折叠区"


def test_no_copy_still_tells_you_to_type_the_trial_size_by_hand():
    """试跑已经是一个按钮了。还教人"把只数填进输入框"，就是让新手绕远路。"""
    for name, text in _user_copy().items():
        assert "填 300" not in text, f"{name} 还在教人手填试跑只数"


def test_copy_quotes_buttons_by_their_words_not_by_glyphs():
    """按钮上的 ▶ ⏹ ↻ ↶ 2026-11-16 起换成了图标（icon=），文字里不再有这些字符。
    文案引用按钮时引的是按钮上的**字**——还写着「▶ 开始」的话，页面上已经找不到这个东西了。
    （表格每行的「＋ 记一笔」不在此列：那是表格列的文字，原样保留。）"""
    for name, text in _user_copy().items():
        for glyph in ("▶", "⏹", "↻", "↶"):
            assert glyph not in text, f"{name} 里还在用字符 {glyph} 指代按钮"


def test_no_copy_still_quotes_a_button_called_just_start():
    """面板上已经没有哪个按钮只写着「开始」两个字了（开始扫描 / 开始跟踪 / 开始回测 / 开始准备）。
    带着引号写「开始」，就是在引一个页面上找不到的按钮——泛指的时候说"开始按钮"。
    README 与参考手册同理（它们也教人点哪里）。"""
    for name, text in _user_copy().items():
        assert "「开始」" not in text, f"{name} 还在引一个叫「开始」的按钮"
    assert "「开始」" not in README + REFERENCE, "文档里还在引一个叫「开始」的按钮"


def test_scan_help_admits_the_first_run_takes_much_longer():
    """「全量约 18 分钟」是行情已在本地时的实测；第一次要按 0.5–2 小时准备。
    只说前半截，第一次用的人就会守着进度条等它十八分钟——圆点里与任务条按钮上都得说全。"""
    for text in (guide.JOB_HELP["market_scan"], guide.BAR_START_HELP["market_scan"]):
        assert "第一次" in text and guide.FACTS["scan_cold"] in text, text


def test_the_first_run_callout_only_says_what_to_click():
    """首次引导只点名先点哪个按钮；"为什么先点它"在那个按钮自己的悬停说明里。"""
    text = guide.CONSOLE_FIRST_RUN
    assert f"「{guide.CONSOLE_TRIAL_LABEL}」" in text and len(text) < 40, text
    assert "比全量快" not in text and "比全量快" in guide.CONSOLE_TRIAL_HELP


def test_closing_the_browser_is_safe_is_said_on_the_stop_button():
    """「关掉浏览器也不会中断」原来是进度条下面常驻的半句；现在是「停止」按钮的悬停说明——
    想走开的人以为得先点它，其实不用。"""
    assert "关掉浏览器" in guide.CONSOLE_BACKGROUND_NOTE and "不会中断" in guide.CONSOLE_BACKGROUND_NOTE
    assert not hasattr(guide, "PIPELINE_MANUAL_NOTE"), "「人工步骤」那行后面的半句解释已经拿掉"


def test_the_stop_button_says_what_stopping_this_job_costs():
    """要点停止的那一刻才用得上的话：停掉**这个**任务会丢什么。扫描的结果整轮跑完才保存，
    中途停就全丢——这句原先只在卡片标题旁的帮助圆点里（独立审查指出它该在停止按钮上）。
    每个任务的说明都以通用的那句开头；没有额外代价可说的任务只有那一句。"""
    for job in jobs.JOBS:
        assert guide.stop_help(job).startswith(guide.CONSOLE_BACKGROUND_NOTE), job
    assert "丢掉这趟已扫出的信号" in guide.stop_help("market_scan")
    assert "不会丢" in guide.stop_help("market_breadth") and "接着补" in guide.stop_help("market_breadth")
    assert guide.stop_help("backtest") == guide.stop_help("daily_signal") == guide.CONSOLE_BACKGROUND_NOTE
    assert set(guide.CONSOLE_STOP_NOTES) <= set(jobs.JOBS), "键得是真的任务名"


def test_console_start_help_covers_the_three_cards():
    """卡片主按钮的悬停说明：三张卡片各一条（常驻的那一句拿掉之后，时长与时刻就靠它和帮助圆点）。"""
    assert set(guide.CONSOLE_START_HELP) == set(CONSOLE_CARDS)
    assert guide.FACTS["scan_cold"] in guide.CONSOLE_START_HELP["market_scan"], "第一次要久得多，得说"
    assert f"「{guide.CONSOLE_OPTIONS}」" in guide.CONSOLE_START_HELP["market_scan"]
    assert "不产生今天的信号" in guide.CONSOLE_START_HELP["backtest"]


def test_param_labels_carry_no_bracketed_explanations():
    """参数控件的标题只说它是什么。「留空 = 全量」这类解释原先写在标题的括号里——
    记账页的输入框标题去了括号，控制台的也一样（独立审查指出只改了一处）。"""
    for job in jobs.JOBS.values():
        for spec in job.params:
            assert "（" not in spec.label and "(" not in spec.label, f"{job.name}.{spec.name}: {spec.label}"
    assert guide.CONSOLE_PARAM_PLACEHOLDER[("market_scan", "limit")] == "留空 = 全量"
    assert "留空 = 全量" in guide.PARAM_HELP[("market_scan", "limit")], "细说仍在悬停说明里"


def test_copy_that_says_it_is_explained_in_the_log_says_where_the_log_is():
    """成功之后日志收在卡片的「运行日志」里（2026-11-16）。"会在日志里说明"得说清日志在哪——
    过去日志尾部一直摊在卡片上，这句话不用解释；现在不说，人就找不到那行说明。"""
    where = f"「{guide.CONSOLE_LOG}」"
    for name, text in (("workflow", guide.section("workflow").body),
                       ("job_help", guide.JOB_HELP["daily_signal"]),
                       ("param_help", guide.PARAM_HELP[("daily_signal", "date")])):
        assert f"{where}里说明" in text, f"{name} 没说清日志在哪: {text}"
        assert "在日志里说明" not in text, f"{name} 还是只说「在日志里」: {text}"


def test_the_console_keeps_no_second_copy_of_the_flow():
    """控制台顶上那条流程图与"三步频率不一样"那句随改版拿掉了（卡片自上而下就是流程，
    频率写进了每张卡片自己那一句）。常量一并删掉——留着没人用的文案会慢慢过期。"""
    for gone in ("CONSOLE_FLOW", "CONSOLE_FLOW_NOTE", "CONSOLE_TOOLS_NOTE"):
        assert not hasattr(guide, gone), f"{gone} 已经没有任何页面在用"


# ================================================================ 面向使用者（2026-09-05）

#: 正常状态的页面文字里不许出现的实现细节（正则）。路径前缀、文件后缀、命令行开关、
#: 库名、版本号、设计文档编号。错误信息不在这里查（它们可以指名坏文件）。
#: 命令行开关写成 `--[a-z]`：markdown 表格的 `|---|` 分隔线不算。
IMPLEMENTATION_TOKENS = (r"config/", r"output/", r"data/", r"journal/", r"scripts/",
                         r"\.csv", r"\.yaml", r"\.json", r"\.parquet", r"\.bak",
                         r"--[a-z]", r"baostock", r"[Ss]treamlit", r"parquet",
                         r"v0\.", r"§")


def _user_copy() -> dict[str, str]:
    """全部正常状态下渲染给使用者看的文案，按来源命名，便于断言失败时定位。
    「你的数据与备份」一节单独处理——它是唯一允许出现那两个文件路径的地方。"""
    out = {f"section:{s.key}": s.body for s in guide.SECTIONS if s.key != "userdata"}
    out |= {f"title:{s.key}": s.title for s in guide.SECTIONS}
    out |= {f"flow:{i}": step for s in guide.SECTIONS for i, step in enumerate(s.flow)}
    out |= {f"lead:{p.key}": p.lead for p in guide.GUIDE_PAGES}
    out |= {f"job_help:{k}": v for k, v in guide.JOB_HELP.items()}
    out |= {f"param_help:{k}": v for k, v in guide.PARAM_HELP.items()}
    out |= {f"table_hint:{k}": v for k, v in guide.TABLE_HINTS.items()}
    out |= {f"empty:{k}": v for k, v in guide.EMPTY_STATES.items()}
    # 常量不只是 str：HOME_HELP / HOME_THERMO_LABELS / HOME_STATE_TEXT 是字典，HOME_COUNT_LABELS
    # 是元组——只收 str 的话它们整个漏过实现细节扫描。字典按值、元组按项摊平。
    for name in dir(guide):
        if not name.startswith(("JOURNAL_", "POOL_", "CONSOLE_", "PIPELINE_", "HOME_", "BAR_",
                                "RUNS_")):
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
    """上面那条扫描的覆盖面本身要钉住：字典值、元组项都得在里面。"""
    copy = _user_copy()
    assert copy["HOME_HELP[above_ma]"] == guide.HOME_HELP["above_ma"]
    assert copy["HOME_THERMO_LABELS[limit_up]"] == guide.HOME_THERMO_LABELS["limit_up"]
    assert copy["HOME_STATE_TEXT[closed]"] == guide.HOME_STATE_TEXT["closed"]
    assert copy["HOME_COUNT_LABELS[0]"] == guide.HOME_COUNT_LABELS[0]


@pytest.mark.parametrize("token", IMPLEMENTATION_TOKENS)
def test_user_facing_copy_has_no_implementation_details(token):
    """使用者不关心系统怎么实现的：文件路径、内部键、命令行开关、库名、版本号
    一律不进正常状态的页面文字（设计 2026-09-05 §1）。这条钉住的是新事实，
    防止将来"顺手写个路径更清楚"又把它们带回来。"""
    hits = {name: text for name, text in _user_copy().items() if re.search(token, text)}
    assert hits == {}, f"面板文案里出现了实现细节 {token!r}：{list(hits)}"


def test_the_userdata_section_names_only_the_two_user_files():
    """例外只有那一节、只有那两个文件。别的路径混进去，这条会红。"""
    body = guide.section("userdata").body
    stripped = body
    for path in USER_FILES:
        stripped = stripped.replace(path, "")
    for token in ("config/", "output/", "data/", "journal/", ".csv", ".yaml", ".bak"):
        assert token not in stripped, f"「你的数据与备份」一节除那两个文件外还写了 {token!r}"


def test_no_copy_talks_about_the_document_itself():
    """"这一页讲……""上一版这里写的是假话""有测试钉着"是作者在跟自己对话，
    使用者看了没有任何可做的事。"""
    for name, text in _user_copy().items():
        for phrase in ("这一页讲", "上一版这里", "假话", "测试钉", "不是 bug"):
            assert phrase not in text, f"{name} 里还在讲文档自己：「{phrase}」"


# ================================================================ 纯净性

def test_guide_module_does_not_import_streamlit():
    """文案层是纯数据：import streamlit 就没法在这里逐条断言了（也会拖慢测试）。"""
    src = (ROOT / "app" / "guide.py").read_text(encoding="utf-8")
    assert "import streamlit" not in src, "guide.py 不该依赖 streamlit"


def test_guide_module_has_no_hardcoded_percentages_outside_facts():
    """正文里就地硬写百分数就绕过了 FACTS 的对账机制。
    百分数只许出现在 FACTS 的值里（正文用 {占位符} 取）。"""
    src = (ROOT / "app" / "guide.py").read_text(encoding="utf-8")
    facts_block = src.split("FACTS", 1)[1].split("\n}", 1)[0]
    outside = src.replace(facts_block, "")
    # 允许 0.1% 这类"口径说明"式的小数（滑点、无风险利率区间），它们不是实测结论
    strong = [m for m in re.findall(r"-?\d{2,}\.\d%", outside)]
    assert strong == [], f"正文里硬写了实测百分数（应走 FACTS）: {strong}"


# ================================================================ 闭环图（theme.flow）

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
    """空步骤列表不能留一个空盒子把版面顶开。"""
    assert theme.flow(()) == ""


@pytest.mark.parametrize("cls", ["qd-flow", "qd-flow-step", "qd-flow-arrow"])
def test_flow_classes_have_css_rules(cls):
    """构造出来的类名在 CSS 里必须真有规则，否则闭环图就是一行裸文字。"""
    assert f".{cls} {{" in theme.CSS


# ================================================================ 首页文案（HOME_，Task 19）

import re as _re


def test_home_state_text_covers_every_state_enum():
    from quant.market.session import State
    assert set(guide.HOME_STATE_TEXT) == {s.value for s in State}     # 键是枚举的 .value（字符串）


def test_home_help_covers_the_terms_on_the_page():
    for key in ("limit_up", "limit_down", "zb_rate", "max_lbc", "above_ma", "high_low"):
        assert 10 < len(guide.HOME_HELP[key]) < 200, key


def test_home_section_help_covers_the_three_blocks_that_used_to_carry_grey_text():
    """首页三个区块小标题后面的帮助圆点（2026-11-16 第二轮）。改之前这些话是常驻的灰字：
    页脚的数据来源、分布图下面的分档规则、趋势宽度的统计范围与图表下面的读图说明。"""
    assert set(guide.HOME_SECTION_HELP) == {"index", "dist", "trend"}
    assert "延迟" in guide.HOME_SECTION_HELP["index"]
    dist = guide.HOME_SECTION_HELP["dist"]
    assert "{sealed}" in dist and "23 档" in dist and "平盘" in dist, dist
    trend = guide.HOME_SECTION_HELP["trend"]
    assert "不含 ST" in trend and "上半幅" in trend and "下半幅" in trend and "50%" in trend, trend
    for gone in ("HOME_FOOTER", "HOME_BUCKET_NOTE", "HOME_TREND_CHART_NOTE", "HOME_SCOPE_TREND"):
        assert not hasattr(guide, gone), f"{gone}：那行常驻的灰字已经收进帮助圆点"


def test_the_trend_pill_only_says_which_day_the_data_is_from():
    """小标题旁的小标签只说数据是哪天的；统计范围是解释，在帮助圆点里。"""
    assert guide.HOME_TREND_ASOF.format(day="2026-09-24") == "收盘数据截至 2026-09-24"


def test_above_ma_help_is_a_template_for_each_window():
    text = guide.HOME_HELP["above_ma"]
    assert "{n}" in text and "近 {n} 日" in text
    assert "近 60 日" in text.format(n=60)
    assert "小图" not in text and "虚线" not in text, "图表自带坐标轴与说明，帮助里不再讲小图"


def test_high_low_total_is_a_template():
    assert guide.HOME_HL_TOTAL.format(n=4922) == "共 4922 只"


def test_trend_chart_copy_exists():
    assert guide.HOME_TREND_SPAN_LABEL == "显示最近"
    assert not hasattr(guide, "HOME_RECENT_DAYS") and not hasattr(guide, "HOME_ABOVE_MA_NOTE"), "小图的注脚常量已删"


def test_breadth_job_help_names_no_button_and_has_no_stray_space():
    text = guide.JOB_HELP["market_breadth"]
    assert "需要 约" not in text, "FACTS 值自带「约」，前面不能再有空格"
    assert "更新收盘数据" not in text.splitlines()[0], "从没准备过时按钮叫「开始准备」，首句不点名按钮"
    assert "首页" not in text, "这段只在首页出现，不再写「首页」"


def test_every_help_text_renders_cleanly_in_a_help_dot():
    """帮助圆点只认加粗 / 空行分段 / 带续行列表三种写法：现有全部文案渲染后不能剩下 ** 或换行。"""
    texts = list(guide.JOB_HELP.values()) + list(guide.HOME_HELP.values())
    # 2026-11-16 第二轮起进圆点的还有这几批：首页三个区块、各张表的读表说明、仪表盘的口径。
    texts += [v.format(sealed=guide.HOME_SEALED_CLOSE) for v in guide.HOME_SECTION_HELP.values()]
    texts += list(guide.TABLE_HINTS.values()) + [guide.JOURNAL_PNL_HINT]
    # 2026-11-18：「持仓与盈亏」页名后面的圆点（原先页顶的折叠区）与「不在信号池」那一行的圆点。
    texts += [guide.JOURNAL_REPORT_INTRO, guide.JOURNAL_OUTSIDE_POOL_HELP, guide.JOURNAL_WEIGHTS_HELP]
    for t in texts:
        html = theme.help_dot(t, wide=True)
        assert "**" not in html and "\n" not in html, t[:24]
        assert html.count("<b>") == html.count("</b>"), t[:24]


HOME_FORBIDDEN = ("今天", "今日")


def test_home_copy_never_says_today():
    """首页文案一律写具体日期或时刻（spec §4.4）。只扫 HOME_ 与 market_breadth 的帮助，
    **不改 IMPLEMENTATION_TOKENS**：其他页的文案里「今天」本来就合理。"""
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
            assert w not in text, f"{name} 里出现了「{w}」：{text!r}"


def test_breadth_facts_reference_the_single_source():
    from quant import market
    assert guide.FACTS["breadth_ready"] == market.BREADTH_READY.strftime("%H:%M")
    assert "分钟" in guide.FACTS["breadth_first_run"]


# ================================================================ 「持仓与盈亏」页的话（2026-11-18）

def test_the_report_page_intro_keeps_every_limit_the_expander_used_to_state():
    """页顶那个折叠区「这些数字怎么算的、已知局限」并进了页名后面的帮助圆点。搬家不许丢东西：
    按你记的账算（不是券商数据）、配股没自动处理、不做税务口径这三条在这里；
    「浮动盈亏依赖本地行情」那一条在「仪表盘」小标题的圆点里（同一屏不说两遍）。"""
    intro = guide.JOURNAL_REPORT_INTRO
    for fragment in ("按你记的账", "不是券商数据", "配股", "股数调整", "税务", "佣金"):
        assert fragment in intro, f"页名后面的圆点里缺「{fragment}」"
    assert "行情" in guide.JOURNAL_PNL_HINT and "不按 0 算" in guide.JOURNAL_PNL_HINT
    assert "行情" not in intro, "行情那一条在仪表盘的圆点里，这里再说就是同屏第二遍"
    html = theme.help_dot(intro, wide=True)
    assert html.count("<li>") == 2 and html.count("<p>") == 2, html
    assert not hasattr(guide, "JOURNAL_LIMITS"), "折叠区用的那段话已经没有人用了，别留着"


def test_the_stray_holding_line_is_short_and_explains_itself_in_the_dot():
    """明面上只有一句会变的话；信号池是什么、要不要管，在圆点里。链接上的字只说去哪一页。"""
    line = guide.JOURNAL_OUTSIDE_POOL.format(names="美的集团（000333）")
    assert line == "美的集团（000333）不在信号池里，出现卖出信号时不会提醒你。"
    tip = guide.JOURNAL_OUTSIDE_POOL_HELP
    assert "信号跟踪" in tip and "信号池" in tip and "可以不管" in tip
    assert guide.JOURNAL_OUTSIDE_POOL_LINK == "去信号池" and guide.JOURNAL_FIX_LINK == "去记账"


def test_the_report_page_tips_explain_two_lots_without_the_word_lot():
    """「一次卖出吃掉两个买入批次」「配对关系」「未配对的股数」「上面会有告警」——页顶那句话改成人话之后，
    同一页的两个圆点里还留着同一批词（独立审查指出的）。意思要留着：分两次买进的，卖的时候算两笔。"""
    closings, dashboard = guide.TABLE_HINTS["closings"], guide.JOURNAL_PNL_HINT
    for word in ("批次", "配对", "告警", "吃掉"):
        assert word not in closings and word not in dashboard, word
    assert "分两次买进" in closings and "两行" in closings
    assert "分两次买进" in dashboard and "算两笔" in dashboard
    assert "买入记录号" in closings, "那一列的名字还得对得上表头"
    assert "页面最上方" in closings, "账上找不到买入的那部分列在哪，要指对地方"
    assert guide.JOURNAL_SAME_PROBLEM.format(message="某句话。", n=2) == "某句话。（这样的记录有 2 笔）"


def test_the_weight_forms_are_named_in_chinese_and_bars_come_first():
    """画法切换的两个选项。键只进会话状态、不显示；第一个是默认——占比条：持仓多少只都列得下。"""
    assert list(guide.JOURNAL_WEIGHTS_FORMS.items()) == [("bars", "占比条"), ("donut", "环形图")]
    assert guide.JOURNAL_WEIGHTS_TITLE == "持仓占比（按市值）"
    assert guide.JOURNAL_WEIGHTS_OTHERS.format(n=3) == "其他 3 只"
    assert guide.JOURNAL_WEIGHTS_BY_COST == "按成本"


def test_the_weights_dot_explains_both_forms_and_the_cost_flag():
    """两种画法各是什么、环形图什么时候把后面的并成「其他」、「按成本」是什么意思——都在小标题后面的圆点里，
    页面上只有标题、切换和图。"""
    tip = guide.JOURNAL_WEIGHTS_HELP
    for name in guide.JOURNAL_WEIGHTS_FORMS.values():
        assert f"**{name}**" in tip, name
    assert "不超过六只时一只一块" in tip and "前五只" in tip and "其他" in tip, \
        "正好六只时是六块都画（第六只不并），别写成「最多画五只」"
    assert guide.JOURNAL_WEIGHTS_BY_COST in tip and "成本" in tip and "虚高" in tip
    html = theme.help_dot(tip, wide=True)
    assert html.count("<li>") == 2 and "**" not in html
