from __future__ import annotations

import csv
import io
import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from quant.backtest.costs import commission
from quant.config import Costs
from quant.journal import schema, store

DATE, TIME, SYMBOL, NAME, KIND = "date", "time", "symbol", "name", "kind"
SHARES, PRICE, AMOUNT, NET = "shares", "price", "amount", "net"
COMMISSION, OTHER_FEES, TAX = "commission", "other_fees", "tax"

# 排在前面的优先。「委托数量」「委托价格」不能加进来：那是挂单的数，不是成交的数。
TITLES = {
    DATE: ("成交日期", "交易日期", "发生日期", "业务日期", "委托日期", "日期", "交割日期", "交收日期",
           "清算日期"),
    TIME: ("成交时间", "交易时间", "发生时间", "委托时间", "时间"),
    SYMBOL: ("证券代码", "股票代码", "标的代码", "代码"),
    NAME: ("证券名称", "股票名称", "证券简称", "股票简称", "标的名称", "名称"),
    KIND: ("业务名称", "操作", "业务类型", "业务类别", "业务标志", "交易类型", "交易类别", "买卖标志",
           "买卖方向", "买卖类别", "委托方向", "交易方向", "成交方向", "操作方向", "委托类别", "委托类型",
           "买入/卖出", "买/卖", "方向", "买卖", "类型", "摘要"),
    SHARES: ("成交数量", "成交股数", "成交量", "发生数量", "股数", "数量"),
    PRICE: ("成交价格", "成交均价", "成交价", "成交单价", "均价", "价格", "单价"),
    AMOUNT: ("成交金额", "成交额"),
    NET: ("发生金额", "清算金额", "收付金额", "资金发生额", "发生额"),
    COMMISSION: ("佣金", "手续费", "交易佣金", "净佣金"),
    OTHER_FEES: ("过户费", "其他费用", "其它费用", "其他费", "其它费", "其他杂费", "其它杂费", "杂费",
                 "附加费", "结算费"),
    TAX: ("印花税",),
}
REQUIRED = (DATE, SYMBOL, KIND, SHARES, PRICE)
FIELD_NAMES = {DATE: "成交日期", SYMBOL: "证券代码", KIND: "买入还是卖出", SHARES: "成交数量",
               PRICE: "成交价", AMOUNT: "成交金额", NET: "发生金额", COMMISSION: "佣金",
               OTHER_FEES: "其他费用", TAX: "印花税"}
HEADER_WITHIN = 40

NEW, EXISTS = "new", "exists"

NO_HEADER = ("没认出表头：找不到写着「成交日期」「证券代码」「成交数量」的那一行。"
             "要的是券商软件导出的「交割单」「历史成交」或「当日成交」。")
WRONG_FORMAT = "这种格式这里读不了。用 Excel 或 WPS 打开它，另存为 CSV 再选。"
BROKEN_WORKBOOK = "这个 Excel 文件打不开。用 Excel 或 WPS 打开它，另存为 CSV 再选。"
NO_EXCEL_READER = "这台电脑上还没装读 Excel 的组件。用 Excel 或 WPS 打开它，另存为 CSV 再选。"

_SKIP, _SHORT, _RIGHTS, _NEW_STOCK = "skip", "short", "rights", "new_stock"
# 从上往下第一条对上的算数，次序不能换：「融券回购」「配股认购」「红利税」也都对得上后面的规则。
_KIND_RULES = tuple((re.compile(pattern, re.IGNORECASE), verdict) for pattern, verdict in (
    (r"撤|废单|冻", _SKIP),
    (r"回购|购回|返售", _SKIP),
    (r"利息|结息|息归本", _SKIP),
    (r"配股", _RIGHTS),
    (r"申购|配号|中签|认购|赎回", _SKIP),
    (r"税(?![前后])", _SKIP),
    (r"融券|还券", _SHORT),
    (r"新股入", _NEW_STOCK),
    (r"^(?!.*(上市|流通)).*(红股|送股|转增|送转)", "adjust"),
    (r"股息|红利|派息|分红|股利", "dividend"),
    (r"买|^b(uy)?$", "buy"),
    (r"卖|^s(ell)?$", "sell"),
    (r"银行|银证|转账|存管|保证金|资金|存入|取出|托管|指定交易|融资|还款|担保", _SKIP),
))
_TOTALS = {"合计", "总计", "小计", "汇总"}
_REVERSE_REPO = ("204", "1318")
NOT_FILLED = "没有成交的委托"
REVERSE_REPO = "国债逆回购"

