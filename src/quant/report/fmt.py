from __future__ import annotations

import math
import re
from collections.abc import Iterable
from datetime import date

import pandas as pd
import streamlit.column_config as column_config

from quant.report import palette
from quant.strategy import REGISTRY, param_label, strategy_label
from quant.strategy.pipeline import EXIT_ATR, EXIT_SIGNAL, EXIT_TREND

UP = palette.UP
DOWN = palette.DOWN
NEUTRAL = palette.NEUTRAL

MISSING = "—"

RATIO_BAR_MAX = 6.0

# 键要与 metrics.compute_metrics 的输出一致；顺序就是页面上指标卡的排列顺序。
METRIC_LABELS = {
    "total_return": "总收益率", "cagr": "年化收益率", "max_drawdown": "最大回撤",
    "sharpe": "夏普比率", "n_trades": "交易次数", "win_rate": "胜率",
    "profit_factor": "盈亏比", "avg_holding_days": "平均持仓天数",
}
PERCENT_METRICS = ("total_return", "cagr", "max_drawdown", "win_rate")
DIRECTIONAL_METRICS = ("total_return", "cagr", "max_drawdown")


def cn_month_day(d: date) -> str:
    return f"{d.month} 月 {d.day} 日"


def _finite(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def fmt_amount(x, *, decimals: int = 0) -> str:
    v = _finite(x)
    if v is None:
        return MISSING
    return f"{v:,.{decimals}f}"


def fmt_pct(x, *, decimals: int = 2) -> str:
    """x 是比率（0.05 = 5%）。扫描 CSV 的 pct_chg 已经是百分点，不能传进来。"""
    v = _finite(x)
    if v is None:
        return MISSING
    pct = round(v * 100, decimals)
    if pct == 0:
        return f"{0.0:,.{decimals}f}%"  # 不用 pct：它可能是 -0.0
    return f"{pct:+,.{decimals}f}%"


def fmt_metric(key: str, value) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    v = _finite(value)
    if v is None:
        return MISSING
    if key in PERCENT_METRICS:
        return f"{v:,.2%}"
    return f"{v:,.2f}"


def signed_color(x) -> str | None:
    color = direction_color(x)
    return None if color == NEUTRAL else color


def metric_color(key: str, value) -> str | None:
    return signed_color(value) if key in DIRECTIONAL_METRICS else None


def direction_color(x) -> str:
    v = _finite(x)
    if v is None or v == 0:
        return NEUTRAL
    return UP if v > 0 else DOWN


# 与 run_backtest.py 给结果目录起的名字对应：{策略键}_{YYYYMMDD}_{HHMMSS}，要改两边一起改。
RUN_STAMP = re.compile(r"_(\d{8}_\d{6})$")


def run_label(name: str) -> str:
    m = RUN_STAMP.search(name)
    return f"{run_strategy(name)} {run_stamp_label(m.group(1))}" if m else name


def run_strategy(name: str) -> str:
    m = RUN_STAMP.search(name)
    return strategy_label(name[:m.start()]) if m else name


def run_time(name: str) -> str:
    m = RUN_STAMP.search(name)
    return run_stamp_label(m.group(1)) if m else ""


def run_stamp_label(stamp: str) -> str:
    if len(stamp) != 15 or stamp[8] != "_" or not (
            stamp[:8] + stamp[9:]).isdigit():
        return stamp
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]} {stamp[9:11]}:{stamp[11:13]}"


POOL_SOURCES = {"pool": "信号池", "default": "默认池子", "custom": "指定的"}


def run_params_text(name: str, snapshot: dict) -> str:
    m = RUN_STAMP.search(name)
    params = (snapshot.get("strategies") or {}).get(name[:m.start()] if m else name)
    if not params:
        return MISSING
    return "、".join(f"{param_label(k)} {v}" for k, v in params.items())


