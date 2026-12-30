from __future__ import annotations

import base64
import html as _html
import re
import unicodedata
from collections.abc import Sequence

import streamlit as st
from quant.report import fmt, palette

PRIMARY = palette.PRIMARY
BACKGROUND = palette.BACKGROUND
SURFACE = palette.SURFACE
TEXT = palette.TEXT

MUTED = fmt.NEUTRAL
HAIRLINE = palette.HAIRLINE
UP = fmt.UP
DOWN = fmt.DOWN
PRIMARY_DIM = palette.PRIMARY_DIM
MUTED_DIM = palette.MUTED_DIM
MUTED_ON_DIM = palette.MUTED_ON_DIM
WARN = palette.WARN
WARN_DIM = palette.WARN_DIM

PRIMARY_RAMP = palette.PRIMARY_RAMP

PALETTE = {
    "PRIMARY": PRIMARY, "BACKGROUND": BACKGROUND, "SURFACE": SURFACE, "TEXT": TEXT,
    "MUTED": MUTED, "HAIRLINE": HAIRLINE, "UP": UP, "DOWN": DOWN,
    "PRIMARY_DIM": PRIMARY_DIM, "MUTED_DIM": MUTED_DIM, "MUTED_ON_DIM": MUTED_ON_DIM,
    "WARN": WARN, "WARN_DIM": WARN_DIM,
    **{f"PRIMARY_RAMP_{i}": color for i, color in enumerate(PRIMARY_RAMP)},
}

SERIF = '"Songti SC", STSong, "Noto Serif SC", serif'
# 排第一的那个只含 0–9 和数里的标点（见 config.toml 的 fontFaces），别的字落到后面的字体上。
SANS = '"TAPE Digits", "PingFang SC", "Noto Sans SC", "Helvetica Neue", sans-serif'
MONO = palette.MONO

BRAND = "TAPE"
BRAND_SUB = "A股日线信号"
PAGE_TITLE = f"{BRAND} · {BRAND_SUB}"
BRAND_LOGO_SIZE = "large"
SIDEBAR_WIDTH = 240
NAV_KEY = "sidebar_nav"
UPDATE_START_KEY = "update_start"
UPDATE_STOP_KEY = "update_stop"
WATCH_STOP_KEY = "watch_stop"
WATCH_START_KEY = "watch_start"

# 字体栈自带双引号，所以 font-family 的值用单引号包，否则 SVG 是非法 XML。
# st.logo 会把整张图等比缩到 32px 高：画布加高，字反而变小。
BRAND_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="180" height="36" '
    'viewBox="0 0 180 36">'
    f"<text x='1' y='20' font-family='{SERIF}' font-size='24' font-weight='700' "
    f"letter-spacing='6' fill='{TEXT}'>{BRAND}</text>"
    f"<text x='2' y='34' font-family='{SANS}' font-size='13' "
    f"letter-spacing='1' fill='{MUTED}'>{BRAND_SUB}</text>"
    "</svg>"
)
BRAND_LOGO = ("data:image/svg+xml;base64,"
              + base64.b64encode(BRAND_SVG.encode("utf-8")).decode("ascii"))

