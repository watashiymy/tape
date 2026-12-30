from __future__ import annotations

from dataclasses import dataclass

from quant import market as _market
from quant.journal.analytics import MIN_CLOSED_FOR_RATES as _MIN_CLOSED

REFERENCE_SECTION = "面板使用说明页"

_BREADTH_READY = _market.BREADTH_READY.strftime("%H:%M")

# 回测和耗时的实测值，出处是 docs/reference.md：每个值都要在那边逐字出现，两边一起改。
FACTS: dict[str, str] = {
    "ma_total": "117.4%", "ma_cagr": "7.6%", "ma_dd": "-15.2%",
    "ma_sharpe": "0.97", "ma_trades": "243",
    "dc_total": "49.3%", "dc_cagr": "3.8%", "dc_dd": "-12.4%",
    "dc_sharpe": "0.57", "dc_trades": "436",
    "hold_total": "412.5%", "hold_cagr": "16.6%", "hold_dd": "-40.4%",
    "csi300_total": "31.5%", "csi300_cagr": "2.6%", "csi300_dd": "-45.6%",
    "backtest_start": "2016-01-04", "backtest_end": "2026-08-24",
    "universe_n": "10", "capital": "500 万",
    # v4_ 开头的是当前默认口径（三策略、两个叠加层都开）；上面不带前缀的是不开叠加层的旧基线，留档用，不随重跑更新。
    "v4_end": "2026-08-31",
    "v4_ma_total": "8.6%", "v4_ma_cagr": "0.8%", "v4_ma_dd": "-15.2%",
    "v4_ma_sharpe": "0.15", "v4_ma_trades": "368",
    "v4_dc_total": "16.6%", "v4_dc_cagr": "1.5%", "v4_dc_dd": "-14.1%",
    "v4_dc_sharpe": "0.26", "v4_dc_trades": "412",
    "v4_ts_total": "6.5%", "v4_ts_cagr": "0.6%", "v4_ts_dd": "-17.4%",
    "v4_ts_sharpe": "0.14", "v4_ts_trades": "457",
    "v4_hold_total": "414.4%", "v4_hold_cagr": "16.6%", "v4_hold_dd": "-40.4%",
    "v4_csi300_total": "33.3%", "v4_csi300_cagr": "2.7%", "v4_csi300_dd": "-45.6%",
    # base / gate / stop = 无叠加层 / 只开趋势过滤 / 只开止损，都是总收益。
    "v4_ma_base": "118.5%", "v4_ma_gate": "78.9%", "v4_ma_stop": "25.8%",
    "v4_dc_base": "49.0%", "v4_dc_gate": "16.7%", "v4_dc_stop": "49.5%",
    "v4_ts_base": "87.0%", "v4_ts_gate": "74.1%", "v4_ts_stop": "1.0%",
    "v4_lockout_max": "866 个自然日",
    "v4_ts_base_dd": "-26.6%",
    "scan_pool": "3,010 只", "scan_seconds": "1,048 秒", "scan_minutes": "约 18 分钟",
    "pool_fetch": "2–4 分钟",
    "scan_signals": "110 条", "scan_cold": "0.5–2 小时",
    "backtest_seconds": "10 秒",
    "liquidity_floor": "5,000 万元",
    "data_ready": "17:30", "safe_time": "18:30", "limit_max": "10,000",
    "trial_limit": "300",
    "slippage": "0.1%", "rf_real": "1.5–2%", "csi300_drag": "2–3%",
    "breadth_ready": _BREADTH_READY,
    "breadth_first_run": "约 110 分钟", "breadth_day": "17–37 秒",
}


def _f(text: str, **labels: str) -> str:
    return text.format(**FACTS, **labels)


CONSOLE_START: dict[str, str] = {"market_scan": "开始扫描", "daily_signal": "开始跟踪",
                                 "backtest": "开始回测", "market_breadth": "开始补数据"}
CONSOLE_TRIAL_LABEL = _f("试跑 {trial_limit} 只")
CONSOLE_RESULT = "本次结果"
CONSOLE_LOG = "运行日志"
CONSOLE_AUTO_TITLE = "收盘后自动跑"
UPDATE_START = "更新"


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    body: str
    flow: tuple[str, ...] = ()
    emphasis: bool = False


_TASKS = _f("""前三个任务的分工是**发现 / 跟踪 / 检验**，缺一个闭环就断了。第四个只管大盘。

| 任务 | 干什么 | 只报什么 | 结果看哪儿 |
|---|---|---|---|
| **全市场扫描** | 信号池之外的雷达：扫全部沪深主板非 ST 股票（约 {scan_pool}），按当日成交额降序 | **只报当天新出现的买入信号**——全市场的卖出信号对没持仓的人毫无意义 | “信号”页 |
| **信号跟踪** | 只看**信号池**里那批标的，与前一交易日比对 | 新增的**买入与卖出信号** | “信号”页 |
| **回测** | 同一套策略在历史上跑一遍，出绩效指标、净值曲线与逐笔成交 | 历史检验结论，**不产生今天的信号** | “回测报告”“个股K线”两页 |
| **收盘数据** | 逐日存下沪深每只股票的收盘价，算出大盘的趋势宽度 | 站上均线的占比、52 周新高与新低，**不报个股** | “市场概览”页 |

每个交易日要跑的是信号跟踪、全市场扫描和收盘数据，点任何一页右上角的“{update}”就依次跑完。回测想看的时候再跑。

**闭环怎么走**（就是上面那行图）：扫描只负责发现，不下结论。看中的票要**加进信号池**
——在“信号”页点“加入信号池”，或去“信号池”页搜名字加——“信号跟踪”才会每天算它的买卖信号。

> **加进信号池，不等于有人替你盯着卖出。** 卖出信号只在策略自己由“持有”转为“空仓”的那天报一次。
> 扫描刚报出就买的，策略当时也在持有，等得到；自己决定买的，策略那时往往就是空仓，一直不会报。
> 每只票在各个策略下现在是持有还是空仓，“信号池”页的表里都写着。
> 每一笔都管用的是**计划止损价**：记账时填好，收盘跌破它，首页就会提醒，在不在信号池里都一样。
""", update=UPDATE_START)

_WORKFLOW = _f("""1. **第一次用**，先去“任务控制台”的“全市场扫描”那张卡片上点“{trial}”，确认环境正常。
2. **收盘之后**点右上角的“{update}”。它依次跑信号跟踪、全市场扫描（全量）和收盘数据，已经有结果的跳过；
   鼠标移到按钮上，写着这次大约要多久；是挂机任务，可以关掉浏览器去做别的。
   当日行情约 **{data_ready}** 之后才更新，实践中 **{safe_time}** 之后最稳；在那之前点，只补到上一个交易日。
   在“任务控制台”单独开始某一件的话，早跑的后果不同：全市场扫描扫过头 25 只就会判出“数据未就绪”退出；
   信号跟踪不失败，自动按数据最新的那天算，并在卡片的“{log}”里说明。
3. 扫完去“信号”页的“全市场扫描”：左边点一行，右边就是这只票的 K 线，按键盘的 ← → 换上一只、下一只。
   **核对清单左上角的日期**是不是你要的那天（停牌日、忘跑的日子最容易把上周的当成今天的）。
   “任务控制台”卡片的“{result}”里也有这张表。
   清单里没有的票，在侧栏最上面的搜索框里输代码、名称或拼音首字母（600519、茅台、gzmt 都行），回车就打开。
   搜不到的是本地还没有它的行情，全量跑一次“全市场扫描”，沪深主板的票就都有了。
4. 挑出想跟的票 → 点图下面的“**加入信号池**”（或去“信号池”页搜名字加）。改动立即生效。
5. 此后**每个交易日**收盘后点一次“{update}”（在“任务控制台”打开“{auto}”就不用每天点），买卖提示都从这里出。持仓的收盘价也在这时更新，
   跌破计划止损价的会列在首页最上面。当天更新过之后才加进信号池的票，再点一次“{update}”补上，通常十几秒。
6. 想知道换一组参数、换一批股票会怎样，去“回测报告”页的“{form}”里试。那里改的只影响那一次回测，
   每天的信号不变。跑完在下面的表里点它看报告，勾两次就能并排比。

**各任务耗时（实测，不是估计）**

| 任务 | 实测 | 备注 |
|---|--:|---|
| 全市场扫描（全量、行情已在本地） | {scan_seconds}（**{scan_minutes}**） | {scan_pool}，报出 {scan_signals}信号。**第一次要慢得多**，按 {scan_cold}准备：本地已有的历史行情不用重拉，但每只票仍要联网补最近几天 |
| 回测（两个策略、行情已在本地） | **{backtest_seconds}** | 第一次要联网拉 {universe_n} 只标的约十年日线，会久一些 |
| 信号跟踪 | 十几秒**量级** | 只补最近几天的行情。今天的没更新就按数据最新的那天算，不失败 |
| 收盘数据 | 每个交易日 **{breadth_day}** | 隔了几天没更新，就把那几天都补上。第一次要补一年多，{breadth_first_run}，随时可以停、下次接着补 |

关掉浏览器、甚至关掉本面板都不会中断正在跑的任务，回来还能看到进度。同时只跑一个任务。
""", update=UPDATE_START, auto=CONSOLE_AUTO_TITLE, trial=CONSOLE_TRIAL_LABEL, result=CONSOLE_RESULT,
               log=CONSOLE_LOG, form="换参数、换股票、换时间段再测")

