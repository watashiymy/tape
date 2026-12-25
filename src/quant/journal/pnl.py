"""算不出来的盈亏一律给 None 并记一条 Inconsistency，不用 0 代替：算错的盈亏不会报错，看着也正常。"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from quant.journal import schema
from quant.report.metrics import trade_stats

OVERSELL = schema.OVERSELL
ADJUST_WITHOUT_POSITION = "adjust_without_position"
NEGATIVE_SHARES = "negative_shares"
UNUSABLE_ROW = "unusable_row"


@dataclass(frozen=True)
class Inconsistency:
    code: str
    symbol: str
    trade_id: str
    message: str


@dataclass(frozen=True)
class Match:
    """一次卖出配一个买入批次算一笔，卖掉两批就是两笔：胜率、盈亏比按它统计，才和回测的口径一致。"""
    symbol: str
    name: str
    buy_trade_id: str
    buy_date: date
    sell_trade_id: str
    sell_date: date
    shares: float
    cost: float
    proceeds: float
    pnl: float
    holding_days: int
    buy_source: str
    sell_source: str


@dataclass(frozen=True)
class Closing:
    trade_id: str
    date: date
    symbol: str
    name: str
    shares: float
    price: float
    fee: float
    tax: float
    net_proceeds: float
    cost: float  # 只含配上批次的部分，卖超时 net_proceeds − cost 不等于 pnl
    pnl: float | None
    matched_shares: float
    unmatched_shares: float
    source: str
    matches: tuple[Match, ...] = ()
    issues: tuple[Inconsistency, ...] = ()


@dataclass(frozen=True)
class OpenLot:
    """还没卖完的一笔买入。"""
    trade_id: str
    bought: date
    stop_plan: float | None = None  # 按买入那天的价位记的


@dataclass(frozen=True)
class Position:
    symbol: str
    name: str
    shares: float
    cost: float
    unit_cost: float | None
    issues: tuple[Inconsistency, ...] = ()
    lots: tuple[OpenLot, ...] = ()  # 从早到晚

    @property
    def since(self) -> date | None:
        """还没卖完的最早一笔是哪天买的。"""
        return self.lots[0].bought if self.lots else None

    def days_held(self, today: date) -> int | None:
        """和 Match.holding_days 一样数自然日。"""
        return (today - self.since).days if self.since else None


@dataclass(frozen=True)
class PnlReport:
    positions: tuple[Position, ...]
    closings: tuple[Closing, ...]
    matches: tuple[Match, ...]
    dividends: float
    summary: dict
    by_source: dict[str, dict]
    inconsistencies: tuple[Inconsistency, ...]


@dataclass
class _Lot:
    trade_id: str
    day: date
    shares: float
    cost: float
    source: str
    stop_plan: float | None = None


@dataclass
class _Book:
    symbol: str
    name: str = ""
    lots: list[_Lot] = field(default_factory=list)
    issues: list[Inconsistency] = field(default_factory=list)
    ever_bought: bool = False

    @property
    def shares(self) -> float:
        return sum(lot.shares for lot in self.lots)

    @property
    def cost(self) -> float:
        return sum(lot.cost for lot in self.lots)


def compute_pnl(trades: pd.DataFrame) -> PnlReport:
    books: dict[str, _Book] = {}
    closings: list[Closing] = []
    dividends: list[tuple[str, float]] = []
    orphans: list[Inconsistency] = []

    for row in _ordered_rows(trades):
        kind = str(row.get("kind") or "").strip()
        symbol = str(row.get("symbol") or "").strip()
        trade_id = str(row.get("trade_id") or "").strip()
        day = schema.parse_date(row.get(schema.DATE_COLUMN))

        if not symbol or kind not in schema.KINDS or day is None:
            issue = Inconsistency(
                UNUSABLE_ROW, symbol, trade_id,
                f"有一行记录读不出来（类型 {schema.KIND_NAMES.get(kind) or _shown(kind)}、"
                f"代码 {_shown(symbol)}、日期 "
                f"{_shown(day if day is not None else row.get(schema.DATE_COLUMN))}），"
                f"已跳过，没有计入持仓与盈亏。在历史记录里把它改对或删掉。")
            (_book(books, symbol).issues if symbol else orphans).append(issue)
            continue

        book = _book(books, symbol)
        if name := str(row.get("name") or "").strip():
            book.name = name

        if kind == "dividend":
            if (entry := _apply_dividend(book, row, trade_id, day)) is not None:
                dividends.append(entry)
        elif kind == "buy":
            _apply_buy(book, row, trade_id, day)
        elif kind == "sell":
            closing = _apply_sell(book, row, trade_id, day)
            if closing is not None:
                closings.append(closing)
        elif kind == "adjust":
            _apply_adjust(book, row, trade_id, day)

    matches = tuple(m for c in closings for m in c.matches)
    dividend_total = round(sum(amount for _, amount in dividends), 2)
    inconsistencies = tuple(orphans) + tuple(
        issue for book in _sorted(books) for issue in book.issues)

    return PnlReport(
        positions=tuple(_position(book) for book in _sorted(books)
                        if book.lots or book.issues),
        closings=tuple(closings),
        matches=matches,
        dividends=dividend_total,
        summary=_summary(matches, dividend_total),
        by_source=_by_source(matches, dividends),
        inconsistencies=inconsistencies,
    )


def _apply_buy(book: _Book, row, trade_id: str, day: date) -> None:
    shares = schema.to_number(row.get("shares"))
    price = schema.to_number(row.get("price"))
    if not (_usable(shares) and _usable(price)):
        book.issues.append(Inconsistency(
            UNUSABLE_ROW, book.symbol, trade_id,
            f"{_which(book, day)} 的买入，股数或成交价是空的或者不是正数，已跳过，"
            f"没有计入持仓。在历史记录里把它改对。"))
        return
    book.ever_bought = True
    # 买入没有印花税，但用户可能把过户费记在 tax 这一栏，也要算进成本。
    book.lots.append(_Lot(
        trade_id=trade_id, day=day, shares=shares,
        cost=shares * price + _fee(row) + _tax(row), source=_source(row),
        stop_plan=schema.to_number(row.get("stop_plan"))))


def _apply_sell(book: _Book, row, trade_id: str, day: date) -> Closing | None:
    shares = schema.to_number(row.get("shares"))
    price = schema.to_number(row.get("price"))
    if not (_usable(shares) and _usable(price)):
        book.issues.append(Inconsistency(
            UNUSABLE_ROW, book.symbol, trade_id,
            f"{_which(book, day)} 的卖出，股数或成交价是空的或者不是正数，已跳过，"
            f"没有计入盈亏。在历史记录里把它改对。"))
        return None

    fee, tax = _fee(row), _tax(row)
    net = shares * price - fee - tax
    taken = _take_fifo(book, shares)
    matched = sum(qty for _, qty, _ in taken)
    issues: list[Inconsistency] = []
    if shares - matched > _EPS:
        issue = Inconsistency(OVERSELL, book.symbol, trade_id,
                              _oversell_message(book, day, shares, matched))
        issues.append(issue)
        book.issues.append(issue)

    # 净得按股数摊，分母是卖出股数而不是配上的股数：否则卖超那部分净得会全算成利润。
    # 成本要用各批次自己的，不能也按股数摊：那样每笔盈亏都错，合计却对得上。
    proceeds = _round_parts([net * qty / shares for _, qty, _ in taken])
    costs = _round_parts([cost for _, _, cost in taken])

    name = book.name
    matches = tuple(
        Match(symbol=book.symbol, name=name,
              buy_trade_id=lot.trade_id, buy_date=lot.day,
              sell_trade_id=trade_id, sell_date=day,
              shares=qty, cost=cost, proceeds=got, pnl=round(got - cost, 2),
              holding_days=(day - lot.day).days,
              buy_source=lot.source, sell_source=_source(row))
        for (lot, qty, _), got, cost in zip(taken, proceeds, costs))

    return Closing(
        trade_id=trade_id, date=day, symbol=book.symbol, name=name,
        shares=shares, price=price, fee=fee, tax=tax,
        net_proceeds=round(net, 2),
        cost=round(sum(m.cost for m in matches), 2),
        pnl=round(sum(m.pnl for m in matches), 2) if matches else None,
        matched_shares=round(matched, 2),
        unmatched_shares=round(shares - matched, 2),
        source=_source(row), matches=matches, issues=tuple(issues))


def _apply_dividend(book: _Book, row, trade_id: str, day: date
                    ) -> tuple[str, float] | None:
    amount = schema.to_number(row.get("amount"))
    if amount is None:
        book.issues.append(Inconsistency(
            UNUSABLE_ROW, book.symbol, trade_id,
            f"{_which(book, day)} 的分红缺到账金额，已跳过，没有计入已实现收益。"
            f"在历史记录里把它补全。"))
        return None
    return _source(row), round(amount - _fee(row) - _tax(row), 2)


def _apply_adjust(book: _Book, row, trade_id: str, day: date) -> None:
    delta = schema.to_number(row.get("shares"))
    if delta is None or delta == 0:
        book.issues.append(Inconsistency(
            UNUSABLE_ROW, book.symbol, trade_id,
            f"{_which(book, day)} 的股数调整，数量是空的或者是 0，已跳过。"
            f"在历史记录里把它改对（送股填正数、缩股填负数）。"))
        return

    before = book.shares
    if before <= 0:
        book.issues.append(Inconsistency(
            ADJUST_WITHOUT_POSITION, book.symbol, trade_id,
            f"{_which(book, day)} 的股数调整（{_signed(delta)} 股）之前，账上没有它的持仓，"
            f"没法调整，已跳过——是不是漏记了买入？"))
        return
    after = before + delta
    if after <= 0:
        book.issues.append(Inconsistency(
            NEGATIVE_SHARES, book.symbol, trade_id,
            f"{_which(book, day)} 的股数调整（{_signed(delta)} 股）会让持仓从 {_qty(before)} 股"
            f"变成 {_qty(after)} 股，股数调整不能把持仓调成零或负数，已跳过——是不是数量填错了？"))
        return

    factor = after / before
    # 送股没花钱：股数按比例摊到每个批次，成本总额不动。只加到某一批上的话，之后的配对全错。
    for lot in book.lots:
        lot.shares *= factor


def _take_fifo(book: _Book, shares: float) -> list[tuple[_Lot, float, float]]:
    taken: list[tuple[_Lot, float, float]] = []
    remaining = shares
    for lot in book.lots:
        if remaining <= 0:
            break
        qty = min(lot.shares, remaining)
        if qty <= 0:
            continue
        cost = lot.cost * qty / lot.shares
        lot.shares -= qty
        # 用减法，不按单位成本重算：这样卖掉的加剩下的才永远等于原成本。
        lot.cost -= cost
        remaining -= qty
        taken.append((lot, qty, cost))
    book.lots = [lot for lot in book.lots if lot.shares > _EPS]
    return taken


def _round_parts(parts: list[float]) -> list[float]:
    """逐份舍入到分，末份取余额：各自舍入的话，明细加起来会和总数差一分。"""
    if not parts:
        return []
    out = [round(p, 2) for p in parts[:-1]]
    return out + [round(round(sum(parts), 2) - sum(out), 2)]


def _summary(matches: Iterable[Match], dividends: float) -> dict:
    matches = list(matches)
    realized = round(sum(m.pnl for m in matches), 2)
    return {
        "realized_pnl": realized,
        "dividends": dividends,
        "total_realized": round(realized + dividends, 2),
        **trade_stats([m.pnl for m in matches], [m.holding_days for m in matches]),
    }


def _by_source(matches: Iterable[Match],
               dividends: Iterable[tuple[str, float]]) -> dict[str, dict]:
    """按买入批次的来源分组，不按卖出行的：要比的是当初为什么买。"""
    groups: dict[str, list[Match]] = {}
    for match in matches:
        groups.setdefault(match.buy_source, []).append(match)
    cash: dict[str, float] = {}
    for source, amount in dividends:
        cash[source] = round(cash.get(source, 0.0) + amount, 2)

    return {source: _summary(groups.get(source, []), cash.get(source, 0.0))
            for source in sorted(set(groups) | set(cash))}


# 送股按比例摊完，批次股数会带浮点尾数（130.00000000000003）：拿 0 比会留下清不掉的批次、把清仓误报成卖超。
_EPS = 1e-9


def _ordered_rows(trades: pd.DataFrame) -> list[dict]:
    """同一天的按录入顺序，不看 time：它常常空着，拿来排序会让「填没填时刻」影响先进先出的结果。"""
    if trades.empty:
        return []
    rows = trades.to_dict("records")
    order = sorted(range(len(rows)),
                   key=lambda i: (schema.parse_date(rows[i].get(schema.DATE_COLUMN))
                                  or date.max, i))
    return [rows[i] for i in order]


def _book(books: dict[str, _Book], symbol: str) -> _Book:
    return books.setdefault(symbol, _Book(symbol=symbol))


def _sorted(books: dict[str, _Book]) -> list[_Book]:
    return [books[s] for s in sorted(books)]


def _position(book: _Book) -> Position:
    shares = round(book.shares, 2)
    cost = round(book.cost, 2)
    return Position(
        symbol=book.symbol, name=book.name, shares=shares, cost=cost,
        unit_cost=round(book.cost / book.shares, 4) if book.shares > _EPS else None,
        issues=tuple(book.issues),
        lots=tuple(OpenLot(lot.trade_id, lot.day, lot.stop_plan if _usable(lot.stop_plan) else None)
                   for lot in book.lots))


def _source(row) -> str:
    return str(row.get("source") or "").strip()


def _which(book: _Book, day: date) -> str:
    return f"{book.name}（{book.symbol}）{day}" if book.name else f"{book.symbol} {day}"


def _shown(value) -> str:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return "空"
    return str(value).strip() or "空"


def _qty(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return f"{round(value):,}"
    # 不用 :g：一百万会写成 1e+06。
    return f"{value:,.4f}".rstrip("0").rstrip(".")


def _signed(value: float) -> str:
    return ("+" if value > 0 else "-") + _qty(abs(value))


def _oversell_message(book: _Book, day: date, shares: float, matched: float) -> str:
    which = _which(book, day)
    if not book.ever_bought:
        return (f"{which} 卖出 {_qty(shares)} 股，但账上在这之前没有它的买入记录，"
                f"这笔的盈亏算不出来、没有计入。"
                f"补记当初的买入就能算（成交日期要早于这笔卖出）。")
    # 要提到送股、转增：只说漏记买入的话，使用者会凭空补一笔买入，提示没了，成本却错了。
    cause = "是不是漏记了买入，或者送股、转增没有记？补记的日期要早于这笔卖出。"
    if matched <= _EPS:
        return (f"{which} 卖出 {_qty(shares)} 股，但按账上的记录，它在这之前已经卖完了，"
                f"这笔的盈亏算不出来、没有计入。{cause}")
    return (f"{which} 卖出 {_qty(shares)} 股，但按账上的记录，那时手里只有 {_qty(matched)} 股，"
            f"多出来的 {_qty(shares - matched)} 股算不出盈亏、没有计入。{cause}")


def _fee(row) -> float:
    return schema.to_number(row.get("fee")) or 0.0


def _tax(row) -> float:
    return schema.to_number(row.get("tax")) or 0.0


def _usable(value: float | None) -> bool:
    """要和 schema 里 BAD_NUMBER 的判断一致：放过 0 或负数，会多出一批没有成本的持仓，不报错。"""
    return value is not None and value > 0