# 只写 .qd-* 的选择器，且一条规则的选择器不要跨行：tests/test_theme.py 按行检查，跨行的会漏检。
# 长度只用 0.25rem 的倍数（0.125rem 只用来微调），字号只用七档，行高跟着字号走：测试会逐条核对。
CSS = f""":root {{
  --qd-primary: {PRIMARY};
  --qd-warn: {WARN};
  --qd-text: {TEXT};
  --qd-muted: {MUTED};
  --qd-hairline: {HAIRLINE};
  --qd-surface: {SURFACE};
  --qd-up: {UP};
  --qd-down: {DOWN};
  --qd-serif: {SERIF};
  --qd-sans: {SANS};
  --qd-mono: {MONO};
}}
/* 和按钮一样高：右边的按钮时有时无，矮下去的话整页会跳一下。 */
.qd-head {{
  display: flex;
  align-items: center;
  min-height: 2.5rem;
}}
.qd-head-line {{
  border-bottom: 1px solid var(--qd-hairline);
  padding-top: 0.25rem;
  margin-bottom: 1rem;
}}
.qd-title {{
  font-family: var(--qd-serif);
  font-size: 1.5rem;
  font-weight: 700;
  line-height: 2rem;
  color: var(--qd-text);
  white-space: nowrap;
  flex-shrink: 0;
}}
.qd-head-status {{
  display: flex;
  align-items: center;
  gap: 0.25rem;
  white-space: nowrap;
}}
/* 页面两边的留白框架定成 5rem，窄窗口里内容只剩一半宽。配置里没有选项，所以破例写它的标识，只改左右两边。框架改了名字的话留白回到 5rem，不报错。 */
[data-testid="stMainBlockContainer"] {{
  padding-left: 2rem;
  padding-right: 2rem;
}}
/* 提示条原来在右上角，正好盖住“更新”。框架不给位置选项，所以破例写它的类名。 */
.stToastContainer {{
  top: 0.25rem;
  right: auto;
  left: 50%;
  transform: translateX(-50%);
}}
/* 主按钮上的字框架写死成白色，压在琥珀色上对比度只有 2.7。框架不给选项，所以破例写它的标识，只改字的颜色。 */
[data-testid^="stBaseButton-primary"]:enabled {{
  color: {BACKGROUND};
}}
/* 和标题排在一行的按钮框架定成 2.5rem 高，比标题还高。这一版的按钮没有尺寸选项，所以破例按这几个按钮的 key 写，只改高度。 */
.st-key-{UPDATE_START_KEY} button, .st-key-{UPDATE_STOP_KEY} button, .st-key-{WATCH_STOP_KEY} button, .st-key-{WATCH_START_KEY} button {{
  min-height: 2rem;
}}
/* 侧栏菜单框架排成每行 1.75rem、行与行不留空，挤。链接没有尺寸选项，所以破例按菜单容器的 key 写，只改行高和行距。 */
.st-key-{NAV_KEY} a {{
  min-height: 2rem;
  margin-top: 0.25rem;
  margin-bottom: 0.25rem;
}}
.qd-section {{
  font-family: var(--qd-serif);
  font-size: 1.125rem;
  font-weight: 400;
  line-height: 1.75rem;
  color: var(--qd-text);
  border-bottom: 1px solid var(--qd-hairline);
  padding-bottom: 0.25rem;
  margin: 1rem 0 0.5rem;
}}
.qd-section-pill {{
  margin-left: 0.5rem;
}}
/* 右端要放按钮的标题行：标题自己不画线，线由紧跟在这一行下面的 qd-section-rule 画，才能一直画到按钮底下。
   行高定成按钮的高：按钮来去的时候，下面的内容不跳。线上面留 0.25rem，按钮才不会贴在线上。 */
.qd-section-bare {{
  line-height: 2rem;
  border-bottom: 0;
  padding-bottom: 0;
  margin-bottom: 0;
}}
.qd-section-rule {{
  border-bottom: 1px solid var(--qd-hairline);
  margin: 0.25rem 0 0.5rem;
}}
/* 字体、字重都要写明：不写就继承标题的，宋体里的数字不是等宽的。行高也要写：继承标题的话，这一行会被撑高一两个像素。 */
.qd-section-note {{
  margin-left: 0.5rem;
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  font-weight: 400;
  line-height: 1.25rem;
  color: var(--qd-muted);
  white-space: nowrap;
}}
.qd-quote {{
  position: relative;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  column-gap: 0.75rem;
  color: var(--qd-text);
}}
/* 提示框以整行定位，不以圆点定位：圆点在行的中间，这段说明又是最长的，从圆点往哪边展开都会伸出窗口。 */
.qd-quote .qd-help-dot {{
  position: static;
}}
.qd-quote .qd-help-tip {{
  top: 100%;
  left: 0;
  width: 32rem;
  margin-top: 0.25rem;
}}
.qd-quote .qd-help-end .qd-help-tip {{
  left: auto;
  right: 0;
}}
.qd-quote-name {{
  font-family: var(--qd-serif);
  font-size: 1.25rem;
  font-weight: 700;
  line-height: 1.75rem;
}}
.qd-quote-code {{
  font-family: var(--qd-mono);
  font-size: 0.875rem;
  line-height: 1.25rem;
  color: var(--qd-muted);
}}
.qd-quote-price {{
  font-family: var(--qd-mono);
  font-variant-numeric: tabular-nums;
  font-size: 1.25rem;
  font-weight: 500;
  line-height: 1.75rem;
}}
.qd-quote-change {{
  font-family: var(--qd-mono);
  font-variant-numeric: tabular-nums;
  font-size: 1rem;
  line-height: 1.5rem;
}}
.qd-list-head {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  column-gap: 0.5rem;
  min-height: 1.75rem;
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.25rem;
  font-variant-numeric: tabular-nums;
  color: var(--qd-muted);
}}
.qd-pager {{
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.25rem;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  color: var(--qd-muted);
}}
.qd-metric {{
  border-left: 2px solid var(--qd-hairline);
  padding: 0.125rem 0 0.125rem 0.75rem;
}}
.qd-metric-label {{
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  line-height: 1.25rem;
  color: var(--qd-muted);
  white-space: nowrap;
}}
.qd-metric-value {{
  font-family: var(--qd-mono);
  font-variant-numeric: tabular-nums;
  font-size: 1.5rem;
  font-weight: 500;
  line-height: 2rem;
  color: var(--qd-text);
}}
.qd-metric-sub {{
  font-family: var(--qd-sans);
  font-variant-numeric: tabular-nums;
  font-size: 0.75rem;
  line-height: 1.25rem;
  color: var(--qd-muted);
}}
.qd-pair {{
  display: flex;
  align-items: baseline;
  column-gap: 1rem;
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  font-variant-numeric: tabular-nums;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
.qd-pair-mark {{
  flex: none;
  font-weight: 500;
}}
.qd-pair-parts {{
  display: flex;
  flex-wrap: wrap;
  column-gap: 1rem;
}}
.qd-pair-key {{
  display: inline-block;
  width: 0.75rem;
  height: 0.75rem;
  margin-right: 0.5rem;
}}
.qd-pair-same {{
  color: var(--qd-muted);
}}
.qd-compare {{
  width: 100%;
  border-collapse: collapse;
  font-size: 0.875rem;
  font-variant-numeric: tabular-nums;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
.qd-compare-head, .qd-compare-label {{
  font-family: var(--qd-sans);
  font-size: 0.8125rem;
  font-weight: 400;
  color: var(--qd-muted);
}}
.qd-compare-head, .qd-compare-value {{
  text-align: right;
}}
.qd-compare-label {{
  text-align: left;
}}
.qd-compare-value {{
  font-family: var(--qd-mono);
}}
.qd-compare-head, .qd-compare-label, .qd-compare-value {{
  width: 25%;
  padding: 0.25rem 0;
  border-bottom: 1px solid var(--qd-hairline);
}}
.qd-num {{
  font-family: var(--qd-mono);
  font-variant-numeric: tabular-nums;
  text-align: right;
}}
.qd-up {{
  color: var(--qd-up);
}}
.qd-down {{
  color: var(--qd-down);
}}
/* 字重要写明：徽标会放进加粗的标题里，不写就会跟着变粗。 */
.qd-pill {{
  display: inline-block;
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  font-weight: 500;
  line-height: 1rem;
  padding: 0.125rem 0.5rem;
  border-radius: 0.25rem;
  white-space: nowrap;
  vertical-align: middle;
}}
.qd-pill-running {{
  color: {PRIMARY};
  background: {PRIMARY_DIM};
}}
/* 进度画成徽标底边的一条线，长度写在 style 里。 */
.qd-pill-progress {{
  background-image: linear-gradient(var(--qd-primary), var(--qd-primary));
  background-position: left bottom;
  background-repeat: no-repeat;
  background-size: 0 2px;
}}
/* 成功的和空闲的一个样，失败的和数据旧了的一个样：红和绿只留给涨跌和盈亏。 */
.qd-pill-success {{
  color: {MUTED_ON_DIM};
  background: {MUTED_DIM};
}}
.qd-pill-failed {{
  color: {WARN};
  box-shadow: inset 0 0 0 1px {WARN};
}}
.qd-pill-idle {{
  color: {MUTED_ON_DIM};
  background: {MUTED_DIM};
}}
.qd-flow {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  margin: 0.25rem 0 1rem;
}}
.qd-flow-step {{
  font-family: var(--qd-sans);
  font-size: 0.8125rem;
  line-height: 1.25rem;
  color: var(--qd-text);
  background: {MUTED_DIM};
  border-left: 2px solid var(--qd-muted);
  padding: 0.25rem 0.5rem;
}}
.qd-flow-arrow {{
  font-family: var(--qd-mono);
  color: var(--qd-muted);
}}
.qd-rail {{
  font-family: var(--qd-mono);
  font-size: 1rem;
  line-height: 1;
  color: var(--qd-muted);
  padding-left: 1.25rem;
}}
.qd-rail::after {{ content: "↓"; }}
/* 要比节标题小一档：卡片排在节标题下面，字号一样的话，粗体的卡片标题反而比节标题显眼。 */
.qd-task-title {{
  font-family: var(--qd-serif);
  font-size: 1rem;
  font-weight: 700;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
.qd-task-lead {{
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.5rem;
  color: var(--qd-muted);
}}
.qd-task-status {{
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
.qd-task-lead + .qd-task-status {{
  margin-top: 0.25rem;
}}
.qd-task-status-key {{
  display: inline-block;
  font-size: 0.75rem;
  color: var(--qd-muted);
  margin-right: 0.5rem;
}}
.qd-strip {{
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
.qd-strip-title {{
  font-family: var(--qd-serif);
  font-size: 1rem;
  font-weight: 700;
}}
.qd-strip-status {{
  margin-left: 0.75rem;
}}
.qd-callout {{
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.5rem;
  color: var(--qd-text);
  background: {MUTED_DIM};
  border-left: 2px solid var(--qd-primary);
  padding: 0.75rem 1rem;
}}
.qd-notice {{
  position: relative;
  padding-left: 1rem;
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
/* top 是把圆点放到第一行正中：行高减去圆点，再对半分。 */
.qd-notice::before {{
  content: "";
  position: absolute;
  left: 0.125rem;
  top: calc((1.5rem - 0.375rem) / 2);
  width: 0.375rem;
  height: 0.375rem;
  border-radius: 50%;
  background: var(--qd-warn);
}}
.qd-notice-plain::before {{
  background: var(--qd-primary);
}}
.qd-notice + .qd-notice {{
  margin-top: 0.25rem;
}}
.qd-lines {{
  margin: 0;
  padding-left: 1.25rem;
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  font-variant-numeric: tabular-nums;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
/* 提示框以整行定位，不以圆点定位：圆点在句尾，从那里向右展开会伸出视口。 */
.qd-notice .qd-help-dot {{
  position: static;
}}
.qd-notice .qd-help-tip {{
  top: 100%;
  left: 1rem;
  max-width: calc(100% - 1rem);
  margin-top: 0.25rem;
}}
.qd-minihead {{
  font-family: var(--qd-sans);
  font-size: 1rem;
  font-weight: 500;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
.qd-weights {{
  display: grid;
  grid-template-columns: max-content minmax(3rem, 1fr) max-content max-content max-content;
  column-gap: 0.75rem;
  row-gap: 0.5rem;
  align-items: center;
  margin: 0.25rem 0 0.5rem;
  font-family: var(--qd-mono);
  font-variant-numeric: tabular-nums;
  font-size: 0.8125rem;
  line-height: 1.25rem;
  color: var(--qd-text);
}}
.qd-weights-track {{
  height: 0.5rem;
  background: var(--qd-hairline);
}}
.qd-weights-fill {{
  display: block;
  height: 100%;
  min-width: 2px;
  background: var(--qd-muted);
}}
.qd-weights-pct {{
  text-align: right;
  white-space: nowrap;
}}
.qd-weights-value {{
  text-align: right;
  white-space: nowrap;
  color: var(--qd-muted);
}}
.qd-weights-flag {{
  white-space: nowrap;
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  color: var(--qd-muted);
}}
.qd-donut {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 0.75rem 2rem;
  margin: 0.25rem 0 0.5rem;
}}
.qd-donut-img {{
  flex: none;
  width: 10rem;
  height: 10rem;
}}
.qd-donut-list {{
  display: grid;
  grid-template-columns: max-content max-content max-content max-content max-content;
  column-gap: 0.75rem;
  row-gap: 0.5rem;
  align-items: center;
  font-family: var(--qd-mono);
  font-variant-numeric: tabular-nums;
  font-size: 0.8125rem;
  line-height: 1.25rem;
  color: var(--qd-text);
}}
.qd-donut-key {{
  width: 0.75rem;
  height: 0.75rem;
  background: var(--qd-muted);
}}
.qd-donut-key-0 {{ background: {PRIMARY_RAMP[0]}; }}
.qd-donut-key-1 {{ background: {PRIMARY_RAMP[1]}; }}
.qd-donut-key-2 {{ background: {PRIMARY_RAMP[2]}; }}
.qd-donut-key-3 {{ background: {PRIMARY_RAMP[3]}; }}
.qd-donut-key-4 {{ background: {PRIMARY_RAMP[4]}; }}
.qd-donut-pct {{
  text-align: right;
  white-space: nowrap;
}}
.qd-donut-value {{
  text-align: right;
  white-space: nowrap;
  color: var(--qd-muted);
}}
.qd-donut-flag {{
  white-space: nowrap;
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  color: var(--qd-muted);
}}
.qd-manual-row {{
  display: flex;
  align-items: center;
  gap: 0.5rem;
  min-height: 2rem;
}}
.qd-manual-row .qd-manual {{ flex: none; white-space: nowrap; }}
.qd-manual-text {{
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.25rem;
  color: var(--qd-muted);
}}
.qd-manual {{
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  line-height: 1rem;
  color: var(--qd-muted);
  box-shadow: inset 0 0 0 1px {MUTED_DIM};
  border-radius: 0.25rem;
  padding: 0.125rem 0.5rem;
}}
/* 一排卡片：够宽时每张至少占 15%，最多六张一行；容器窄于 56rem 时每张至少占 30%，换成三张一行。
   中间那一项在 56rem 两侧一正一负、数值极大，clamp 就只会落在两头。不用容器查询：那会让“？”的提示框被后面的内容盖住。 */
.qd-card-row {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(clamp(15%, (56rem - 100%) * 999, 30%), 1fr));
  column-gap: 1rem;
  row-gap: 0.5rem;
}}
.qd-card {{
  border-left: 2px solid var(--qd-hairline);
  padding: 0.125rem 0 0.125rem 0.75rem;
  margin-bottom: 0.5rem;
}}
.qd-card-label {{
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  line-height: 1.25rem;
  color: var(--qd-muted);
  white-space: nowrap;
}}
/* 只包住数值：放到整张卡上的话，有的浏览器里“？”提示框会被旁边的卡盖住。 */
.qd-card-fit {{
  container-type: inline-size;
}}
.qd-card-value {{
  font-family: var(--qd-mono);
  font-variant-numeric: tabular-nums;
  font-size: min(1.25rem, 20cqi);
  font-weight: 500;
  line-height: 1.2;
  color: var(--qd-text);
}}
.qd-card-sub {{
  font-family: var(--qd-mono);
  font-variant-numeric: tabular-nums;
  font-size: 0.8125rem;
  line-height: 1.25rem;
}}
.qd-card-img {{
  display: block;
  width: 100%;
  height: 2rem;
  margin: 0.25rem 0 0.125rem;
}}
.qd-card-note {{
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  line-height: 1.25rem;
  color: var(--qd-muted);
}}
.qd-stale .qd-card-value, .qd-stale .qd-card-sub {{
  color: var(--qd-muted);
}}
.qd-pill-stale {{
  color: {WARN};
  box-shadow: inset 0 0 0 1px {WARN};
}}
.qd-facts {{
  display: grid;
  grid-template-columns: 5.5rem 1fr;
  align-items: baseline;
  font-family: var(--qd-sans);
  font-size: 0.875rem;
  line-height: 1.5rem;
  color: var(--qd-text);
}}
.qd-facts-untitled {{
  grid-template-columns: 1fr;
}}
.qd-facts-title {{
  color: var(--qd-muted);
}}
.qd-facts-body {{
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  column-gap: 1rem;
}}
.qd-facts-label {{
  color: var(--qd-muted);
}}
.qd-facts-value {{
  font-variant-numeric: tabular-nums;
}}
.qd-facts-label + .qd-facts-value {{
  margin-left: 0.5rem;
}}
.qd-facts-asof {{
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  color: var(--qd-muted);
}}
.qd-facts-asof .qd-pill {{
  margin-left: 0.5rem;
}}
.qd-stale .qd-facts-value {{
  color: var(--qd-muted);
}}
.qd-status {{
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
}}
/* 字体、字重都要写明：圆点会放进别的字体、加粗的标题里，不写就会继承过来。 */
.qd-help-dot {{
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
  width: 1rem;
  height: 1rem;
  margin-left: 0.25rem;
  border: 1px solid var(--qd-muted);
  border-radius: 50%;
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  font-weight: 400;
  line-height: 1;
  color: var(--qd-muted);
  vertical-align: middle;
  cursor: help;
}}
.qd-help-line {{
  font-family: var(--qd-sans);
  font-size: 0.75rem;
  line-height: 1.25rem;
  color: var(--qd-muted);
}}
.qd-help-dot:hover, .qd-help-dot:focus-visible {{
  color: var(--qd-text);
  border-color: var(--qd-text);
  outline: none;
}}
/* 数字卡片上的圆点平时看不见，鼠标移到卡片上、或者按 Tab 走到它时才出现。用透明而不是藏起来：藏起来键盘就走不到了。 */
.qd-card .qd-help-dot, .qd-metric .qd-help-dot {{
  opacity: 0;
}}
.qd-card:hover .qd-help-dot, .qd-metric:hover .qd-help-dot, .qd-card .qd-help-dot:focus-visible, .qd-metric .qd-help-dot:focus-visible {{
  opacity: 1;
}}
.qd-help-tip {{
  display: none;
  position: absolute;
  top: 1.25rem;
  left: -0.5rem;
  z-index: 20;
  box-sizing: border-box;
  width: 15rem;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--qd-hairline);
  border-radius: 0.25rem;
  background: var(--qd-surface);
  box-shadow: 0 0.25rem 1rem rgba(0, 0, 0, 0.4);
  color: var(--qd-text);
  font-family: var(--qd-sans);
  font-size: 0.8125rem;
  font-weight: 400;
  line-height: 1.25rem;
  text-align: left;
  text-transform: none;
  white-space: normal;
  cursor: auto;
}}
.qd-help-wide .qd-help-tip {{
  width: 22rem;
}}
.qd-help-end .qd-help-tip {{
  left: auto;
  right: -0.5rem;
}}
/* 不用 :focus：鼠标点一下也会触发，提示框会一直挂着。 */
.qd-help-dot:hover .qd-help-tip, .qd-help-dot:focus-visible .qd-help-tip {{
  display: block;
}}
/* p、ul 要写 font-size: inherit：Streamlit 给它们直接定了 1rem，继承不到提示框的字号。 */
.qd-help-dot .qd-help-tip p {{
  margin: 0 0 0.5rem;
  font-size: inherit;
}}
.qd-help-dot .qd-help-tip ul {{
  margin: 0 0 0.5rem;
  padding-left: 1rem;
  font-size: inherit;
}}
.qd-help-dot .qd-help-tip li {{
  margin: 0 0 0.25rem;
}}
.qd-help-dot .qd-help-tip > :last-child {{
  margin-bottom: 0;
}}
"""