_AMOUNT_TOLERANCE = 0.01
_SAME_DAY_TOLERANCE = 0.005
_FEE_CEILING = 0.1


class ImportFileError(ValueError):
    pass


class _Unreadable(Exception):
    pass


class _NotATrade(Exception):
    pass


@dataclass(frozen=True)
class Table:
    header: tuple[str, ...]
    rows: tuple[tuple[int, Sequence], ...]  # 文件里第几行（从 1 数）、这一行的各格
    columns: Mapping[str, tuple[int, ...]]
    day: date | None = None  # 文件里没有日期时，整份按这一天记

    @property
    def missing(self) -> list[str]:
        return [field for field in REQUIRED if field not in self.columns and not (field == DATE and self.day)]

    @property
    def date_like(self) -> list[int]:
        found = []
        for i in range(len(self.header)):
            texts = [text for _, cells in self.rows if i < len(cells) and (text := _clean(cells[i]))]
            if 2 * sum(_day(text) is not None for text in texts) > len(texts):
                found.append(i)
        return found

    def pointing(self, picked: Mapping[str, int]) -> Table:
        return replace(self, columns={**self.columns, **{f: (i,) for f, i in picked.items()}})


@dataclass(frozen=True)
class Line:
    status: str
    record: dict
    note: str = ""


@dataclass(frozen=True)
class Preview:
    lines: tuple[Line, ...]
    broken: tuple[tuple[int, str], ...]  # 文件里第几行、为什么读不懂
    skipped: Mapping[str, int]
    estimated: tuple[str, ...]  # 文件里没有、按成本模型估的费用

    @property
    def fresh(self) -> list[dict]:
        return [line.record for line in self.lines if line.status == NEW]


def read_table(content: bytes) -> Table:
    best = None
    for rows, by_comma in _readings(content):
        for i, (_, cells) in enumerate(rows[:HEADER_WITHIN]):
            columns = match_columns(cells)
            if len(columns) > (len(best[0]) if best else 1):
                best = columns, rows, i, by_comma
    if best is None:
        raise ImportFileError(NO_HEADER)
    columns, rows, at, by_comma = best
    header = tuple(_clean(cell) for cell in rows[at][1])
    # 逗号分隔的不裁：多出来的格子说明金额里的千分位没加引号，列已经错位，要留着让那一行报出来。
    body = tuple((n, cells if by_comma else cells[:len(header)]) for n, cells in rows[at + 1:])
    if DATE not in columns and TIME in columns:
        clocks = (_Row(cells, columns).text(TIME) for _, cells in body)
        if _day(next((text for text in clocks if text), "")):
            columns[DATE] = columns[TIME]
    return Table(header, body, columns)


def match_columns(header: Sequence) -> dict[str, tuple[int, ...]]:
    titles = [_title(cell) for cell in header]
    found = {field: tuple(titles.index(name) for name in names if name in titles)
             for field, names in TITLES.items()}
    return {field: columns for field, columns in found.items() if columns}


