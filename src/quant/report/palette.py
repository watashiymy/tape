from __future__ import annotations

# 这个文件里有好几个色值 .streamlit/config.toml 也抄了一份（那边没法 import），要改两边一起改。
PRIMARY = "#C8963E"
BACKGROUND = "#12141A"
SURFACE = "#1A1D26"
TEXT = "#E8E4DC"
SIDEBAR = "#0E1015"

# 红涨绿跌，与欧美相反。收益、盈亏、K 线都按这个来；回撤是负数，所以是绿。
# 任务成没成、数据新不新不用这两个颜色：同一屏里红和绿就有了两个意思。
UP = "#DB4D4D"
DOWN = "#3E9E7A"
NEUTRAL = "#8C8778"

# 警告专用，别拿品牌的琥珀代替。取自 Radix Colors 深色的 yellow 第 11、3 档（MIT 许可）：
# 橙色几档在红绿色弱的人眼里和琥珀分不开，黄色的分得开。
WARN = "#F5E147"
WARN_DIM = "#2D2305"

HAIRLINE = "#2A2E38"
PRIMARY_DIM = "#3A2E19"
MUTED_DIM = "#23262E"
# 压在 MUTED_DIM 上的灰字用这个：NEUTRAL 压上去对比度只有 4.2。同一色相，OKLCH 明度升 0.05，
# 对比度 5.1，和 NEUTRAL 压在页面底色上一样。
MUTED_ON_DIM = "#9B9687"

# K 线图上的止损线。不用橙色系：和 PRIMARY 画在一起分不开。
STOP = "#64A8F0"

# 不放涨跌用的红和绿：拿来画某条线会被读成涨跌。
CHART_SERIES = (PRIMARY, NEUTRAL, TEXT)

# 同一色相，OKLCH 明度逐档降 0.07。再暗会融进底色，再密就分不开，所以只有五档。
PRIMARY_RAMP = (PRIMARY, "#AF812F", "#976D20", "#7F5A10", "#684700")

MONO = '"IBM Plex Mono", Menlo, "SF Mono", monospace'