# 与 quant.runner.view 的 PILL_* 是同一套词：对不上的会被 pill() 当成 idle 画成灰色，不报错。
_PILL_KINDS = ("running", "success", "failed", "idle")
_INLINE_COLORS = frozenset(PALETTE.values())


def _esc(text) -> str:
    return _html.escape(str(text), quote=True)


def pill(text: str, kind: str, tooltip: str = "") -> str:
    css = kind if kind in _PILL_KINDS else "idle"
    title = f' title="{_esc(tooltip)}"' if tooltip else ""
    return f'<span class="qd-pill qd-pill-{css}"{title}>{_esc(text)}</span>'


def stale_pill(text: str) -> str:
    return f'<span class="qd-pill qd-pill-stale">{_esc(text)}</span>'


def stale(html: str) -> str:
    return f'<div class="qd-stale">{html}</div>'


def progress_pill(text: str, ratio: float | None) -> str:
    style = "" if ratio is None else f' style="background-size: {ratio:.0%} 2px"'
    return f'<span class="qd-pill qd-pill-running qd-pill-progress"{style}>{_esc(text)}</span>'


def page_head(title: str, *, help: str = "") -> str:
    dot = help_dot(help, wide=True) if help else ""
    return f'<div class="qd-head"><span class="qd-title">{_esc(title)}{dot}</span></div>'