_SCAN = _f("""| 列 | 含义 | 怎么用 |
|---|---|---|
| 日期 | 信号所属的**交易日** | 先核对它，不一定是今天。“信号”页上写在清单的左上角 |
| 代码 / 名称 | 标的 | — |
| 策略 | 哪个策略报的 | 同一只票被几个策略同时报出时写在一行里，只说明几套规则今天都满足，**不代表信号更强** |
| 收盘价 | 当日收盘价 | — |
| 涨跌幅 | 当日涨跌幅 | **参考价值最低的一列。** 机械信号看的是突破与量，不是今天涨了几个点 |
| 成交额 | 当日成交额，单位是亿元 | 20 日均成交额不足 {liquidity_floor} 的标的已被扫描过滤掉 |
| **放量倍数** | 当日成交额 ÷ 前 20 日均额 | **最该看的一列**，也是表里唯一画成进度条的一列 |

**为什么放量倍数排在涨跌幅前面**：突破要靠量确认。没有量的新高多半是**假突破**
——盘口薄、几笔就能顶上去，第二天原样掉回来。涨跌幅只告诉你“今天涨了”，
放量倍数才告诉你“有多少钱在参与”。

**两个机械规则看不出来的陷阱**

- **同板块的多只信号，本质是同一笔押注。** 一次扫描报了 8 只银行，那不是 8 个
  独立机会，是“银行今天集体动了”这**一件事**。全买等于把仓位全押在一个行业上，
  风险不是分散了而是**集中了**。扫描按成交额排序，完全不知道行业。
- **扫出来 ≠ 策略在这只票上历史有效。** 回测只跑一小批股票（默认是信号池里的），从来没跑过全市场。
  某只票被扫出来，含义仅仅是“技术条件今天满足了”，没有任何历史背书。
- 那次全量实测在 {scan_pool} 里报了 {scan_signals}。这不是选股结论，是**待研究清单**。
""")

_METRICS = _f("""| 指标 | 含义 | 读的时候注意 |
|---|---|---|
| 总收益率 | 期末净值 / 期初 − 1 | 单独看没意义，**必须**和同期“等权买入持有”比 |
| 年化收益率 | 日历年化（首末跨度 ÷ 365.25） | 是几何平均，不是“每年都能有这么多”。不满一年的不折算，写 — |
| 最大回撤 | 净值从历史高点跌下来的最大幅度 | **恒为负**，表里是绿色。这是“能不能睡着”的指标，比收益更决定你拿不拿得住 |
| 夏普比率 | 年化收益 / 年化波动 | 无风险利率按 0 算（简化口径），中国实际约 {rf_real}，所以这里的夏普**偏高** |
| 交易次数 | 已平仓的笔数，一买一卖算一笔 | 次数多不等于勤奋，等于**成本高**：每笔都吃佣金、印花税与 {slippage} 滑点 |
| 胜率 | 盈利平仓笔数 / 已平仓笔数 | 只统计**已平仓**的。40% 出头很正常——趋势跟随靠少数大赢单赚钱 |
| 盈亏比 | 总盈利 / 总亏损（取绝对值） | 必须和胜率配对看：胜率 40% + 盈亏比 2.5 是健康的，胜率 40% + 盈亏比 1.0 是稳定亏钱 |
| 平均持仓天数 | **自然日**，不是交易日 | 双均线明显长于唐奇安，那就是“迟钝”与“急躁”的数字形态 |

**本项目的实测结论**（如实写：这是真实结果，不是算错）

两套口径并列。先看**只有策略本身、不开叠加层**：区间 {backtest_start} ~ {backtest_end}，{universe_n} 只
主板蓝筹，本金 {capital}，含全部成本：

| | 总收益 | 年化 | 最大回撤 | 夏普 | 交易次数 |
|---|--:|--:|--:|--:|--:|
| 双均线交叉 | {ma_total} | {ma_cagr} | {ma_dd} | {ma_sharpe} | {ma_trades} |
| 唐奇安通道突破 | {dc_total} | {dc_cagr} | {dc_dd} | {dc_sharpe} | {dc_trades} |
| **等权买入持有** | **{hold_total}** | **{hold_cagr}** | **{hold_dd}** | — | — |
| 沪深300（价格指数） | {csi300_total} | {csi300_cagr} | {csi300_dd} | — | — |

**两个策略都大幅跑输“买入后躺平”**（{ma_total} / {dc_total} vs {hold_total}），
但最大回撤只有它的**约 1/3**（{ma_dd} / {dc_dd} vs {hold_dd}）。

**为什么，以及为什么这不是算错**：这 {universe_n} 只是**十年长牛的蓝筹**，
恰恰是对趋势跟随**最不利**的样本——每一次震荡都把持仓洗出场，而躺平的人一次都没被洗掉。
别拿它去推断策略优劣——这组数字证明的是流程跑得通、数是对的。

再看**当前默认**（三个策略，趋势过滤与 ATR 止损两个叠加层都开）：同池同本金，区间终点 {v4_end}：

| | 总收益 | 年化 | 最大回撤 | 夏普 | 交易次数 |
|---|--:|--:|--:|--:|--:|
| 双均线交叉 | {v4_ma_total} | {v4_ma_cagr} | {v4_ma_dd} | {v4_ma_sharpe} | {v4_ma_trades} |
| 唐奇安通道突破 | {v4_dc_total} | {v4_dc_cagr} | {v4_dc_dd} | {v4_dc_sharpe} | {v4_dc_trades} |
| 时序动量 | {v4_ts_total} | {v4_ts_cagr} | {v4_ts_dd} | {v4_ts_sharpe} | {v4_ts_trades} |
| **等权买入持有** | **{v4_hold_total}** | **{v4_hold_cagr}** | **{v4_hold_dd}** | — | — |
| 沪深300（价格指数） | {v4_csi300_total} | {v4_csi300_cagr} | {v4_csi300_dd} | — | — |

没看错：**叠加层把三个策略的总收益全部打到了个位数到两成之间**。
止损与趋势过滤不是免费的保险，下面这张归因表就是保费单
（同池同区间各跑一次完整回测，总收益）：

| 总收益 | 无叠加层 | 只开趋势过滤 | 只开止损 | 双开（当前默认） |
|---|--:|--:|--:|--:|
| 双均线交叉 | {v4_ma_base} | {v4_ma_gate} | {v4_ma_stop} | {v4_ma_total} |
| 唐奇安通道突破 | {v4_dc_base} | {v4_dc_gate} | {v4_dc_stop} | {v4_dc_total} |
| 时序动量 | {v4_ts_base} | {v4_ts_gate} | {v4_ts_stop} | {v4_ts_total} |

- **趋势过滤的保费**：长牛里每次回踩 200 日线都被强制离场、修复后高位接回，
  成本照付一整轮。
- **止损的保费对慢信号是灾难**：止损全在下跌里触发（定义如此），而“止损后要等
  基础信号重新出现才能再进场”对一年期动量意味着卖在暴跌底部后长期缺席——时序动量
  单开止损时每只票都有一次一年以上的空窗（最长 {v4_lockout_max}），{v4_ts_base} 直接打到
  {v4_ts_stop}。唐奇安自带的 10 日出场比 3 倍 ATR 止损更早触发，止损对它几乎无感。
- **保费没换来多少保额**：双均线回撤原地不动（{v4_ma_dd}），唐奇安反而更深
  （{dc_dd} → {v4_dc_dd}），只有时序动量真降了（{v4_ts_base_dd} → {v4_ts_dd}）。
  一样**不是算错**：保险的价值样本是持续单边下行，在十年长牛池里权重太小。

沪深300 只有 {csi300_total}（新终点 {v4_csi300_total}），是因为它是**价格指数、
不含成分股分红**，每年天然吃亏 {csi300_drag}——**不要拿它当主要参照**。主对照组是
用后复权价（分红再投资口径）算的“等权买入持有”，与策略同权，才是公平的那一栏。
""")