def preview(table: Table, trades: pd.DataFrame, *, costs: Costs, names: Mapping[str, str], today: date,
            price_range: Callable[[str, date], tuple[float, float] | None]) -> Preview:
    found, broken, skipped = _read(table)
    found = _oldest_first(found)
    records, notes = [], []
    estimated = tuple(name for column, name in (("fee", "佣金"), ("tax", "印花税"))
                      if any(item.record.get(column) is None for item in found
                             if item.record["kind"] in ("buy", "sell")
                             and (column == "fee" or item.record["kind"] == "sell")))
    _share_minimum_commission([item.record for item in found], costs)
    for item in found:
        written = "".join(item.record["name"].split())
        # 名称以本地的为准：券商文件里的会带 XD、DR 这类前缀，还会截掉末尾的字。
        name = names.get(item.record["symbol"]) or written
        record = schema.apply_defaults({**item.record, "name": name}, costs=costs)
        issues = schema.validate_trade(record, today=today, context=schema.Context(
            price_range=price_range(record["symbol"], record["date"])))
        if blocking := schema.blocking_issues(issues):
            broken.append((item.row, "；".join(issue.message for issue in blocking)))
            continue
        records.append(record)
        said = [issue.message for issue in issues if issue.code == schema.PRICE_OUT_OF_RANGE]
        if written and not set(written) & set(name):
            # 港股的 0700 在 Excel 里存一遍会变成 700，补零之后成了另一只票，只有名称看得出不对。
            said.append(f"文件里写的名称是「{written}」")
        notes.append(said)
    lines = [Line(status, record, "；".join(filter(None, [note, *said])) if status == NEW else "")
             for record, said, (status, note) in zip(records, notes, compare(records, trades))]
    return Preview(lines=tuple(sorted(lines, key=lambda line: line.status != NEW)),
                   broken=tuple(sorted(broken)), skipped=skipped, estimated=estimated)


def compare(records: Sequence[Mapping], trades: pd.DataFrame) -> list[tuple[str, str]]:
    """每条记录是新的还是账本里已经有了，附一句要留意的。

    按笔数抵，不按「出现过没有」：同一天同价同量买了两次、账本里只记了一次，另一次仍然是新的。
    """
    ledger = Counter(_identity(row) for row in trades.to_dict("records"))
    marks: list[tuple[str, str]] = []
    unmatched: dict[tuple, list[int]] = defaultdict(list)
    for i, record in enumerate(records):
        key = _identity(record)
        if ledger[key]:
            ledger[key] -= 1
            marks.append((EXISTS, ""))
        else:
            marks.append((NEW, ""))
            unmatched[key[:3]].append(i)

    left: dict[tuple, list[tuple]] = defaultdict(list)
    for key in ledger.elements():
        if None not in key[3:]:
            left[key[:3]].append(key[3:])
    for group, rows in unmatched.items():
        if not (booked := left.get(group)):
            continue
        same = _same_total([_identity(records[i])[3:] for i in rows], booked)
        for i in rows:
            marks[i] = (EXISTS, "") if same else (NEW, _already_booked(group[2], booked))
    return marks


def write(records: Sequence[Mapping], path: str | Path, *, now: datetime | None = None) -> list[str]:
    with store.locked(path):
        if not (Path(path).exists() or store.backup_path(path).exists()):
            # 第一次记账就是导入时，先存一份空的：没有上一版，「恢复上一版」就撤不回这次导入。
            store.save_trades(store.empty_trades(), path)
        trades = store.load_trades(path)
        # 锁里再比一遍：连点两下，或者另一个标签页刚导过同一份文件，预览时算的「会导入」就过时了。
        fresh = [record for record, (status, _) in zip(records, compare(records, trades)) if status == NEW]
        if not fresh:
            return []
        ids = store.new_trade_ids(trades["trade_id"], now or datetime.now())
        rows = [{column: record.get(column) for column in schema.COLUMNS} | {"trade_id": trade_id}
                for trade_id, record in zip(ids, fresh)]
        store.save_trades(pd.concat([trades, pd.DataFrame(rows)], ignore_index=True), path)
    return [row["trade_id"] for row in rows]


@dataclass(frozen=True)
class _Found:
    row: int
    clock: str
    record: dict


class _Row:
    def __init__(self, cells: Sequence, columns: Mapping[str, tuple[int, ...]]):
        self._cells, self._columns = cells, columns

    def has(self, field: str) -> bool:
        return field in self._columns

    def texts(self, field: str) -> list[str]:
        cells = (_clean(self._cells[i]) for i in self._columns.get(field, ()) if i < len(self._cells))
        return [text for text in cells if text]

    def text(self, field: str) -> str:
        return next(iter(self.texts(field)), "")

    def numbers(self, field: str) -> list[float]:
        found = (_number(text, FIELD_NAMES[field]) for text in self.texts(field))
        return [value for value in found if value is not None]

    def number(self, field: str) -> float | None:
        return next(iter(self.numbers(field)), None)