def head_status(pill_html: str, *, help: str) -> str:
    return f'<div class="qd-head-status">{pill_html}{help_dot(help, align="end", wide=True)}</div>'


def head_line() -> str:
    return '<div class="qd-head-line"></div>'


def section(title: str, pill_html: str = "", *, note: str = "", help: str = "", help_align: str = "start",
            help_wide: bool = False, bare: bool = False) -> str:
    """title 是宋体，里面的数字和别处不是一种字体：个数、时间这类会变的写进 note。
    右端要并排放按钮的传 bare，下面的线另用 section_rule 画。
    """
    aside = f'<span class="qd-section-note">{_esc(note)}</span>' if note else ""
    dot = help_dot(help, align=help_align, wide=help_wide) if help else ""
    right = f'<span class="qd-section-pill">{pill_html}</span>' if pill_html else ""
    kind = " qd-section-bare" if bare else ""
    return f'<div class="qd-section{kind}">{_esc(title)}{aside}{dot}{right}</div>'


def section_rule() -> str:
    return '<div class="qd-section-rule"></div>'


def list_head(text: str, pill_html: str = "") -> str:
    return f'<div class="qd-list-head"><span>{_esc(text)}</span>{pill_html}</div>'


def quote(name: str, code: str, price: str = "", change: str = "", color: str | None = None,
          pill_html: str = "", *, help: str = "", help_align: str = "start") -> str:
    if color is not None and color not in _INLINE_COLORS:
        raise ValueError(f"内联色值必须来自色板，收到 {color!r}")
    style = f' style="color: {color}"' if color is not None else ""
    dot = help_dot(help, align=help_align) if help else ""
    return (f'<div class="qd-quote"><span class="qd-quote-name">{_esc(name)}</span>'
            f'<span class="qd-quote-code">{_esc(code)}</span>'
            f'<span class="qd-quote-price"{style}>{_esc(price)}</span>'
            f'<span class="qd-quote-change"{style}>{_esc(change)}</span>'
            f"<span>{pill_html}{dot}</span></div>")