_STRATEGIES = _f("""| | 双均线交叉 | 唐奇安通道突破 | 时序动量 |
|---|---|---|---|
| 进场看什么 | 短均线**站上**长均线（看两条线的**相对位置**） | 收盘**创 N 日新高**（看**突破**） | **过去约 12 个月的收益为正**（今天 vs 250 根前，只看这两个时点） |
| 看不看量 | **不看** | **必须放量**才算，量不够的突破直接不认 | **不看** |
| 反应速度 | 迟钝：均线得先拐过来，往往涨了一截才进场 | 快：突破当天就进 | 最迟钝：一年的收益转正才动 |
| 出场 | 短均线**跌回**长均线下方，同样迟钝 | 跌破 M 日新低就走，很急 | 一年收益转负就走 |
| 实测交易次数（不开叠加层，看性格用这行） | {ma_trades} 笔 | {dc_trades} 笔——差不多是前者两倍，成本也是 | —（那次实测没有它） |
| 实测交易次数（当前默认，双叠加层开） | {v4_ma_trades} 笔 | {v4_dc_trades} 笔 | {v4_ts_trades} 笔——**最钝的策略反而最多**：多出来的全是叠加层的强制进出，见上面的归因表 |
| 性格 | 拿得久、被洗得少，但入场晚、回撤来了走得慢 | 抓得快，也被**假突破**打得多 | 最钝也最省心：中途的震荡一概不理 |
| **证据强度** | 经典**教学样品**：教科书常用，公开证据谈不上强 | 经典**教学样品**：海龟法则的入场部分，同上 | **★★★** 三者里最强：Moskowitz/Ooi/Pedersen (2012) 跨 58 个品种、上百年数据 |

一句话对比：**双均线是慢性子，唐奇安是急性子，时序动量是最钝的那个**。
前两者同一段行情里，前者少做多拿、后者多做少拿；实测总收益前者高
（不开叠加层：{ma_total} vs {dc_total}），但回撤前者反而略深
（{ma_dd} vs {dc_dd}），因为它出场慢。

**为什么只有三个、为什么是这三个**：MACD / KDJ / 单纯 RSI 这类教科书信号，单独使用
扣除成本后没有稳定超额收益，所以本项目**不做**。时序动量是唯一有大样本、跨品种、
跨百年证据的入场规则，所以补上了它；另两个留着，因为它们是理解“趋势跟随”
最好的两个样品（一个看相对位置、一个看突破）。

想看换一组参数会怎样，去“回测报告”页的“换参数、换股票、换时间段再测”里改，只影响那一次回测。
每天出信号用的参数在配置文件里改（怎么改见 README）。
**注意**：这三组参数**没有做过调优也没做样本外检验**（无参数扫描、无前进分析），
现有数字只是“流程跑得通”的证据，不是策略有效性的证据。想接入自己的策略，
写法也在 README 指向的那份文档里。

**在同一段历史上反复试参数、挑最好的那组，结果会偏好**：那组参数是照着这段历史挑出来的，
换一段时间多半没有这么好。更可靠的看法是，参数稍微改一点，结果是不是还差不多；
再换一批股票试试。也可以留一段不参与挑选：截止日先选在两三年前，在那之前的行情上挑参数；
定下来以后，起始日接着往后选，单独跑一次后面这几年，它的结果更接近真的往后用会怎样。
看完再回头改参数，这一段就不算数了。
""")

_LIMITS = _f("""看结果之前先看这里。下面每一条都会让数字偏离真实交易：

- **涨跌停判定是近似**：按“开盘价 ≥ 昨收 × 1.095（或 ≤ 0.905）”或“当日最高 == 最低
  的一字板”推断。真实盘口的排队、封板中途打开、部分成交都复现不了。
- **除权除息按“分红再投资”处理**：除权日持仓股数 × (今日因子 / 昨日因子)，现金不变。
  于是**持仓股数会变成非整数**，与真实账户“现金分红入账、股数不变”有出入。
- **夏普比率按无风险利率为 0 计算**（简化口径），中国无风险利率约 {rf_real}，真实夏普比这里低。
- **沪深300 是价格指数、不含成分股分红**，每年天然劣势 {csi300_drag}，别拿它当主要参照。
- **扫描范围只有沪深主板非 ST**：创业板/科创板 20%、ST 的 5% 涨跌幅分支都没建模，
  所以刻意不扫，免得算出一堆不成立的信号。
- **成交假设过于友好**：以次日开盘价 ± {slippage} 滑点**全额**成交，不考虑冲击成本、
  流动性不足与部分成交。
- **股票池有幸存者偏差**：实测结论里那 {universe_n} 只是**今天**回头挑出来的白马，
  2016 年时并不知道它们会走成这样；退市股、掉队股一只都没有，回测收益天然偏乐观。
- **胜率 / 盈亏比 / 平均持仓天数只统计已平仓交易**，回测末尾仍持仓的那笔不计入。
- **叠加层参数（3 倍 ATR、200 日均线）与策略参数一样没调优、没做样本外检验**；
  止损后要等基础信号重新出现才能再进场，这对慢信号尤其苛刻
  （时序动量实测最长一次空窗 {v4_lockout_max}）。开不开、怎么调，拿“读懂回测”页的
  归因表做决定，别凭直觉。
- **行情来自免费数据源，没有与交易所对账**：复权因子、停牌标记、成交额都按它给的用。

完整清单（含 ST 的 5% 未建模、现金不计利息、夏普年化 √252 的偏差等）见参考手册的
“已知近似与局限”一节（README 里有链接）。
""")

_USERDATA = _f("""交易记录与信号池是**你的数据**：只保存在这台电脑上，不随代码分发，
也不受版本控制（推到任何远端都不会带上它们）。

| 你的数据 | 保存在 | 撤销与备份 |
|---|---|---|
| 交易记录 | `journal/trades.csv` | 每次保存前自动留一份上一版（只留一层），“记账”页有**恢复上一版**按钮。长期备份用“记账”页的导出（CSV / Excel），导出文件可以直接放回去 |
| 信号池 | `config/universe.local.yaml` | 移错了再加回来即可；删掉这个文件就回到随系统自带的默认池子 |

**换电脑**：只复制代码是带不走它们的。把上面两个文件**拷**到新电脑的同样位置即可；
不拷也能跑（记录从空表开始、池子从默认池子开始），但以前的记录不会自己出现
——这一点得先知道，别等那时才发现。
""")

_SAFETY = _f("""**这个面板能在本机执行任务**——各个开始按钮起的是真进程，所以它只应在本机使用。

- 只要是从项目根目录启动，面板就只监听本机（这是本仓库自带的配置，不是出厂默认）。
  **不要**把它暴露到局域网或公网——同一网络里的人打开这个地址就能点你的开始按钮。
  监听地址不是本机时，侧栏会亮出警告。启动细节见 README。
- 面板只接受白名单参数：日期必须是真实日期、“只扫前 N 只”是 1–{limit_max} 的整数、
  策略只能从内置列表里选，回测的参数与股票代码逐项检查。
- 策略与信号仅用于学习，**不构成任何投资建议**。回测是历史模拟，含上面那一堆近似。
""")

_CLI = _f("""所有任务也能在终端里用命令行跑，效果与面板按钮**完全等价**（具体命令见 README）。
两点要知道：

- 终端里起的任务，面板**看不见**它的进度（结果照样出现在页面上）；
- 它也不受面板“同时只跑一个”的保护——终端已经在跑扫描时别再去面板起任务，
  两边会互相把对方的数据连接踢掉，两个都跑不完。要么全在面板点，要么全在终端跑。

盘中盯盘是另一个程序。面板开着的时候，交易日 9:00 到 15:30 它没在跑，面板会把它启动起来；
首页“盘中提醒”的右上角有“停止”。关掉面板它照样盯，记完收盘确认自己退出。
不开面板的日子要在终端里启动（命令见参考手册的“盘中盯盘”一节）。
它不占上面那些任务的位置，可以同时跑。
""")

SECTIONS: tuple[Section, ...] = (
    Section("tasks", "四个任务分别是什么", _TASKS,
            flow=("全市场扫描：发现新的买入信号", "人工研究", "加进信号池",
                  "信号跟踪：每天跟踪买卖信号")),
    Section("workflow", "典型工作流", _WORKFLOW),
    Section("scan", "怎么读扫描结果", _SCAN),
    Section("metrics", "怎么读回测指标", _METRICS),
    Section("strategies", "三个内置策略的思路对比", _STRATEGIES),
    Section("limits", "已知局限", _LIMITS),
    Section("userdata", "你的数据与备份", _USERDATA),
    Section("safety", "安全提示", _SAFETY, emphasis=True),
    Section("cli", "命令行", _CLI),
)