def run_overlay_text(snapshot: dict, key: str) -> str:
    cfg = (snapshot.get("overlays") or {}).get(key)
    # 早期快照没有 overlays 段：只能写 —，写成「关」就是替它编了一个设置。
    if not isinstance(cfg, dict) or "enabled" not in cfg:
        return MISSING
    if not cfg["enabled"]:
        return "关"
    if "n" not in cfg:
        return "开"
    return f"{cfg['n']} 日" + (f" × {cfg['k']:g}" if "k" in cfg else "")


def pool_key(snapshot: dict) -> frozenset[str]:
    return frozenset(str(s) for s in snapshot.get("universe") or ())


def pool_groups(snapshots: Iterable[dict]) -> dict[frozenset[str], str]:
    """股票完全相同的回测给同一个组号。snapshots 要从旧到新排：新跑一次，已有的组号才不会变。"""
    groups: dict[frozenset[str], str] = {}
    for snap in snapshots:
        key = pool_key(snap)
        if key and key not in groups:
            groups[key] = f"{_letters(len(groups))} 组"
    return groups


def _letters(n: int) -> str:
    text = chr(ord("A") + n % 26)
    return text if n < 26 else _letters(n // 26 - 1) + text


def run_pool_text(snapshot: dict, groups: dict[frozenset[str], str]) -> str:
    key = pool_key(snapshot)
    if not key:
        return MISSING
    source = POOL_SOURCES.get(snapshot.get("pool_source"), "")
    return f"{groups[key]} · {source} {len(key)} 只".replace("  ", " ")


def run_range_text(snapshot: dict) -> str:
    """只写使用者自己选的起止日期；没选的是空字符串。"""
    start, end = ((snapshot.get("range") or {}).get(k) for k in ("start", "end"))
    if start and end:
        return f"{start} ~ {end}"
    return f"{start} 起" if start else f"到 {end}" if end else ""


def run_title(name: str, snapshot: dict, groups: dict[frozenset[str], str]) -> str:
    return "　".join(p for p in run_title_parts(name, snapshot, groups) if p != MISSING)


def run_title_parts(name: str, snapshot: dict, groups: dict[frozenset[str], str]) -> tuple[str, ...]:
    """项数和次序是固定的，没有的那一项是 MISSING：并排比两次时要一项对一项。"""
    parts = [run_label(name), run_pool_text(snapshot, groups), run_range_text(snapshot) or MISSING,
             run_params_text(name, snapshot)]
    for label, key in (("趋势过滤", "trend_filter"), ("止损", "atr_stop")):
        text = run_overlay_text(snapshot, key)
        parts.append(text if text == MISSING else f"{label} {text}")
    return tuple(parts)


# 越大越好的指标；回撤是负数，所以也算。交易次数和持仓天数没有好坏。
HIGHER_IS_BETTER = ("total_return", "cagr", "max_drawdown", "sharpe", "win_rate", "profit_factor")


def metric_gap(key: str, a, b) -> tuple[str, str | None]:
    """b 比 a 多多少。先四舍五入再相减，页面上的三个数才对得上；百分比相减的单位是百分点。"""
    x, y = _finite(a), _finite(b)
    if x is None or y is None:
        return MISSING, None
    percent = key in PERCENT_METRICS
    decimals, scale = 0 if key == "n_trades" else 2, 100 if percent else 1
    gap = round(round(y * scale, decimals) - round(x * scale, decimals), decimals)
    if gap == 0:
        return "一样", None
    text = f"{gap:+,.{decimals}f}" + (" 个百分点" if percent else "")
    return text, signed_color(gap) if key in HIGHER_IS_BETTER else None


BENCHMARK_LABELS = {"hold": "等权买入持有", "index": "沪深300"}


def benchmark_lines(metrics: dict, key: str) -> tuple[str, ...]:
    found = metrics.get("benchmarks") or {}
    return tuple(f"{label} {fmt_metric(key, found[name][key])}"
                 for name, label in (("hold", "等权持有"), ("index", BENCHMARK_LABELS["index"]))
                 if key in (found.get(name) or {}))


def versus_text(metrics: dict) -> str:
    own = _finite(metrics.get("total_return"))
    parts = []
    for name, label in BENCHMARK_LABELS.items():
        other = _finite(((metrics.get("benchmarks") or {}).get(name) or {}).get("total_return"))
        if own is None or other is None:
            continue
        gap = round((own - other) * 100, 1)
        parts.append(f"和{label}持平" if gap == 0 else
                     f"跑{'赢' if gap > 0 else '输'}{label} {abs(gap):,.1f} 个百分点")
    return f"总收益率**{'，'.join(parts)}**。" if parts else ""


def map_strategy_labels(df: pd.DataFrame) -> pd.DataFrame:
    if "strategy" not in df.columns:
        return df
    out = df.copy()
    out["strategy"] = [strategy_label(v) if isinstance(v, str) else v
                       for v in out["strategy"]]
    return out


ACTION_LABELS = {"BUY": "买入", "SELL": "卖出", "buy": "买入", "sell": "卖出"}


def map_action_labels(df: pd.DataFrame) -> pd.DataFrame:
    if "action" not in df.columns:
        return df
    out = df.copy()
    out["action"] = [ACTION_LABELS.get(v, v) if isinstance(v, str) else v
                     for v in out["action"]]
    return out


def for_display(df: pd.DataFrame) -> pd.DataFrame:
    return map_action_labels(map_strategy_labels(df))


STRATEGY_JOINER = "、"
YI = 1e8


def strategy_order(keys) -> list[str]:
    seen = set(keys)
    return [k for k in REGISTRY if k in seen] + sorted(seen - set(REGISTRY))


def merge_strategies(df: pd.DataFrame) -> pd.DataFrame:
    """同一只票被几个策略报出时合成一行：strategies 是全部策略键，strategy 是按固定次序的第一个。"""
    if not {"symbol", "strategy"} <= set(df.columns):
        return df
    by = [c for c in ("date", "symbol") if c in df.columns]
    if df.empty:
        return df.assign(strategies=pd.Series(dtype=object))
    groups = df.groupby(by, sort=False, dropna=False)["strategy"]
    keys = [strategy_order(str(v) for v in g) for _, g in groups]
    out = df[~df.duplicated(by)].reset_index(drop=True)
    out["strategies"] = keys
    out["strategy"] = [k[0] for k in keys]
    return out


def scan_display(df: pd.DataFrame) -> pd.DataFrame:
    """收 merge_strategies 之后的表。成交额换成亿，与 scan_column_config 里的「亿」要一起改。"""
    out = for_display(df)
    if "strategies" in out.columns:
        out["strategy"] = [STRATEGY_JOINER.join(map(strategy_label, keys))
                           for keys in out["strategies"]]
        out = out.drop(columns="strategies")
    if {"amount_ratio_20d", "strategy"} <= set(out.columns):
        # 策略列最宽，排在放量倍数后面：窗口窄时先看得见的应该是放量倍数。
        strategy = out.pop("strategy")
        out.insert(out.columns.get_loc("amount_ratio_20d") + 1, "strategy", strategy)
    if "amount" in out.columns:
        out = out.assign(amount=pd.to_numeric(out["amount"], errors="coerce") / YI)
    return out


def with_names(df: pd.DataFrame, names) -> pd.DataFrame:
    if "name" in df.columns or "symbol" not in df.columns:
        return df
    out = df.copy()
    out.insert(out.columns.get_loc("symbol") + 1, "name",
               [names.get(str(s)) or MISSING for s in df["symbol"]])
    return out


# 年-月-日十个字都是等宽体，共 84 像素，两边各留 8。窄了表格不报错，只是把日子裁掉。
DATE_WIDTH = 100


# 下面几张表的键要与各脚本写出的 CSV 列名一致：写错的键 Streamlit 不报错，只是不生效。
def scan_column_config() -> dict:
    return {
        "date": column_config.TextColumn("日期", width=DATE_WIDTH),
        "symbol": column_config.TextColumn("代码", width="small"),
        "name": column_config.TextColumn("名称", width="small"),
        "strategy": column_config.TextColumn("策略", width=262),  # 三个策略并列正好放得下
        "close": column_config.NumberColumn("收盘价", format="%.2f", alignment="right"),
        "pct_chg": column_config.NumberColumn(
            "涨跌幅", format="%+.2f%%", alignment="right",
            help="当日涨跌幅（已是百分点）。机械信号里它的参考价值低于放量倍数。"),
        "amount": column_config.NumberColumn(
            "成交额", format="%.2f 亿", alignment="right",
            help="当日成交额。扫描已过滤低流动性标的。"),
        "amount_ratio_20d": column_config.ProgressColumn(
            "放量倍数", format="%.2fx", min_value=0, max_value=RATIO_BAR_MAX, width=105, color=NEUTRAL,
            help="当日成交额 / 前 20 日均额。判断信号质量最该看的一列："
                 "没有量的突破多半是假突破。"),
    }


def signal_column_config() -> dict:
    return {
        "date": column_config.TextColumn("日期", width=DATE_WIDTH),
        "symbol": column_config.TextColumn("代码", width="small"),
        "name": column_config.TextColumn("名称", width="small"),
        "strategy": column_config.TextColumn("策略", width=112),
        "action": column_config.TextColumn("方向", width=60,
                                           help="买入 = 进场信号，卖出 = 出场信号。"),
        "close": column_config.NumberColumn("收盘价", format="%.2f", alignment="right"),
    }


def skipped_column_config() -> dict:
    return {
        "date": column_config.TextColumn("日期", width=DATE_WIDTH),
        "symbol": column_config.TextColumn("代码", width="small"),
        "name": column_config.TextColumn("名称", width="small"),
        "reason": column_config.TextColumn(
            "原因", width="medium",
            help="涨跌停无法成交、资金不足、停牌等；引擎的约束都记在这里。"),
    }


def direction_styler(df: pd.DataFrame, columns) -> "pd.io.formats.style.Styler":
    """列配置设不了颜色，所以用 Styler；数字格式以列配置为准，写在 Styler 里会被盖掉。"""
    present = [c for c in columns if c in df.columns]
    styler = df.style
    if present:
        styler = styler.map(_direction_css, subset=present)
    return styler


_ACTION_COLORS = {"买入": UP, "卖出": DOWN}


def _direction_css(x) -> str:
    color = _ACTION_COLORS.get(x) if isinstance(x, str) else None
    color = color or direction_color(x)
    return "" if color == NEUTRAL else f"color: {color};"


def symbol_trade_summary(trades: pd.DataFrame) -> dict:
    n_trades = int(len(trades))
    actions = (trades["action"].astype(str).str.lower()
               if "action" in trades.columns else pd.Series(dtype=object))
    values = [v for v in (_finite(x) for x in trades.get("pnl", ()))
              if v is not None]
    return {
        "n_trades": n_trades,
        "n_buy": int((actions == "buy").sum()),
        "n_sell": int((actions == "sell").sum()),
        "pnl": sum(values) if values else None,
    }


def symbol_label(symbol: str, name=None) -> str:
    text = "" if name is None else str(name).strip()
    if not text or text.lower() == "nan":
        return str(symbol)
    return f"{symbol} {text}"


EXIT_LABELS = {EXIT_SIGNAL: "策略转空仓", EXIT_ATR: "ATR 止损", EXIT_TREND: "跌破趋势线"}
NOT_SOLD = "还没卖"


def trades_display(trips: pd.DataFrame, names) -> pd.DataFrame:
    """收 metrics.round_trips 之后的表，新买的排在前面。收益率换成百分点，与 trades_column_config 要一起改。"""
    out = with_names(trips, names)
    out = out.assign(
        sell_date=[d if isinstance(d, str) else NOT_SOLD for d in out["sell_date"]],
        exit_reason=[EXIT_LABELS.get(r, MISSING) for r in out["exit_reason"]],
        **{"return": pd.to_numeric(out["return"]) * 100})
    # 盈亏排在价格和股数前面：1024 宽下放不下全部的列，最右边几列要横着滚才看得到。
    return out[["symbol", "name", "buy_date", "sell_date", "pnl", "return", "holding_days", "exit_reason",
                "buy_price", "sell_price", "shares"]].sort_values("buy_date", ascending=False, kind="stable")


def trades_column_config() -> dict:
    return {
        "symbol": column_config.TextColumn("代码", width=62),
        "name": column_config.TextColumn("名称", width=72),
        "buy_date": column_config.TextColumn("买入日期", width=DATE_WIDTH),
        "sell_date": column_config.TextColumn("卖出日期", width=DATE_WIDTH),
        # width 不能省：默认列宽装不下带负号的七位数，表格从左边裁字，亏损会少掉开头几位。
        "pnl": column_config.NumberColumn("盈亏", format="%,.2f", alignment="right", width=120),
        "return": column_config.NumberColumn("收益率", format="%+.2f%%", alignment="right", width=76),
        "holding_days": column_config.NumberColumn("持有天数", format="%,d", alignment="right", width=74),
        "exit_reason": column_config.TextColumn("卖出原因", width=86),
        "buy_price": column_config.NumberColumn("买入价", format="%,.2f", alignment="right", width=76),
        "sell_price": column_config.NumberColumn("卖出价", format="%,.2f", alignment="right", width=76),
        "shares": column_config.NumberColumn("股数", format="%,d", alignment="right", width=70),
    }


def _year_text(year: int, first: str, last: str) -> str:
    """first、last 是整段回测的头尾两天。年初放假最晚到 1 月 5 日开市，年末最早 12 月 28 日收官。"""
    late = first[:4] == str(year) and first[5:] > "01-05"
    early = last[:4] == str(year) and last[5:] < "12-28"
    begin, end = (cn_month_day(date.fromisoformat(d)) for d in (first, last))
    if late and early:
        return f"{year}（不满一年）"
    return f"{year}（{begin}起）" if late else f"{year}（到 {end}）" if early else str(year)


def yearly_display(table: pd.DataFrame, period: tuple[str, str],
                   gap: tuple[str, str, str] = ("excess", "strategy", "benchmark")) -> pd.DataFrame:
    """收 metrics.yearly_returns 的结果。比率都换成百分点，与 yearly_column_config 要一起改。

    gap 是（差的列名, 被减的列, 减去的列）：先四舍五入再相减，表上的三个数才对得上。
    """
    out = (table.drop(columns="year") * 100).round(2)
    out.insert(0, "year", [_year_text(y, *period) for y in table["year"]])
    name, a, b = gap
    out.insert(3, name, out[a] - out[b])
    return out


YEARLY_LABELS = {"strategy": "策略", "benchmark": "等权持有", "excess": "超额", "max_drawdown": "当年最大回撤"}


def yearly_column_config(labels: dict[str, str] = YEARLY_LABELS) -> dict:
    return {"year": column_config.TextColumn("年份", width=166),
            **{key: column_config.NumberColumn(label, format="%.2f%%" if key == "max_drawdown" else "%+.2f%%",
                                               alignment="right")
               for key, label in labels.items()}}


def runs_column_config() -> dict:
    percent = {name: column_config.NumberColumn(name, format="%.2f%%", alignment="right", width=width)
               for name, width in (("总收益", 80), ("同期等权持有", 96), ("最大回撤", 80))}
    return {
        "策略": column_config.TextColumn("策略", width=112),
        "跑的时间": column_config.TextColumn("跑的时间", width=148),
        "股票": column_config.TextColumn("股票", width=162),
        "区间": column_config.TextColumn("区间", width=152),
        "夏普": column_config.NumberColumn("夏普", format="%.2f", alignment="right", width=60),
        "交易次数": column_config.NumberColumn("交易次数", format="%,d", alignment="right", width=80),
        **percent,
    }