def pager(at: int, total: int) -> str:
    return f'<div class="qd-pager">{at:,} / {total:,}</div>'


def metric(label: str, value: str, color: str | None = None, *, subs: tuple[str, ...] = (),
           help: str = "", help_align: str = "start") -> str:
    style = ""
    if color is not None:
        if color not in _INLINE_COLORS:
            raise ValueError(f"内联色值必须来自色板，收到 {color!r}")
        style = f' style="color: {color}"'
    dot = help_dot(help, align=help_align)
    return (f'<div class="qd-metric"><div class="qd-metric-label">{_esc(label)}{dot}</div>'
            f'<div class="qd-metric-value"{style}>{_esc(value)}</div>'
            + "".join(f'<div class="qd-metric-sub">{_esc(s)}</div>' for s in subs) + "</div>")


def pair_line(mark: str, color: str, parts: Sequence[tuple[str, bool]]) -> str:
    """parts 是（文字, 两次是不是一样）：一样的画成灰的，不一样的一眼就看得出来。"""
    if color not in _INLINE_COLORS:
        raise ValueError(f"内联色值必须来自色板，收到 {color!r}")
    items = "".join(f'<span class="qd-pair-same">{_esc(text)}</span>' if same else f"<span>{_esc(text)}</span>"
                    for text, same in parts)
    return (f'<div class="qd-pair"><span class="qd-pair-mark"><span class="qd-pair-key" '
            f'style="background: {color}"></span>{_esc(mark)}</span><span class="qd-pair-parts">{items}</span></div>')