_BY_KEY = {s.key: s for s in SECTIONS}


def section(key: str) -> Section:
    return _BY_KEY[key]


@dataclass(frozen=True)
class GuidePage:
    key: str
    title: str
    url_path: str
    icon: str
    section_keys: tuple[str, ...]


GUIDE_PAGES: tuple[GuidePage, ...] = (
    GuidePage("guide", "使用说明", "guide", ":material/menu_book:", ("tasks", "workflow", "scan")),
    # metrics 与 strategies 必须同页：后者的正文写着“见上面的归因表”，那张表在前者里。
    GuidePage("guide_metrics", "读懂回测", "guide-metrics", ":material/insights:", ("metrics", "strategies")),
    GuidePage("guide_limits", "边界与安全", "guide-limits", ":material/shield:",
              ("limits", "userdata", "safety", "cli")),
)

_PAGE_SECTIONS: dict[str, tuple[Section, ...]] = {
    p.key: tuple(_BY_KEY[k] for k in p.section_keys) for p in GUIDE_PAGES
}

_paged = [k for p in GUIDE_PAGES for k in p.section_keys]
if sorted(_paged) != sorted(s.key for s in SECTIONS):
    raise RuntimeError(
        f"GUIDE_PAGES 没有不重不漏地盖住 SECTIONS：分页 {sorted(_paged)}，"
        f"实际 {sorted(s.key for s in SECTIONS)}")
del _paged

_BY_PAGE_KEY = {p.key: p for p in GUIDE_PAGES}


def guide_page(key: str) -> GuidePage:
    return _BY_PAGE_KEY[key]


def page_sections(key: str) -> tuple[Section, ...]:
    return _PAGE_SECTIONS[key]


HELP_CENTER_LABEL = "帮助中心"

UPDATE_NAMES = {"daily_signal": "信号", "market_scan": "扫描", "market_breadth": "收盘数据"}
UPDATE_FRESH = "已是最新 · {day}"
UPDATE_ASOF = "{name}截至 {day}"
UPDATE_ALL = "数据"
UPDATE_SHORT = "{name}还差 {n} 天"
UPDATE_NEVER = "还没有数据"
UPDATE_NEVER_SOME = "还缺{names}"
UPDATE_ADDED = "新加的 {n} 只还没更新"
UPDATE_BEGINNING = "正在开始"
UPDATE_WAITING = "等“{job}”跑完"
UPDATE_STEP = "第 {step}/{total} 件 · {doing}"
UPDATE_LINE = "- **{job}**：{said}"
UPDATE_UPTO = "到 {day}"
UPDATE_LEFT = "，还差 {n} 个交易日"
UPDATE_LINE_ADDED = "，之后加进信号池、记进账本的 {n} 只还没更新"
UPDATE_NO_RESULT = "还没有结果"
UPDATE_NOW = "正在跑"
UPDATE_ETA = "，还剩{eta}"
UPDATE_HELP_QUEUE = "会等“{job}”跑完再开始。"
UPDATE_HELP_FRESH = _f("当天的数据 {data_ready} 之后才有，到时这里会出现“更新”。")
UPDATE_HELP_RUNNING = "可以换页、关掉浏览器，后台照跑；电脑要开着。"
UPDATE_START_HELP = "{time}。" + UPDATE_HELP_RUNNING
UPDATE_HELP_UNKNOWN = "任务的运行记录读不出来，不知道现在有没有任务在跑。原因见“任务控制台”。"
UPDATE_STOP_WAITING = "不等了，这次不更新。正在跑的“{job}”不受影响。"
UPDATE_STOP_CHAIN = "后面排着的也不跑了，跑完的留着。"
UPDATE_CUT = "上次更新跑到一半断了，可能是电脑关机或重启过。点“更新”接着跑。"
UPDATE_NOT_STARTED = "没能开始更新：{error}"
UPDATE_NOT_STOPPED = "没能停下来：{error}"
UPDATE_LINK = "去任务控制台"


CONSOLE_TRIAL_HELP = "不会覆盖同一天的全量结果。"

CONSOLE_FIRST_RUN = _f("**第一次用？** 先点“全市场扫描”的“{trial}”。", trial=CONSOLE_TRIAL_LABEL)
CONSOLE_FIRST_RUN_LINK = "看使用说明"

CONSOLE_PARAMS_SET = "“更多选项”里已填：{summary}"

CONSOLE_STATUS_KEY = "最新结果"
CONSOLE_LAST_RUN = "上次运行：{summary}"
CONSOLE_NOT_SAVED = "没有保存结果"
CONSOLE_STOP_NOTES: dict[str, str] = {
    "market_scan": "**中途停止会丢掉这趟已扫出的信号**，重跑要从第 1 只开始。",
    "market_breadth": "已经补好的日子不会丢，下次接着补。",
}


def stop_help(job_name: str) -> str:
    return CONSOLE_STOP_NOTES.get(job_name, "")


CONSOLE_STOP = "停止"
CONSOLE_OPTIONS = "更多选项"
CONSOLE_RERUN = "沿用上次参数重跑"
CONSOLE_RERUN_NEVER = "还没跑过，没有可沿用的参数。"
CONSOLE_START_HELP: dict[str, str] = {
    "market_scan": _f("全量约 {scan_pool}，{scan_minutes}；第一次要 {scan_cold}。"),
    "market_breadth": _f("一个交易日约 20 秒；第一次要补一年多，{breadth_first_run}，随时可以停。"),
}
CONSOLE_PARAM_PLACEHOLDER: dict[tuple[str, str], str] = {
    ("market_scan", "limit"): "留空 = 全量",
}
CONSOLE_AUTO_OFF = _f("每个交易日 {safe_time} 更新信号、扫描和收盘数据，有事才发通知。"
                      "打开后会在这台电脑上装一个后台定时项，关掉就删除。")
CONSOLE_AUTO_HELP = (
    "- **什么时候通知**：持仓收盘跌破计划止损价、信号池出了新的买入或卖出信号、任务没跑成。都没有就不打扰。\n"
    "- **电脑要开着并且已经登录**，面板不用开。睡着时错过的，醒来后补一次；关机时错过的不补。\n"
    "- **收不到通知**：在“系统设置 → 通知”里允许“脚本编辑器”发通知。")
CONSOLE_AUTO_NEXT_KEY, CONSOLE_AUTO_LAST_KEY = "下次", "上次"
CONSOLE_AUTO_NEXT = _f("{{day}} {safe_time}，依次跑信号跟踪、全市场扫描和收盘数据")
CONSOLE_AUTO_NEXT_GUESS = _f("{{day}} {safe_time}（那天开市的话），依次跑信号跟踪、全市场扫描和收盘数据")
CONSOLE_AUTO_NEVER = "还没有自动跑过"
CONSOLE_AUTO_RUNNING = "正在跑，{start}开始的"
CONSOLE_AUTO_CUT = "{start}开始，没有跑完"
CONSOLE_AUTO_DONE = "{end}跑完，{summary}"
CONSOLE_AUTO_MADE_UP = "{end}补跑了 {day}的，{summary}"
CONSOLE_AUTO_FAILED = "{end}结束，没有全部跑成"
CONSOLE_AUTO_STOPPED = "{end}被手动停止"
CONSOLE_AUTO_QUIET = "没有要提醒的事"
CONSOLE_AUTO_BREACHED = "{n} 只持仓跌破计划止损价"
CONSOLE_AUTO_UNCHECKED = "{n} 只持仓的收盘价没更新，没法核对计划止损价"
CONSOLE_AUTO_LEDGER = "交易记录读不出来，没法核对计划止损价"
CONSOLE_AUTO_INTERRUPTED = _f("上次自动跑中途断了，可能是电脑关机或重启过。没跑完的，点右上角的“{update}”补上。",
                              update=UPDATE_START)
CONSOLE_AUTO_MISSED = _f("{{day}} {safe_time} 没有自动跑，那时电脑可能关着或没有登录。点右上角的“{update}”补上。",
                         update=UPDATE_START)
