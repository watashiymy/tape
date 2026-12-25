from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime

import pandas as pd

from quant.backtest.costs import commission, stamp_tax
from quant.config import Costs
from quant.strategy import REGISTRY

# 就是 journal/trades.csv 的表头，已经写进用户的文件：改名、增删都会让旧文件被当成损坏、打不开。
COLUMNS = (
    "trade_id",
    "date",
    "time",
    "symbol",
    "name",
    "kind",
    "shares",
    "price",
    "amount",  # 买卖 = 股数 × 价格，不含费用；分红 = 到账金额
    "fee",
    "tax",
    "source",
    "stop_plan",
    "reason",
    "note",
)

STR_COLUMNS = ("trade_id", "time", "symbol", "name", "kind", "source", "reason", "note")
NUM_COLUMNS = ("shares", "price", "amount", "fee", "tax", "stop_plan")
DATE_COLUMN = "date"

KINDS = ("buy", "sell", "adjust", "dividend")

KIND_NAMES = {"buy": "买入", "sell": "卖出", "adjust": "股数调整", "dividend": "现金分红"}
_FIELD_NAMES = {"shares": "股数", "price": "成交价", "amount": "到账金额"}
_KIND_CHOICES = "/".join(KIND_NAMES[kind] for kind in KINDS)

REQUIRED_BY_KIND = {
    "buy": ("shares", "price"),
    "sell": ("shares", "price"),
    "adjust": ("shares",),
    "dividend": ("amount",),
}

SOURCES = tuple(REGISTRY) + ("discretionary", "other")
LOT = 100

MISSING = "missing"
BAD_KIND = "bad_kind"
BAD_NUMBER = "bad_number"
BAD_DATE = "bad_date"
FUTURE_DATE = "future_date"
SYMBOL_FORMAT = "symbol_format"
SYMBOL_UNKNOWN = "symbol_unknown"
PRICE_OUT_OF_RANGE = "price_out_of_range"
NON_TRADING_DAY = "non_trading_day"
ODD_LOT = "odd_lot"
OVERSELL = "oversell"

# 只拦两类：日期在将来，或这一行没记下可用的事实。其余只警告——拦下真实发生过的成交，之后的配对和盈亏全错。
BLOCKING_CODES = frozenset({MISSING, BAD_KIND, BAD_NUMBER, BAD_DATE, FUTURE_DATE})


@dataclass(frozen=True)
class Issue:
    code: str
    field: str
    message: str

    @property
    def blocking(self) -> bool:
        return self.code in BLOCKING_CODES


@dataclass(frozen=True)
class Context:
    names: Mapping[str, str] | None = None
    price_range: tuple[float, float] | None = None
    trading_days: frozenset[date] | None = None
    position_shares: float | None = None


_NO_CONTEXT = Context()


def validate_trade(row: Mapping, *, today: date, context: Context | None = None) -> list[Issue]:
    ctx = context or _NO_CONTEXT
    issues: list[Issue] = []

    raw_kind = row.get("kind")
    kind = "" if is_blank(raw_kind) else str(raw_kind).strip()
    if not kind:
        issues.append(Issue(MISSING, "kind", f"缺少记录类型（{_KIND_CHOICES}）"))
    elif kind not in KINDS:
        issues.append(Issue(BAD_KIND, "kind",
                            f"记录类型「{kind}」认不出来，要重新选一种（{_KIND_CHOICES}）"))

    issues.extend(_check_date(row.get(DATE_COLUMN), today=today, ctx=ctx))
    issues.extend(_check_symbol(row.get("symbol"), ctx=ctx))
    if kind in KINDS:
        issues.extend(_check_numbers(row, kind=kind, ctx=ctx))
    return issues


def has_blocking(issues) -> bool:
    return any(i.blocking for i in issues)


def blocking_issues(issues) -> list[Issue]:
    return [i for i in issues if i.blocking]


def warnings(issues) -> list[Issue]:
    return [i for i in issues if not i.blocking]


def _check_date(value, *, today: date, ctx: Context) -> list[Issue]:
    if is_blank(value):
        return [Issue(MISSING, DATE_COLUMN, "缺少成交日期：不知道什么时候发生的事记不下来")]
    d = parse_date(value)
    if d is None:
        return [Issue(BAD_DATE, DATE_COLUMN, f"日期 {value!r} 无法解析，请用 2026-08-27 这种写法")]
    if d > today:
        return [Issue(FUTURE_DATE, DATE_COLUMN, f"成交日期 {d} 晚于今天 {today}")]
    if ctx.trading_days is not None and d not in ctx.trading_days:
        return [Issue(NON_TRADING_DAY, DATE_COLUMN, f"{d} 看起来不是交易日，请确认日期没记错")]
    return []


def _check_symbol(value, *, ctx: Context) -> list[Issue]:
    symbol = "" if is_blank(value) else str(value).strip()
    if not symbol:
        return [Issue(MISSING, "symbol", "缺少标的代码：不知道是哪只票的记录没有意义")]
    if len(symbol) != 6 or not symbol.isdigit():
        return [Issue(SYMBOL_FORMAT, "symbol", f"代码「{symbol}」不是 6 位数字，请确认没打错")]
    if ctx.names and symbol not in ctx.names:  # 空的表示本地还没有清单，没法核对
        return [Issue(SYMBOL_UNKNOWN, "symbol", f"{symbol} 不在全市场清单里（新股或已退市？）")]
    return []