def compare_table(heads: Sequence[str], rows: Sequence[tuple[str, str, Sequence[tuple[str, str | None]]]]) -> str:
    """rows 是（名称, 名称的说明, 各列的（内容, 颜色））。"""
    lines = ['<tr><th class="qd-compare-label"></th>'
             + "".join(f'<th class="qd-compare-head">{_esc(h)}</th>' for h in heads) + "</tr>"]
    for label, help, cells in rows:
        out = [f'<th class="qd-compare-label">{_esc(label)}{help_dot(help)}</th>']
        for value, color in cells:
            if color is not None and color not in _INLINE_COLORS:
                raise ValueError(f"内联色值必须来自色板，收到 {color!r}")
            style = f' style="color: {color}"' if color is not None else ""
            out.append(f'<td class="qd-compare-value"{style}>{_esc(value)}</td>')
        lines.append(f'<tr>{"".join(out)}</tr>')
    return f'<table class="qd-compare">{"".join(lines)}</table>'


def flow(steps) -> str:
    parts = [f'<span class="qd-flow-step">{_esc(s)}</span>' for s in steps]
    if not parts:
        return ""
    arrow = '<span class="qd-flow-arrow">→</span>'
    return f'<div class="qd-flow">{arrow.join(parts)}</div>'


def rail() -> str:
    return '<div class="qd-rail"></div>'