CONSOLE_AUTO_PROBLEMS: dict[str, str] = {
    "missing": "后台定时项被删掉了，到点不会自动跑。还想用的话，重新打开开关。",
    "unreadable": "后台定时项的文件读不出来，到点不会自动跑。重新打开开关就会换成好的。",
    "moved": "项目文件夹换过位置，后台定时项还指着原来的 {where}，到点不会自动跑。重新打开开关就好。",
    "elsewhere": "这台电脑上的后台定时项属于另一个文件夹里的 TAPE（{where}）。在这里打开开关，就改由这里来跑。",
    "no_python": "找不到运行环境 {where}，到点不会自动跑。装好运行环境后，重新打开开关。",
    "changed": "后台定时项的内容和现在的版本对不上。重新打开开关就会换成新的。",
    "not_loaded": ("系统没有启用后台定时项，到点不会自动跑。到“系统设置 → 通用 → 登录项与扩展”里允许它，"
                   "再重新打开开关。"),
}
CONSOLE_AUTO_ON_FAILED = ("没能打开：系统没有接受后台定时项（{error}）。到“系统设置 → 通用 → 登录项与扩展”"
                          "看看它有没有被关掉，再试一次。")
CONSOLE_AUTO_OFF_FAILED = "没能关掉：{error}。再试一次；还不行就重启电脑后再关。"
CONSOLE_FULL_LOG = "完整日志"
CONSOLE_LOG_EMPTY = "（暂无输出）"

BAR_START_HELP: dict[str, str] = {
    "backtest": _f("按默认设置把全部策略各跑一遍，约 {backtest_seconds}。"),
}


def bar_failed(job: str, when: str, why: str) -> str:
    return f"“{job}”上次没跑成{f'（{when}）' if when else ''}：{why}"




HOME_STATE_TEXT = {
    "closed_day": "休市", "pre_open": "盘前", "auction": "集合竞价", "wait_open": "待开盘",
    "trading": "交易中", "lunch": "午间休市", "closed": "已收盘", "unknown": "状态未知",
}
HOME_STALE = "数据延迟"
HOME_UNAVAILABLE = "暂不可用"
HOME_COUNTS_ONLY = "分布图暂不可用，此刻只有涨跌家数"
HOME_FALLBACK = "暂时取不到，以下是 {stamp} 的数据"
HOME_SECTION_HELP = {
    "trend": "沪深 A 股，不含 ST 与当日停牌。",
}
HOME_HELP = {
    "zb_rate": "炸板 = 盘中碰到过涨停、收盘没封住。炸板率 = 炸板 ÷（涨停 + 炸板）。",
    "max_lbc": "连板 = 连续几个交易日涨停。",
}
HOME_MINE_TITLE = "我的持仓与信号"
HOME_MINE_HOLDINGS, HOME_MINE_SIGNALS, HOME_MINE_SCAN = "持仓", "信号跟踪", "全市场扫描"
HOME_MINE_HOLDINGS_LINK, HOME_MINE_SIGNALS_LINK, HOME_MINE_SCAN_LINK = "持仓明细", "信号明细", "扫描明细"
# 右边是“持仓与盈亏”页仪表盘上的名字，两边要一字不差。
HOME_MINE_METRICS = (("市值", "当前持仓市值"), ("浮动盈亏", "浮动盈亏"))
HOME_MINE_COUNT = "{n} 只"
HOME_MINE_COUNT_CUT = "共 {n} 只，上面是最该看的 {shown} 只"
HOME_MINE_NO_TRADES = "还没有交易记录"
HOME_MINE_RECORD_LINK = "去记账"
HOME_MINE_NO_HOLDINGS = "目前没有持仓"
HOME_MINE_NO_PRICES = "还没有行情，算不出市值与浮动盈亏"
HOME_MINE_UNPRICED = "另有 {n} 只还没有行情，没有算进去"
HOME_MINE_LEDGER_UNREADABLE = "交易记录读不出来，算不出持仓"
HOME_MINE_NO_RESULT = "还没有结果"
HOME_MINE_RUN_LINK = "去运行"
HOME_MINE_UNREADABLE = "这一份结果读不出来"
HOME_MINE_NO_SIGNALS = "没有新信号"
HOME_MINE_BUYS, HOME_MINE_SELLS = "买入 {n} 只", "卖出 {n} 只"
HOME_MINE_AND_MORE = "{names} 等"
HOME_MINE_FOUND = "报出 {n:,} 只"
WATCH_TITLE = "盘中提醒"
WATCH_COUNT = "今天 {n:,} 条"
WATCH_RUNNING = "运行中"
WATCH_SILENT = "没有响应"
WATCH_LOST = "取不到行情"
WATCH_DONE = "今天已盯完"
WATCH_CUT = "中途停了"
WATCH_OFF = "没在跑"
WATCH_EMPTY = "今天还没有提醒"
WATCH_STARTING = "正在启动"
WATCH_STOPPING = "正在停止"
WATCH_HELD = "已停止"
WATCH_STUCK = "启动不了"
WATCH_STOP, WATCH_GO = "停止", "启动"
WATCH_STOP_HELP = "今天不再盯，面板也不再自动启动它；明天照常。"
WATCH_HELD_HINT = "今天手动停了，面板不再自动启动它；明天照常。"
WATCH_START = "面板这次不会自动启动它，要盯就按“启动”。"
WATCH_RESTART = "盯盘程序中途停了。重新启动就接着盯，记过的提醒不会再记一遍。"
WATCH_RESTART_LATE = "盯盘程序今天中途停了，收盘确认没记。现在启动会补上。"
WATCH_SAID_MAX = 120


def watch_stuck(tries: int, said: str, log: str, retry_min: int | None) -> str:
    """retry_min 是面板隔几分钟再试一次；面板没在自动启动它的时候给 None。"""
    head = f"盯盘程序启动了 {tries} 次都没跑起来。" if tries > 1 else "盯盘程序启动了，没跑起来。"
    again = f"面板每 {retry_min} 分钟再试一次。" if retry_min else ""
    if not said:
        return f"{head}{again}运行日志在 {log}。"
    if len(said) > WATCH_SAID_MAX:
        said = said[:WATCH_SAID_MAX] + "…"
    return f"{head}{again}运行日志 {log} 的最后一行：{said}"


HOME_LAG_BARS = "落后 {n} 个交易日"
HOME_LAG_AT_LEAST = "落后至少 {n} 个交易日"
HOME_LAG_DAYS = "已过去 {n} 天"
HOME_LAG_UNSURE = "已过去 {n} 天，不确定是不是最新"
HOME_LAG_MOST = "最多{lag}"
HOME_LAG_SOME = "{n} 只{lag}"
HOME_INDEX_TITLE = "指数行情"
HOME_DIST_TITLE = "涨跌分布"
HOME_THERMO_TITLE = "涨停温度计"
HOME_THERMO_PILL = "不含 ST"
HOME_COUNT_LABELS = ("上涨", "平盘", "下跌")
HOME_THERMO_LABELS = {"limit_up": "涨停", "limit_down": "跌停", "zb_rate": "炸板率", "max_lbc": "最高连板"}
HOME_ZB_COUNT = "炸板 {n:,} 只"
HOME_LBC = "{n} 板"
HOME_TREND_TITLE = "趋势宽度"
HOME_TREND_ASOF = "收盘数据截至 {day}"
HOME_TREND_NEVER = _f("还没有收盘数据。点右上角的“更新”补上，第一次要补一年多的，{breadth_first_run}，"
                      "随时可以停、下次接着补。")
HOME_TREND_SHORT = "还差约 {n} 天的收盘数据，点右上角的“更新”接着补"
HOME_TREND_GAP = "数据源缺 {days} 的数据，还需约 {n} 个交易日"
HOME_ABOVE_MA = "站上 {n} 日线"
HOME_HIGH_LOW = "52 周新高 / 新低"
HOME_HL_TOTAL = "共 {n:,} 只"
HOME_TREND_SPAN_LABEL = "显示最近"


JOB_HELP: dict[str, str] = {
    "market_scan": _f("扫全部沪深主板非 ST 股票（约 {scan_pool}），只报当天新出现的买入信号。"),
    "daily_signal": "只看信号池里的股票，报新增的买入和卖出信号，顺带更新全部持仓的收盘价。",
    "backtest": "把策略在信号池上跑一遍历史，不产生今天的信号。",
    "market_breadth": "逐日存下全市场的收盘数据，首页的“趋势宽度”用它算。",
}

PARAM_HELP: dict[tuple[str, str], str] = {
    ("daily_signal", "date"): "留空按数据最新的那天算。填历史日期会重算那天，旧结果会被覆盖。",
    ("market_scan", "date"): "用来补扫历史某天。留空 = 最近交易日。",
    ("backtest", "refresh"): "会慢很多，只在怀疑本地数据不对时勾。",
}