def _readings(content: bytes) -> Iterator[tuple[list, bool]]:
    if content.startswith(b"PK\x03\x04"):
        for rows in _workbook(content):
            yield rows, False
        return
    if content.startswith(b"\xd0\xcf\x11\xe0") or content.lstrip(b"\xef\xbb\xbf\r\n\t ").startswith(b"<"):
        raise ImportFileError(WRONG_FORMAT)
    lines = _decode(content).splitlines()
    # 制表符分隔的不认引号：格子里不会有制表符，一个没配对的引号却会把后面许多行吞成一格。
    yield _delimited(lines, "\t", csv.QUOTE_NONE), False
    yield _delimited(lines, ",", csv.QUOTE_MINIMAL), True


def _delimited(lines: list[str], delimiter: str, quoting: int) -> list[tuple[int, list[str]]]:
    reader = csv.reader(lines, delimiter=delimiter, quoting=quoting)
    try:
        return [(reader.line_num, cells) for cells in reader]
    except csv.Error:
        return []


def _decode(content: bytes) -> str:
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return content.decode("utf-16", errors="replace")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("gb18030", errors="replace")


def _workbook(content: bytes) -> list[list[tuple[int, tuple]]]:
    try:
        import openpyxl
    except ImportError as e:
        raise ImportFileError(NO_EXCEL_READER) from e
    sheets = []
    try:
        book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        for sheet in book.worksheets:
            # 有的软件写进去的表格范围是错的（只有 A1），不重置就只读得到一格，也不报错。
            sheet.reset_dimensions()
            sheets.append(list(enumerate(sheet.iter_rows(values_only=True), 1)))
    except Exception as e:
        raise ImportFileError(BROKEN_WORKBOOK) from e
    return sheets