def _check_numbers(row: Mapping, *, kind: str, ctx: Context) -> list[Issue]:
    issues: list[Issue] = []
    kind_name = KIND_NAMES.get(kind, kind)
    for field in REQUIRED_BY_KIND[kind]:
        value = row.get(field)
        field_name = _FIELD_NAMES.get(field, field)
        if is_blank(value):
            issues.append(Issue(MISSING, field, f"{kind_name}必须填写{field_name}"))
            continue
        if to_number(value) is None:
            issues.append(Issue(BAD_NUMBER, field, f"{field_name}的值 {value!r} 不是数字"))

    shares = to_number(row.get("shares"))
    price = to_number(row.get("price"))

    if kind in ("buy", "sell"):
        if shares is not None and shares <= 0:
            issues.append(Issue(BAD_NUMBER, "shares", f"{kind_name}的股数必须为正，实际 {_num(shares)}"))
        if price is not None and price <= 0:
            issues.append(Issue(BAD_NUMBER, "price", f"成交价必须为正，实际 {_num(price, grouping=False)}"))
    elif kind == "adjust" and shares is not None and shares == 0:
        issues.append(Issue(BAD_NUMBER, "shares", "股数调整为 0 没有意义（送股填正数、缩股填负数）"))
    elif kind == "dividend":
        amount = to_number(row.get("amount"))
        if amount is not None and amount <= 0:
            issues.append(Issue(BAD_NUMBER, "amount", f"分红到账金额必须为正，实际 {_num(amount)}"))

    if kind == "buy" and shares is not None and shares > 0 and shares % LOT:
        issues.append(Issue(ODD_LOT, "shares",
                            f"买入 {_num(shares)} 股不是 {LOT} 股的整数倍（可转债/科创板另有规则）"))
    if (kind == "sell" and shares is not None and ctx.position_shares is not None
            and shares > ctx.position_shares):
        issues.append(Issue(OVERSELL, "shares",
                            f"卖出 {_num(shares)} 股，超过当前持仓 {_num(ctx.position_shares)} 股，"
                            f"是不是漏记了一笔买入？"))
    if kind in ("buy", "sell") and price is not None and ctx.price_range is not None:
        low, high = ctx.price_range
        if not low <= price <= high:
            issues.append(Issue(PRICE_OUT_OF_RANGE, "price",
                                f"成交价 {_num(price, grouping=False)} 不在当日区间 [{low:.2f}, {high:.2f}] 内，"
                                f"是不是小数点错位了？"))
    return issues


def _num(value: float, *, grouping: bool = True) -> str:
    # 不用 :g：它只留六位有效数字，一百万会写成 1e+06，1688.125 会写成 1688.12。
    text = (f"{value:,.6f}" if grouping else f"{value:.6f}").rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def apply_defaults(row: Mapping, *, costs: Costs,
                   names: Mapping[str, str] | None = None) -> dict:
    unknown = [k for k in row if k not in COLUMNS]
    if unknown:
        raise ValueError(f"未知字段 {unknown}，可用字段：{list(COLUMNS)}")

    out: dict = {}
    for col in COLUMNS:
        value = row.get(col)
        if is_blank(value):
            out[col] = "" if col in STR_COLUMNS else None
        else:
            out[col] = value

    kind = str(out["kind"] or "").strip()
    symbol = str(out["symbol"] or "").strip()

    if not out["name"] and names and symbol in names:
        out["name"] = names[symbol]

    shares, price = to_number(out["shares"]), to_number(out["price"])
    d = parse_date(out[DATE_COLUMN])

    if kind in ("buy", "sell") and shares is not None and price is not None:
        notional = abs(shares) * price
        _fill(out, "amount", round(notional, 2))
        _fill(out, "fee", round(commission(notional, costs), 2))
        if kind == "buy":
            _fill(out, "tax", 0.0)
        elif d is not None:
            _fill(out, "tax", round(stamp_tax(notional, d, costs), 2))
    elif kind == "adjust":
        _fill(out, "amount", 0.0)
        _fill(out, "fee", 0.0)
        _fill(out, "tax", 0.0)
    elif kind == "dividend":
        _fill(out, "fee", 0.0)
        _fill(out, "tax", 0.0)
    return out


def parse_date(value) -> date | None:
    if is_blank(value):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        return None


def _fill(out: dict, key: str, value) -> None:
    # 不能写成 if not out.get(key)：用户填的 0（免佣）会被当成没填，换成按模型算的费用。
    if is_blank(out.get(key)):
        out[key] = value


def is_blank(value) -> bool:
    """判空一律用它，不写 value or ""：表格里清空的格子交回 NaN，NaN 是真值，会变成字符串 "nan"。"""
    if value is None or value is pd.NaT:
        # 必须排在日期判断前面：isinstance(pd.NaT, datetime) 是 True，晚了会被当成真日期。
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (date, datetime)):
        return False
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def to_number(value) -> float | None:
    if is_blank(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