TABLE_HINTS: dict[str, str] = {
    "yearly": "超额是策略减等权持有，单位是百分点。年份带括号的没有跑满，不要和别的年份比。",
    "trades": "盈亏和收益率已经扣掉费用；还没卖的按最后一天的收盘价算，没扣卖出的费用。"
              "“跌破趋势线”是收盘价跌到趋势过滤的均线下面。",
    "universe": "每个策略一列，写的是按它的规则现在该不该拿着，**不是你自己的持仓**，也不是叫你现在去买。"
                "显示 — 的是历史行情还没拉全，点右上角的“更新”就有了。",
    "journal": "改股数或成交价时，金额与费用**不会**跟着重算，要一起改。",
    "by_source": "按当初**建仓**时填的来源分组。",
    "closings": "一次卖出卖的是分两次买进的股票，就是两行，各算各的盈亏。",
    "runs": "勾两行，下面把两次并排比。“股票”一列组号相同的，用的是同一批股票，收益才可以直接比。",
}
TABLE_HELP_LABEL = "读表说明"

SEARCH_LABEL = "搜股票"
SEARCH_PLACEHOLDER = "代码/名称/首字母"

SIGNALS_VIEW_LABEL = "看哪一份清单"
SIGNALS_VIEWS = {"track": "信号跟踪", "scan": "全市场扫描", "score": "成绩单", "history": "历史信号"}
SIGNALS_FILTER_LABEL = "只看哪个策略报出来的"
SIGNALS_FILTER_ALL = "全部策略"
SIGNALS_SHOWN_LABEL = "图上画哪个策略"
SIGNALS_NONE_TRACK = "{day} 信号池里没有新的买入或卖出信号。"
SIGNALS_NONE_SCAN = "{day} 的扫描没有报出信号。"
SIGNALS_NONE_HISTORY = "还没有更早的信号。"
SIGNALS_TO_POOL = "看信号池里每只股票现在的状态"
SIGNALS_UNREADABLE = "信号文件 {file} 读取失败（{error}），多半是任务中途被打断。删掉该文件后重跑“信号跟踪”即可。"
SCAN_UNREADABLE = "扫描文件 {file} 读取失败（{error}），多半是扫描中途被打断。删掉该文件后重新扫描即可。"
SIGNALS_SKIPPED = "跳过 {file}（{error}），其余照常显示。"
SIGNALS_NO_POOL = "读不到信号池（{error}），暂时标不出哪些已经在池里。详情见“信号池”页。"
SIGNALS_OPEN = "看大图"

KLINE_CHART_HELP = (
    "- **底色**：策略持有的日子。\n"
    "- **灰色的粗线**：长期均线。收盘价在它下方时不进场，手上有的也离场，所以别的线看着满足了却没有信号。\n"
    "- **标记**：“买”“卖”是你自己记的成交，◆ 是信号，▲▼ 是回测里的成交。\n\n"
    "默认是前复权，最后一天就是真实价格。")
KLINE_ASOF = "行情到 {day}"
KLINE_SUSPENDED = "停牌中 · 行情到 {day}"
KLINE_NO_RULES = "读不到策略参数（{error}），均线、通道和止损线暂时不画。"
KLINE_HOLDING = "你持有"
KLINE_HOLDING_SHARES = "{n} 股"
KLINE_HOLDING_COST = "成本价"
KLINE_HOLDING_STOP = "计划止损"
KLINE_HOLDING_FLOATING = "浮动盈亏"
KLINE_COST_LINE = "成本"
KLINE_STOP_LINE = "止损"
KLINE_PREV = "上一只"
KLINE_NEXT = "下一只"
KLINE_FLIP_HELP = "“{list}”里的 {name}"
KLINE_LIST_POOL = "信号池"
KLINE_ADD = "加入信号池"
KLINE_IN_POOL = "已在信号池"
KLINE_RECORD = "记一笔"
KLINE_RUN = "叠加回测"
KLINE_RUN_ON = "回测 {when}"
KLINE_RUN_NONE = "不叠加"
KLINE_RUN_ABSENT = "这个策略还没有在这只票上回测过。"
KLINE_RUN_TRADES = "回测"
KLINE_RUN_COUNTS = "买 {buy} 笔，卖 {sell} 笔"
KLINE_RUN_PNL = "已平仓盈亏"
KLINE_BAD_CODE = "“{code}”不是股票代码。代码是 6 位数字，在左侧的搜索框里重新找一只。"
KLINE_NO_BARS = (
    "本地还没有 {name} 的行情。把它加进信号池，再点右上角的“更新”就有了；"
    "跑一次全量的“全市场扫描”，沪深主板的票就都有了。创业板、科创板和 ST 的票不在范围里。")

SCORE_TITLE = "信号成绩单"
SCORE_HELP = (
    "- **怎么算**：信号的下一个交易日按开盘价买，拿满 {days} 个交易日，最后一天按收盘价卖，不计手续费。\n"
    "- **同期对照**：同一天里成交够活跃、也买得进的全部股票，同样买卖的平均涨跌。\n"
    "- **跑赢对照**：比当天的对照涨得多、或者跌得少的信号占多少。")
SCORE_STRATEGY_LABEL = "看哪个策略的信号"
SCORE_ALL = "全部"
SCORE_LABELS = ("信号平均", "同期对照", "跑赢对照", "统计条数")
SCORE_ABOVE = "**信号平均比对照高 {gap} 个百分点。**"
SCORE_BELOW = "**信号平均比对照低 {gap} 个百分点。**"
SCORE_LEVEL = "**信号平均和对照差不多。**"
SCORE_FEW = ("样本还少：只有 {n} 个扫描日（{span}），日子挨得近的信号常常一起涨跌，"
             "还不能说明策略好坏。")
SCORE_ENOUGH = "来自 {n} 个扫描日（{span}）。"
SCORE_LEFT_OUT = "没算进来 {n:,} 条：{reasons}。"
SCORE_REASONS = {
    "pending": "{n:,} 条还没满 {days} 个交易日",
    "limit_up": "{n:,} 条次日开盘接近涨停、买不进",
    "suspended": "{n:,} 条要买或要卖的那天没有成交",
    "missing": "{n:,} 条缺行情",
}
SCORE_PRICED_TO = "行情截至 {day}。"
SCORE_NONE = "还没有可以统计的信号。全市场扫描报出的信号满 {days} 个交易日之后，这里会列出它们后来的涨跌。"
SCORE_NOT_YET = "以前的信号还没有一条能算出涨跌。"
SCORE_NO_PRICES = "这些信号还没有行情，算不出涨跌。跑一次“全市场扫描”就会补上。"
SCORE_RUNNING = "正在统计以前的信号，通常十秒左右"
SCORE_WAITING = "行情正在更新，更新完就开始统计"
SCORE_RUNNING_AGAIN = "行情或扫描结果有更新，正在重新统计。下面是上次的结果。"
SCORE_WAITING_AGAIN = "行情正在更新，更新完会重新统计。下面是上次的结果。"
SCORE_FAILED = "这次没统计出来（{error}）。行情或扫描结果下次更新后会再试。"
SCORE_UNREADABLE = "这几天的扫描文件读不出来，没算进去：{names}。删掉后重新扫描那一天即可。"
SCORE_NO_CONFIG = "读不到设置（{error}），暂时不能统计。详情见“信号池”页。"

RUNS_FORM_TITLE = "换参数、换股票、换时间段再测"
RUNS_FORM_HEAD = "这一次回测的设置"
RUNS_FORM_HELP = (
    "在这里改的只影响这一次回测，每天的信号照旧按原来的参数和信号池算。\n\n"
    "- **趋势过滤**：收盘价在均线之上才允许持有。\n"
    "- **ATR 止损**：从持有以来的最高收盘价跌下来超过“倍数 × 平均波幅”就卖出。\n\n"
    "在同一段历史上反复试参数、挑最好的那组，结果会偏好。怎么避开，见帮助中心的“读懂回测”。")
RUNS_FORM_ALL = "全部策略"
RUNS_FORM_POOLS = {"pool": "信号池 {n} 只", "default": "默认池子 {n} 只", "custom": "自己填"}
RUNS_FORM_SYMBOLS = "股票代码"
RUNS_FORM_SYMBOLS_PLACEHOLDER = "600519 000333 600036"
RUNS_FORM_SYMBOLS_HELP = _f("只支持沪深主板，最多 {max_symbols} 只。", max_symbols="50")
RUNS_FORM_FROM, RUNS_FORM_TO = "起始日", "截止日"
RUNS_FORM_FROM_HELP = "不选就从 {start} 开始。"
RUNS_FORM_TO_HELP = "不选就算到最新。"
RUNS_FORM_START = "按这组设置回测"
RUNS_FORM_RESET = "恢复成现在的配置"
RUNS_FORM_FIX = "没有开始：先改好下面这几处。"
RUNS_FORM_PICKED = "{n} 只：{names}"
RUNS_FORM_NO_SYMBOLS = "还没有填股票代码。"
RUNS_FORM_NOT_CODE = "{codes} 不是 6 位代码。"
RUNS_FORM_NOT_MAINBOARD = "{codes} 不是沪深主板的股票，只支持 60 或 00 开头的。"
RUNS_FORM_NOT_LISTED = "{codes} 不在可选的范围里（沪深主板、非 ST、上市满 400 天）。"
RUNS_FORM_TOO_MANY = "填了 {n} 只，最多 {limit} 只。"
RUNS_FORM_NO_CONFIG = "现在的配置读不出来，没法在这里换参数。去“信号池”页看具体原因。"