def _clean(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(" ")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if quoted := re.fullmatch(r'=?"(.*)"', text):
        text = quoted[1]
    return text.lstrip("'").strip()


def _title(cell) -> str:
    return re.sub(r"[(\[【].*?[)\]】]|\s|:$", "", _clean(cell))


def _read(table: Table) -> tuple[list[_Found], list[tuple[int, str]], Counter]:
    found: list[_Found] = []
    broken: list[tuple[int, str]] = []
    skipped: Counter = Counter()
    for number, cells in table.rows:
        row = _Row(cells, table.columns)
        if not _is_record(row):
            continue
        try:
            if any(_clean(cell) for cell in cells[len(table.header):]):
                raise _Unreadable("这一行比表头多出几格，列对不上")
            found.append(_Found(number, _clock(row.text(TIME)), _record(row, table.day)))
        except _NotATrade as e:
            skipped[str(e)] += 1
        except _Unreadable as e:
            broken.append((number, str(e)))
    return found, broken, skipped


def _is_record(row: _Row) -> bool:
    day, symbol, kinds = row.text(DATE), row.text(SYMBOL), row.texts(KIND)
    if {day.rstrip(":"), symbol.rstrip(":"), *kinds} & _TOTALS or _title(day) in TITLES[DATE]:
        return False
    return bool(symbol or kinds or _day(day))


def _record(row: _Row, day: date | None) -> dict:
    kind = _kind(row)
    symbol = _symbol(row.text(SYMBOL))
    if kind in ("buy", "sell") and symbol.startswith(_REVERSE_REPO):
        raise _NotATrade(REVERSE_REPO)
    day = day or _day(row.text(DATE))
    if day is None:
        raise _Unreadable(f"日期「{row.text(DATE)}」看不懂" if row.text(DATE) else "没有日期")
    record = {"date": day, "time": _clock(row.text(TIME))[:5], "symbol": symbol,
              "name": row.text(NAME), "kind": kind}
    if kind == "dividend":
        return record | {"amount": _dividend(row)}
    if kind == "adjust":
        return record | {"shares": next((n for n in row.numbers(SHARES) if n), None)}
    return record | _filled(row, kind)


def _kind(row: _Row) -> str:
    said = row.texts(KIND)
    verdict, text = next(((v, text) for text in said if (v := _verdict(text))), (None, ""))
    if verdict is None:
        raise _Unreadable(f"不认识的类型「{_label(said[0])}」" if said else "没写是买入还是卖出")
    if verdict == _SKIP:
        raise _NotATrade(_label(text))
    if verdict == _SHORT:
        raise _Unreadable("账本不记融券")
    if verdict == _RIGHTS:
        raise _Unreadable("配股要自己记：记成一笔买入，成交价填配股价")
    if verdict == _NEW_STOCK:
        if not row.number(PRICE):
            raise _Unreadable("新股入账没写价格，要自己记：记成一笔买入，成交价填发行价")
        return "buy"
    return verdict


def _label(text: str) -> str:
    # 类型常常要从「摘要」里认，那里面会带银行名和卡号尾数，只取最前面那个词。
    return re.split(r"[\s(:\d]", text)[0] or text[:10]


def _verdict(text: str) -> str | None:
    if "买" in text and "卖" in text:
        return None  # 「证券买卖」这种只说是买卖，方向写在别的列里
    return next((verdict for pattern, verdict in _KIND_RULES if pattern.search(text)), None)


def _filled(row: _Row, kind: str) -> dict:
    shares, price, amount = row.number(SHARES), row.number(PRICE), row.number(AMOUNT)
    if shares == 0:
        raise _NotATrade(NOT_FILLED)
    if kind == "buy" and shares is not None and shares < 0:
        raise _Unreadable("买入的股数是负的，可能是撤单")
    shares = None if shares is None else abs(shares)
    if shares and price and amount is not None:
        worth = shares * price
        if abs(worth - abs(amount)) > max(worth * _AMOUNT_TOLERANCE, 1):
            raise _Unreadable(f"股数 × 成交价是 {_plain(worth)}，和成交金额 {_plain(abs(amount))} 对不上")
    fee, tax = _costs(row, kind, abs(amount or 0))
    return {"shares": shares, "price": price, "fee": fee, "tax": tax}


def _costs(row: _Row, kind: str, amount: float) -> tuple[float | None, float | None]:
    tax = abs(row.number(TAX) or 0) if row.has(TAX) else None
    fee = None
    if row.has(COMMISSION) or row.has(OTHER_FEES):
        fee = round(abs(row.number(COMMISSION) or 0) + sum(abs(n) for n in row.numbers(OTHER_FEES)), 2)
    # 成交金额和发生金额都有时，两者之差才是真正扣掉的钱：「手续费」有的券商写的是合计，加上印花税就算重了。
    net = abs(row.number(NET) or 0)
    paid = round(net - amount if kind == "buy" else amount - net, 2) if net and amount else 0
    if (tax or 0) <= paid <= amount * _FEE_CEILING and paid > 0:
        return round(paid - (tax or 0), 2), tax or 0.0
    return fee, tax


def _dividend(row: _Row) -> float:
    amount = next((n for field in (NET, AMOUNT) for n in row.numbers(field) if n), None)
    if amount is None:
        raise _Unreadable("分红没写到账多少钱")
    if amount < 0:
        raise _Unreadable("分红的金额是负的，多半是补扣的红利税：填进那笔分红的「佣金」")
    return amount


def _symbol(text: str) -> str:
    if not text:
        raise _Unreadable("没有证券代码")
    bare = re.sub(r"\.0+$|^(sh|sz|bj)[.:]?|[.:]?(sh|sz|bj|ss|xshg|xshe)$", "", text, flags=re.IGNORECASE)
    # 只补不超过四位的：Excel 吃掉前导零的只会是 000001 到 003999，五位的是港股。
    if re.fullmatch(r"[1-9][0-9]{0,3}", bare):
        return bare.zfill(6)
    if not re.fullmatch(r"[0-9]{6}", bare):
        raise _Unreadable(f"「{text}」不是 A 股的 6 位代码")
    return bare


def _day(text: str) -> date | None:
    found = (re.match(r"(\d{4})(\d{2})(\d{2})(?:\d{6})?(?!\d)", text)
             or re.match(r"(\d{4})\D(\d{1,2})\D(\d{1,2})(?!\d)", text))
    if not found:
        return None
    try:
        day = date(*map(int, found.groups()))
    except ValueError:
        return None
    return day if 1990 <= day.year < 2100 else None


def _clock(text: str) -> str:
    if found := re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", text):
        hour, minute, second = (int(part or 0) for part in found.groups())
    elif re.fullmatch(r"\d{5,8}", text) and _day(text) is None:
        padded = text.zfill(6 if len(text) <= 6 else 8)
        hour, minute, second = int(padded[:2]), int(padded[2:4]), int(padded[4:6])
    else:
        return ""
    return f"{hour:02d}:{minute:02d}:{second:02d}" if hour < 24 and minute < 60 and second < 60 else ""


def _number(text: str, name: str) -> float | None:
    bare = re.sub(r"[,\s¥元股份张]", "", text)
    if not bare.strip("-"):
        return None
    try:
        value = float(bare)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise _Unreadable(f"{name}「{text}」不是数字")
    return value


def _oldest_first(found: list[_Found]) -> list[_Found]:
    """账本里同一天的按写入的先后配对，新的在前的文件原样写进去，当天先买后卖就成了先卖后买。"""
    if found and found[0].record["date"] > found[-1].record["date"]:
        found = found[::-1]
    untimed = {item.record["date"] for item in found if not item.clock}
    return sorted(found, key=lambda item: (
        item.record["date"], "" if item.record["date"] in untimed else item.clock))


def _share_minimum_commission(records: Sequence[dict], costs: Costs) -> None:
    """一张委托常常分几笔成交，最低佣金只收一次；逐笔按最低佣金估，会多出好几倍。"""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for record in records:
        if record["kind"] in ("buy", "sell") and (record["shares"] or 0) > 0 and (record["price"] or 0) > 0:
            groups[record["date"], record["symbol"], record["kind"]].append(record)
    for group in groups.values():
        total = sum(record["shares"] * record["price"] for record in group)
        for record in group:
            if record["fee"] is None:
                share = record["shares"] * record["price"] / total
                record["fee"] = round(commission(total, costs) * share, 2)


def _identity(row: Mapping) -> tuple:
    kind = str(row["kind"])
    measures = {"dividend": ("amount",), "adjust": ("shares",)}.get(kind, ("shares", "price"))
    numbers = (schema.to_number(row[column]) for column in measures)
    return (schema.parse_date(row["date"]), str(row["symbol"]).strip(), kind,
            *(None if number is None else round(number, 3) for number in numbers))


def _same_total(mine: Sequence[tuple], booked: Sequence[tuple]) -> bool:
    """券商按每次撮合列一行，手记的常常合成一笔：这天同方向的股数和金额加起来都一样，就是同一批。"""
    if len(mine[0]) != 2:
        return False
    (shares, worth), (their_shares, their_worth) = (
        (sum(s for s, _ in rows), sum(s * p for s, p in rows)) for rows in (mine, booked))
    return (math.isclose(shares, their_shares, abs_tol=0.01)
            and abs(worth - their_worth) <= worth * _SAME_DAY_TOLERANCE)


def _already_booked(kind: str, booked: Sequence[tuple]) -> str:
    name = schema.KIND_NAMES[kind]
    if len(booked) > 1:
        return f"账本里这天另有 {len(booked)} 笔{name}对不上，别记重了"
    unit = " 元" if kind == "dividend" else " 股"
    shares, *price = booked[0]
    what = _plain(shares) + unit + (f" × {_plain(price[0])}" if price else "")
    return f"账本里这天另有一笔{name}：{what}，别记重了"


def _plain(value: float) -> str:
    return f"{value:,.3f}".rstrip("0").rstrip(".")