def task_head(title: str, pill_html: str = "", *, help: str = "", help_align: str = "start",
              help_wide: bool = False) -> str:
    dot = help_dot(help, align=help_align, wide=help_wide) if help else ""
    right = f'<span class="qd-section-pill">{pill_html}</span>' if pill_html else ""
    return f'<div class="qd-task-title">{_esc(title)}{dot}{right}</div>'


def task_meta(lead: str, status_key: str = "", status: str = "") -> str:
    out = f'<div class="qd-task-lead">{_esc(lead)}</div>' if lead else ""
    if status:
        key = f'<span class="qd-task-status-key">{_esc(status_key)}</span>' if status_key else ""
        out += f'<div class="qd-task-status">{key}{_esc(status)}</div>'
    return out


def job_strip(title: str, pill_html: str = "", status: str = "") -> str:
    right = f'<span class="qd-section-pill">{pill_html}</span>' if pill_html else ""
    tail = f'<span class="qd-strip-status">{_esc(status)}</span>' if status else ""
    return f'<div class="qd-strip"><span class="qd-strip-title">{_esc(title)}</span>{right}{tail}</div>'


def callout(text: str) -> str:
    return f'<div class="qd-callout">{_tip_inline(_esc(text))}</div>'


def notice(text: str, *, help: str = "", plain: bool = False) -> str:
    """句首一个警告色的圆点。只是陈述、不用人处理的句子传 plain，圆点用品牌色。"""
    if not text.strip():
        return ""
    dot = help_dot(help, wide=True) if help else ""
    kind = " qd-notice-plain" if plain else ""
    return f'<div class="qd-notice{kind}">{_tip_inline(_esc(text))}{dot}</div>'


Fact = tuple[str, str, str | None]  # 名称、内容、内容的颜色；名称和内容可以有一个是空的


def fact_row(title: str, facts: Sequence[Fact], *, asof: str = "", pill_html: str = "",
             stale: bool = False) -> str:
    parts = []
    for label, value, color in facts:
        if color is not None and color not in _INLINE_COLORS:
            raise ValueError(f"内联色值必须来自色板，收到 {color!r}")
        style = f' style="color: {color}"' if color is not None and not stale else ""
        name = f'<span class="qd-facts-label">{_esc(label)}</span>' if label else ""
        text = f'<span class="qd-facts-value"{style}>{_esc(value)}</span>' if value else ""
        parts.append(f"<span>{name}{text}</span>")
    if asof or pill_html:
        parts.append(f'<span class="qd-facts-asof">{_esc(asof)}{pill_html}</span>')
    cls = "qd-facts" + ("" if title else " qd-facts-untitled") + (" qd-stale" if stale else "")
    head = f'<span class="qd-facts-title">{_esc(title)}</span>' if title else ""
    return f'<div class="{cls}">{head}<span class="qd-facts-body">{"".join(parts)}</span></div>'


def record_lines(lines) -> str:
    items = "".join(f"<li>{_esc(line)}</li>" for line in lines)
    return f'<ul class="qd-lines">{items}</ul>' if items else ""


def subhead(title: str, *, help: str = "") -> str:
    dot = help_dot(help, wide=True) if help else ""
    return f'<div class="qd-minihead">{_esc(title)}{dot}</div>'


def weight_bars(rows) -> str:
    cells = []
    for name, share, pct, value, flag in rows:
        width = min(max(float(share), 0.0), 1.0) * 100
        cells.append(
            f'<span class="qd-weights-name">{_esc(name)}</span>'
            f'<span class="qd-weights-track"><span class="qd-weights-fill" style="width: {width:.1f}%"></span></span>'
            f'<span class="qd-weights-pct">{_esc(pct)}</span>'
            f'<span class="qd-weights-value">{_esc(value)}</span>'
            f'<span class="qd-weights-flag">{_esc(flag)}</span>')
    return f'<div class="qd-weights">{"".join(cells)}</div>' if cells else ""


def weight_donut(uri: str, rows) -> str:
    if not rows:
        return ""
    items = []
    for step, name, pct, value, flag in rows:
        ramp = isinstance(step, int) and 0 <= step < len(PRIMARY_RAMP)
        key = f"qd-donut-key qd-donut-key-{step}" if ramp else "qd-donut-key"
        items.append(f'<span class="{key}"></span><span class="qd-donut-name">{_esc(name)}</span>'
                     f'<span class="qd-donut-pct">{_esc(pct)}</span>'
                     f'<span class="qd-donut-value">{_esc(value)}</span>'
                     f'<span class="qd-donut-flag">{_esc(flag)}</span>')
    return (f'<div class="qd-donut">{_img(uri, "qd-donut-img")}'
            f'<div class="qd-donut-list">{"".join(items)}</div></div>')