RUNS_TABLE_TITLE = "共 {n:,} 次回测"
RUNS_BENCHMARK_HELP = (
    "- **等权买入持有**：第一天把本金平均买进同一批股票，之后一直不动，分红再投进去。主要看它。\n"
    + _f("- **沪深300**：价格指数，不含分红，每年天然少算 {csi300_drag}，只当大致参考。\n\n")
    + "两个参照都没有扣交易费用。")
RUNS_NO_BENCHMARKS = "这次回测较早，没有存下同期基准的数字。"
METRIC_HELP = {"sharpe": _f("按无风险利率为 0 算。实际约 {rf_real}，所以这里的数偏高。")}
RUNS_NO_CAGR = "不满一年，不折算"
RUNS_NO_BENCHMARKS_AGAIN = "点上面的“重跑这次”，新的结果里就有。"
RUNS_AGAIN = "重跑这次"
RUNS_AGAIN_CANNOT = "这次的设置没有存下来，或者现在已经不支持，没法照样重跑。"
YEARLY_EMPTY = "区间太短，还算不出收益。"
COMPARE_TITLE = "两次并排比"
COMPARE_HELP = "甲是先勾的那次，乙是后勾的那次。两次一样的设置写成灰的。"
COMPARE_GAP_HELP = "“乙比甲”红色是乙更好，绿色是乙更差。"
COMPARE_GAP = "乙比甲"
COMPARE_STOCKS_SAME = "两次是同一批，共 {n} 只"
COMPARE_STOCKS_DIFFER = "**两次的股票不是同一批，收益不能直接比**，差别可能只是换了股票。"
COMPARE_ONLY = "只有{mark}有的：{names}"
COMPARE_STOCKS_UNKNOWN = "有一次没有存下用了哪些股票，不知道两次是不是同一批。"
COMPARE_SPAN_DIFFER = "两次的区间不一样，下面只算都有的这一段：{first} 至 {last}。"
COMPARE_SPAN_APART = "**两次的区间没有重合**（甲 {a}，乙 {b}），下面各算各的，数字不能直接比。"
COMPARE_NO_EQUITY = "有一次没有存下每天的净值，没法并排比。换一次，或者重跑它。"

POOL_DEFAULT_PILL = "默认池子"

POOL_STATES_ASOF = "状态算到 {day}"
POOL_STATES_ASOF_MIXED = "状态算到 {day}，灰色的 {n} 只更早"
POOL_NO_STATES = "还没有状态：{who}。点右上角的“更新”就有了。"
POOL_NO_STATES_MANY = "还没有状态：{who}等 {n} 只。点右上角的“更新”就有了。"
POOL_STRATEGIES_BROKEN = "读不到策略参数（{why}），各策略的状态暂时算不出来。增删标的照常可用。"

POOL_ADD_HELP = ("之后“信号跟踪”每天算它的买卖信号。卖出信号只在策略自己由持有转为空仓的那天报一次，"
                 "自己决定买的票可能等不到，要靠记账时填的计划止损价。")
POOL_NO_LISTING = ("本地还没有可选标的的清单，没法核对 {symbol} 在不在扫描范围里。"
                   "到“信号池”页加载一次，或先跑一次“全市场扫描”。")
POOL_AS_OF = "清单是 {day} 的，可选 {n:,} 只"

POOL_LOAD = "加载可选标的清单"
POOL_LOAD_HINT = _f("要联网拉一份清单，约 {pool_fetch}。"
                    "可选的是沪深主板、非 ST、上市满 400 天的股票，约 {scan_pool}。")
POOL_REFRESH = "更新清单"
POOL_REFRESH_HELP = _f("联网重拉一份，约 {pool_fetch}。")
POOL_FETCHING = _f("正在联网拉清单，约 {pool_fetch}…")
POOL_FETCHED = "清单已更新到 {day}，共 {n:,} 只"
POOL_FETCH_FAILED = "清单没拉到（{why}）。暂时没法搜着加标的，上面表格里的“− 移除”照常可用。"
POOL_REFRESH_FAILED = "清单没拉到（{why}）。下面仍用旧的那份。"

JOURNAL_INTRO = ("送股、转增和现金分红也要记，在“其他记录”里。"
                 "不记**不会报错**，但持仓数和之后每一笔卖出的盈亏都会算错。")

JOURNAL_REPORT_INTRO = ("这些数是**按你记的账**算的，不是券商数据：漏记一笔，后面的数都会跟着错。"
                        "配股、要约收购没有自动处理，遇到时用“股数调整”手工记。")

JOURNAL_FIX_LINK = "去记账"
JOURNAL_MISSED_LINK = "去补记"
JOURNAL_LOOK_UP_LINK = "看记录"
JOURNAL_LOOKED_UP = "下面的历史记录里只列出了 {symbol}，改完点“清除筛选”就都回来了。"
JOURNAL_SAME_PROBLEM = "{message}（这样的记录有 {n:,} 笔）"
JOURNAL_OUTSIDE_POOL = "{names}不在信号池里，收不到卖出信号。加进去之后，也要策略自己先持有、再转为空仓才会报。"
JOURNAL_OUTSIDE_POOL_HELP = "更可靠的是记账时填好计划止损价：收盘跌破就提醒，在不在信号池里都一样。"
JOURNAL_OUTSIDE_POOL_LINK = "去信号池"
JOURNAL_PRICES_ASOF = "价格截至 {day}"
JOURNAL_PRICES_ASOF_MIXED = "价格截至 {day}，有的更早"
JOURNAL_PRICES_BEHIND = "{names}的价格只更新到 {day}，盈亏和止损提醒都按那天算。"
JOURNAL_NO_CURVE = "还没有已平仓的交易——有了之后这里会多出一条累计盈亏曲线。"

JOURNAL_WEIGHTS_TITLE = "持仓占比（按市值）"
JOURNAL_WEIGHTS_FORMS = {"bars": "占比条", "donut": "环形图"}
JOURNAL_WEIGHTS_FORM_LABEL = "持仓占比的画法"
JOURNAL_WEIGHTS_OTHERS = "其他 {n} 只"
JOURNAL_WEIGHTS_BY_COST = "按成本"

JOURNAL_SOURCE_HELP = "照哪个策略的信号做的，还是自己决定的。“持仓与盈亏”页按它分开算胜率。"

JOURNAL_STOP_HELP = "可以不填。填了之后，哪天收盘价跌破它就提醒。"
JOURNAL_FEE_HELP = "自动估的，和券商实际扣的有出入就改掉。"

STOP_BREACH = "**{name}跌破了计划止损价**：{day}收盘 {close}，止损价 {stop}，{run}。"
STOP_FIRST_DAY = "当天刚跌破"
STOP_DAYS_BELOW = "已连续 {n} 个交易日"
STOP_ADJUSTED = "{stop}（已按除权折算）"
STOP_BREACH_HELP = "拿**收盘价**比：盘中碰到、收盘又回来的不算。"
STOP_SEEN = "知道了"
STOP_SEEN_HELP = "先不提醒这一只。改了止损价、又买了，或者涨回去之后再次跌破，会重新提醒。"
STOP_SEEN_DONE = "{name}先不提醒了，情况有变时再说。"
STOP_SEEN_FAILED = "没能记住“知道了”（{why}），这条提醒还会出现。"
STOP_CHANGE = "改止损"
STOP_CHANGE_TITLE = "改止损价：{name}"
STOP_CHANGE_CLOSE = "{close}（{day}收盘）"
STOP_CHANGE_NO_PRICE = "还没有行情"
STOP_CHANGE_NOW = "现在的止损价"
STOP_CHANGE_NEW = "新的止损价"
STOP_CHANGE_NEW_LOTS = "新的止损价（没卖完的 {n} 笔买入都改成它）"
STOP_CHANGE_EMPTY = "空着就是不设止损"
STOP_CHANGE_HELP = ("按现在的价位填。买入之后除过权的，“记账”页里记的是折回买入那天的价位，"
                    "和这里不一样。")