def manual_row(tag: str, text: str) -> str:
    return (f'<div class="qd-manual-row">{manual_tag(tag)}'
            f'<span class="qd-manual-text">{_esc(text)}</span></div>')


def manual_tag(text: str) -> str:
    return f'<span class="qd-manual">{_esc(text)}</span>'


_BOLD = re.compile(r"\*\*(.+?)\*\*")


def _tip_inline(text: str) -> str:
    return _BOLD.sub(r"<b>\1</b>", text)


_CURLY_QUOTES = "\u201c\u201d\u2018\u2019"


def _is_wide(ch: str) -> bool:
    # 弯引号在 Unicode 里算宽度不定，不在 W、F 里：不单列出来，引号挨着换行的地方会多出一个空格。
    return bool(ch) and (ch in _CURLY_QUOTES or unicodedata.east_asian_width(ch) in ("W", "F"))


def _tip_lines(lines: list[str]) -> str:
    out = _tip_inline(lines[0])
    for prev, nxt in zip(lines, lines[1:]):
        # 换行两边都是全角字时直接相接：浏览器把换行画成空格，中文句子里会凭空多出空格。
        tight = _is_wide(prev.rstrip("*")[-1:]) and _is_wide(nxt.lstrip("*")[:1])
        out += ("" if tight else " ") + _tip_inline(nxt)
    return out


def _tip_markup(text: str) -> str:
    """只认三种写法：**加粗**、空行分段、行首“- ”的列表（缩进的行是续行）；其余 Markdown 原样显示。"""
    blocks: list[str] = []
    para: list[str] = []
    items: list[list[str]] = []

    def flush_para() -> None:
        if para:
            blocks.append(f"<p>{_tip_lines(para)}</p>")
            para.clear()

    def flush_list() -> None:
        if items:
            lis = "".join(f"<li>{_tip_lines(i)}</li>" for i in items)
            blocks.append(f"<ul>{lis}</ul>")
            items.clear()

    for raw in _esc(text).split("\n"):
        line = raw.strip()
        if not line:
            flush_para()
            flush_list()
        elif raw.startswith("- "):
            flush_para()
            items.append([line[2:].strip()])
        elif raw[:1].isspace() and items:
            items[-1].append(line)
        else:
            flush_list()
            para.append(line)
    flush_para()
    flush_list()
    return "".join(blocks)


def help_line(label: str, help: str, *, wide: bool = False) -> str:
    if not help.strip():
        return ""
    return f'<div class="qd-help-line">{_esc(label)}{help_dot(help, wide=wide)}</div>'


def help_dot(text: str, *, align: str = "start", wide: bool = False) -> str:
    if not text.strip():
        return ""
    cls = "qd-help-dot"
    if align == "end":
        cls += " qd-help-end"
    if wide:
        cls += " qd-help-wide"
    return (f'<span class="{cls}" tabindex="0">?'
            f'<span class="qd-help-tip">{_tip_markup(text)}</span></span>')


def _img(uri: str, cls: str = "qd-card-img") -> str:
    if not uri.startswith("data:image/svg+xml;base64,"):
        raise ValueError("小图只接受 SVG 的 data URI（st.html 会删内联 svg，外链更不许）")
    return f'<img class="{cls}" src="{uri}" alt="">'


def stat_card(label: str, value: str, *, sub: str | tuple[str, ...] = "", color: str | None = None,
              img: str | None = None, note: str = "", help: str = "", help_align: str = "start") -> str:
    style = ""
    if color is not None:
        if color not in _INLINE_COLORS:
            raise ValueError(f"内联色值必须来自色板，收到 {color!r}")
        style = f' style="color: {color}"'
    subs = (sub,) if isinstance(sub, str) else tuple(sub)
    parts = ['<div class="qd-card">']
    if label or value:
        dot = help_dot(help, align=help_align) if (help and label) else ""
        parts.append(f'<div class="qd-card-label">{_esc(label)}{dot}</div>')
        parts.append(f'<div class="qd-card-fit"><div class="qd-card-value"{"" if any(subs) else style}>'
                     f'{_esc(value)}</div></div>')
    for s in subs:
        if s:
            parts.append(f'<div class="qd-card-sub"{style}>{_esc(s)}</div>')
    if img:
        parts.append(_img(img))
    if note:
        parts.append(f'<div class="qd-card-note">{_esc(note)}</div>')
    parts.append("</div>")
    return "".join(parts)


def card_row(cards: Sequence[str]) -> str:
    return f'<div class="qd-card-row">{"".join(cards)}</div>'


def status_line(text: str, *, running: bool, extra: str = "") -> str:
    kind = "running" if running else "idle"
    tail = pill(extra, "idle") if extra else ""
    return f'<span class="qd-status">{pill(text, kind)}{tail}</span>'


def inject() -> None:
    st.html(f"<style>{CSS}</style>")