STOP_CHANGE_SAVE = "保存"
STOP_COLUMN_HELP = "点一下就能改。分几次买、填的不一样时取最高的那个；除过权的已折到现在的价位。"
STOP_PRICES_BEHIND = "{names}的价格只更新到 {day}，之后有没有跌破计划止损价还没核对。"
STOP_NO_PRICES = "{names}还没有行情，没法核对计划止损价。"
STOP_LEDGER_UNREADABLE = "交易记录读不出来，持仓有没有跌破计划止损价没法核对。"
STOP_LEDGER_LINK = "看原因"

PRICES_ALL = "持仓"
PRICES_UPDATE = "点右上角的“更新”补上。"
PRICES_HELP = "更新过还是旧的，是数据源里没有它的新数据，这样的只能自己盯。"


JOURNAL_RESTORE_HELP = "只留一版：每次记一笔、导入、保存修改或删除之前的那一份。"
JOURNAL_RESTORE_NONE = "还没有上一版备份：第一次保存之后才会有。"
JOURNAL_RESTORE_TITLE = "恢复上一版"
JOURNAL_RESTORE_ASK = "要把记录换回上一版吗？"
JOURNAL_RESTORE_BACK = "这 {n:,} 条会回来："
JOURNAL_RESTORE_GONE = "这 {n:,} 条会消失："
JOURNAL_RESTORE_REVERTED = "这 {n:,} 条会改回原来的内容："
JOURNAL_RESTORE_COLUMNS = "{record}，改回{columns}"
JOURNAL_RESTORE_LOSES = "表里另有 {n:,} 行改动还没保存，换回之后就没有了。"
JOURNAL_RESTORE_UNDO = "现在这一版会留着，换错了再点一次“恢复上一版”就换回来。"
JOURNAL_RESTORE_SAME = "上一版和现在的记录一模一样，没有可以换回的。"
JOURNAL_RESTORE_UNREADABLE = "上一版读不出来，没法换回（{why}）。现在的记录没有受影响。"
JOURNAL_RESTORE_OK = "恢复"

JOURNAL_DELETE_TITLE = "删除记录"
JOURNAL_DELETE_ASK = "要删除这一条记录吗？"
JOURNAL_DELETE_ALSO_SAVES = "表里另有 {n:,} 行改动还没保存，会一起保存。"
JOURNAL_DELETE_FADING = ("“恢复上一版”现在还能换回下面这 {n:,} 条。这次删除之后就换不回来了"
                         "——还想要的话，先点“取消”，再去恢复。")
JOURNAL_DELETE_UNDO = "这一条删错了，可以用表格下面的“恢复上一版”换回。"
JOURNAL_DELETE_CANCEL = "取消"
JOURNAL_DELETE_OK = "删除"
JOURNAL_DELETE_GONE = "这一条已经不在记录里了（可能在别处删过），表格已经换成最新的。"

_EXPORT_SCOPE = "导出的是**当前筛选出来的这些行**。"
JOURNAL_EXPORT_HELP: dict[str, str] = {
    "csv": _EXPORT_SCOPE + "格式与系统保存的相同，可以直接放回去，长期备份就用它。",
    "xlsx": _EXPORT_SCOPE,
}

JOURNAL_CHECK_KEY = "核对"
JOURNAL_MORE = "更多：佣金与印花税、成交时刻、备注"
JOURNAL_LOG_TITLE = "历史记录"
JOURNAL_LOG_COUNT = "共 {n:,} 条"
JOURNAL_FILTER = "筛选"
JOURNAL_FILTERED = "筛出 {shown:,} / {total:,} 条：{summary}"
JOURNAL_FILTER_CLEAR = "清除筛选"
JOURNAL_FILTER_NONE = "没有符合条件的记录——把筛选条件放宽些，或点“清除筛选”。"

JOURNAL_PNL_HINT = ("金额是**元**，不算收益率：账上没有记本金。\n\n"
                    f"一次卖出卖的是分两次买进的股票，算两笔；平手算负。平仓不满 {_MIN_CLOSED} 笔只写几胜几负。")
JOURNAL_UNPRICED = "{n} 只持仓无市价，未计入市值与浮动盈亏。"

JOURNAL_EMPTY = ("还没有任何记录——在上面“记一笔”填一笔，或在“信号”页点“记一笔”。"
                 "以前的成交可以用“导入交割单”一次记进来。")

JOURNAL_ADJUST_HELP = "送股、转增、拆股填正数，缩股填负数。"
JOURNAL_ADJUST_PLACEHOLDER = "100 或 -50"
JOURNAL_DIVIDEND_HELP = "税后实际到账的金额。之后补扣的红利税，填进这一笔的“佣金”。"
JOURNAL_IMPORT_TITLE = "导入交割单"
JOURNAL_IMPORT_PICK = "券商软件导出的文件"
JOURNAL_IMPORT_HELP = ("券商软件里导出的“交割单”“历史成交”或“当日成交”，Excel、CSV、文本都可以。"
                       "姓名、账号、余额不读，文件本身也不保存。")
JOURNAL_IMPORT_MISSING = "没认出{names}是哪一列，请指一下："
JOURNAL_IMPORT_CHOOSE = "选一列"
JOURNAL_IMPORT_NO_DATE = "文件里没有日期，整份都按这一天记："
JOURNAL_IMPORT_NO_DATE_HELP = "“当日成交”不写日期。里面不止一天的话，换成“历史成交”或“交割单”再导一次。"
JOURNAL_IMPORT_FRESH = "会导入 **{n:,}** 条"
JOURNAL_IMPORT_NOTHING = "没有要导入的"
JOURNAL_IMPORT_BOOKED = "{n:,} 条账本里已经有了"
JOURNAL_IMPORT_BROKEN = "{n:,} 条读不懂"
JOURNAL_IMPORT_SKIPPED = "另外跳过 {n:,} 条不是成交的：{what}。"
JOURNAL_IMPORT_ROW = "第 {rows} 行：{why}"
JOURNAL_IMPORT_CAREFUL = "导入前先核对一下："
JOURNAL_IMPORT_MORE = "还有 {n:,} 条没列出来"
JOURNAL_IMPORT_ESTIMATED = "文件里没有{names}，是按系统的算法估的，和实际扣的会有出入。导入之后可以在表里改。"
JOURNAL_IMPORT_SOURCE_HELP = "整批记成同一个来源，导入之后可以在下面的表里逐条改。"
JOURNAL_IMPORT_DO = "导入 {n:,} 条"
JOURNAL_IMPORT_FILTER = "刚导入的"
JOURNAL_IMPORT_DONE = "已导入 {n:,} 条，下面只列出了它们。导错了就点“恢复上一版”，整批一起撤回。"
JOURNAL_IMPORT_ALREADY = "这些记录账本里已经有了，没有重复导入。"
JOURNAL_IMPORT_UNSAVED = "还没有导入：下面的表里有 {n:,} 行改动没保存。先点“保存修改”，再点一次导入。"

JOURNAL_PREFILLED = "已按“{source} / {day}”那条信号预填。"
JOURNAL_PREFILL_DATE = "日期是信号日的下一个交易日。"
JOURNAL_PREFILL_DATE_EARLY = "**最早 {day} 才能成交**，那天还没到，日期先空着。"
JOURNAL_PREFILL_DATE_UNKNOWN = "查不到信号日的下一个交易日，日期先空着。"
JOURNAL_PREFILL_SHARES = "股数是账上现在持有的 {shares} 股。"
JOURNAL_PREFILL_NO_HOLDING = "账上没有它的持仓，股数先空着。"
JOURNAL_PREFILL_FIX = "与实际不符的请改掉。"
JOURNAL_PREFILLED_STOP = "已按跌破止损的提醒预填。日期是今天，"
JOURNAL_PREFILLED_MISSED = ("已填好代码和方向，用来补记当初的买入。日期要早于那笔卖出，先空着。"
                            "如果少记的是送股、转增，改在下面的“其他记录”里记。")

EMPTY_STATES: dict[str, str] = {
    "backtest": _f("还没有回测结果——点上方的“{start}”跑一次。", start=CONSOLE_START["backtest"]),
    "kline": _f("本地还没有任何行情——点右上角的“{update}”就有了。", update=UPDATE_START),
    "signal": _f("还没有信号记录——点右上角的“{update}”跑一次。", update=UPDATE_START),
    "scan": _f("还没有全市场扫描结果——点右上角的“{update}”跑一次"
               "（全量要很久，第一次先去“任务控制台”点“{trial}”更稳）。",
               trial=CONSOLE_TRIAL_LABEL, update=UPDATE_START),
}
