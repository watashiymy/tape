from __future__ import annotations

import math
import zlib
from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

from quant.config import Costs
from quant.data.cache import BarCache
from quant.journal import analytics, export, pnl, schema, stops, store
from quant.market.session import Calendar
from quant.report import fmt
from quant.strategy import REGISTRY, strategy_label

KIND_LABELS = dict(schema.KIND_NAMES)
SOURCE_LABELS = {**{key: f"{strategy_label(key)}信号" for key in REGISTRY},
                 "discretionary": "自主决策", "other": "其他"}

TRADE_KINDS = ("buy", "sell")
OTHER_KINDS = ("adjust", "dividend")

# 上交所开市日。不给下限的话，date_input 只能选到默认值往前十年，更早的交易补记不了。
EARLIEST_DAY = date(1990, 12, 19)

DEFAULT_SOURCE = "discretionary"

KIND_KEY = "journal_kind"
DATE_KEY = "journal_date"
TIME_KEY = "journal_time"
SYMBOL_KEY = "journal_symbol"
SHARES_KEY = "journal_shares"
PRICE_KEY = "journal_price"
FEE_KEY = "journal_fee"
TAX_KEY = "journal_tax"
SOURCE_KEY = "journal_source"
STOP_KEY = "journal_stop_plan"
REASON_KEY = "journal_reason"
NOTE_KEY = "journal_note"
SUBMIT_KEY = "journal_submit"

OTHER_KIND_KEY = "journal_other_kind"
OTHER_DATE_KEY = "journal_other_date"
OTHER_SYMBOL_KEY = "journal_other_symbol"
OTHER_SHARES_KEY = "journal_other_shares"
OTHER_AMOUNT_KEY = "journal_other_amount"
OTHER_SOURCE_KEY = "journal_other_source"
OTHER_REASON_KEY = "journal_other_reason"
OTHER_SUBMIT_KEY = "journal_other_submit"

FILTER_START_KEY = "journal_filter_start"
FILTER_END_KEY = "journal_filter_end"
FILTER_SYMBOL_KEY = "journal_filter_symbols"
FILTER_KIND_KEY = "journal_filter_kinds"
FILTER_SOURCE_KEY = "journal_filter_sources"
FILTER_REASON_KEY = "journal_filter_reason"

SAVE_KEY = "journal_save"
RESTORE_KEY = "journal_restore"
RESTORE_ASK_KEY = "journal_restore_ask"
RESTORE_OK_KEY = "journal_restore_ok"
RESTORE_CANCEL_KEY = "journal_restore_cancel"
CSV_KEY = "journal_export_csv"
XLSX_KEY = "journal_export_xlsx"
FILTER_CLEAR_KEY = "journal_filter_clear"

COST_SIG_KEY = "journal_cost_signature"
NAME_HINT_KEY = "journal_name_hint"
FLASH_KEY = "journal_flash"
PREFILL_KEY = "journal_prefill"
PREFILLED_KEY = "journal_prefilled"
JUMP_KEY = "journal_jump"
CLEAR_KEY = "journal_clear_form"

# 从别处来记账时，表单按哪一种情况预填；后三种是写在网址参数里带过来的。
FROM_CHART, FROM_STOP, MISSED_BUY, LOOK_UP = "chart", "stop", "missed", "records"
WHY_PARAM, SYMBOL_PARAM = "why", "symbol"

MONEY_FORMAT = "%,.2f"

DELETE_COLUMN = "删除"
DELETE_LABEL = ":material/delete:"
DELETE_WIDTH = 48
DELETE_CLICK_KEY = "journal_delete_click"
DELETE_ASK_KEY = "journal_delete_ask"
DELETE_OK_KEY = "journal_delete_ok"
DELETE_CANCEL_KEY = "journal_delete_cancel"

WEIGHTS_FORM_KEY = "journal_weights_form"
# 等于 palette.PRIMARY_RAMP 的档数：同一个色相只分得出这么多档。
WEIGHTS_DONUT_KEEP = 5

SYMBOL_COLUMN = "代码"
NAME_COLUMN = "名称"
PRICE_COLUMN = "最新价"
FLOAT_PNL_COLUMN = "浮动盈亏"
GAIN_COLUMN = "盈亏%"
CHANGE_COLUMN = "涨跌"
ROOM_COLUMN = "离止损%"
DAYS_COLUMN = "持有天数"
SHARES_COLUMN = "股数"
UNIT_COST_COLUMN = "单位成本"
STOP_COLUMN = "计划止损"
STOP_UNSET = "没填"
PRICE_DAY_COLUMN = "价格日期"
DIRECTION_COLUMNS = (FLOAT_PNL_COLUMN, GAIN_COLUMN, CHANGE_COLUMN)

LOG_LABELS = {
    "trade_id": "记录号", "date": "日期", "time": "时刻", "symbol": "代码",
    "name": "名称", "kind": "类型", "shares": "股数", "price": "成交价",
    "amount": "金额", "fee": "佣金", "tax": "印花税", "source": "来源",
    "stop_plan": "计划止损", "reason": "理由", "note": "备注",
}

EDITOR_ORDER = (DELETE_COLUMN, "date", "symbol", "name", "kind", "shares", "price", "amount",
                "source", "reason", "stop_plan", "fee", "tax", "time", "note", "trade_id")

CACHE_ERRORS = (RuntimeError, OSError, ValueError)


def flash(level: str, text: str) -> None:
    """留到下一轮再显示：写盘之后会整页重跑，当场画的提示会丢。"""
    st.session_state.setdefault(FLASH_KEY, []).append((level, text))


def spent_note(e: BaseException) -> str:
    """save_trades 换文件失败、而上一版已经被顶掉时，会用 add_note 把这句话附在异常上。"""
    said = getattr(e, "__notes__", ())
    return store.PREVIOUS_VERSION_SPENT if store.PREVIOUS_VERSION_SPENT in said else ""


def show_flash() -> None:
    messages = st.session_state.pop(FLASH_KEY, [])
    for level, text in messages:
        if level == "error":
            st.error(text)
        elif level == "warn":
            st.warning(text)
        else:
            st.toast(text)


def prefills(signals: pd.DataFrame, names: Mapping[str, str] | None = None
             ) -> tuple[dict, ...]:
    lookup = dict(names or {})
    out: list[dict] = []
    for row in signals.to_dict("records"):
        symbol = str(row.get("symbol") or "").strip()
        strategy = str(row.get("strategy") or "").strip()
        action = str(row.get("action") or "buy").strip().lower()
        name = next((n for n in (row.get("name"), lookup.get(symbol)) if not schema.is_blank(n)), "")
        out.append({
            "symbol": symbol,
            "name": str(name).strip(),
            "date": schema.parse_date(row.get("date")),
            "kind": "sell" if action == "sell" else "buy",
            "source": strategy if strategy in schema.SOURCES else "other",
        })
    return tuple(out)


def request_entry(prefill: Mapping) -> None:
    st.session_state[PREFILL_KEY] = dict(prefill)
    st.session_state[JUMP_KEY] = True


def link_params(why: str, symbol: str) -> dict[str, str]:
    return {WHY_PARAM: why, SYMBOL_PARAM: symbol} if symbol else {}


def take_link(params: MutableMapping[str, str], trades: pd.DataFrame) -> str:
    """返回历史记录替他筛出了哪只票，没有筛就是空串。必须在表单和筛选控件创建之前调。"""
    why, symbol = params.get(WHY_PARAM, ""), params.get(SYMBOL_PARAM, "").strip()
    if not why:
        return ""
    # 不清掉的话，之后每动一下控件都会重新预填，把他改过的冲掉。
    params.clear()
    if why in (FROM_STOP, MISSED_BUY):
        st.session_state[PREFILL_KEY] = {"symbol": symbol, "why": why,
                                         "kind": "sell" if why == FROM_STOP else "buy"}
    elif why == LOOK_UP and symbol in filter_options(trades, "symbol"):
        clear_filters()
        st.session_state[FILTER_SYMBOL_KEY] = [symbol]
        return symbol
    return ""


def jump_if_requested(page) -> None:
    if st.session_state.pop(JUMP_KEY, False):
        st.switch_page(page)


def next_trading_day(day: date, calendar: Calendar | None) -> date | None:
    """日历没有覆盖到的日子返回 None，意思是不知道，不能按工作日猜：猜错了会被当成成交日记下来。"""
    d = day + timedelta(days=1)
    while calendar is not None and calendar.covers(d):
        if calendar.is_trading(d):
            return d
        d += timedelta(days=1)
    return None


def held_shares(positions: Iterable[pnl.Position], symbol: str) -> float | None:
    """没有持仓记录时返回 None（不知道）而不是 0：给 0 的话，漏记过买入的正常卖出都会报卖超。"""
    return next((p.shares for p in positions if p.symbol == symbol), None)


@dataclass(frozen=True)
class Prefilled:
    symbol: str
    kind: str
    source: str
    signal_day: date | None
    fill_day: date | None  # 信号日之后的第一个交易日；None 是日历里查不到
    shares: float | None  # 只有卖出、而且账上有持仓时才有
    why: str = ""  # 空的是按信号预填的


def apply_prefill(positions: Iterable[pnl.Position], load_calendar: Callable[[], Calendar | None],
                  today: date) -> None:
    """必须在录入控件创建之前调。"""
    prefill = st.session_state.pop(PREFILL_KEY, None)
    if not prefill:
        return
    symbol, kind = str(prefill.get("symbol") or ""), prefill.get("kind") or "buy"
    source, why = prefill.get("source") or DEFAULT_SOURCE, prefill.get("why") or ""
    position = next((p for p in positions if p.symbol == symbol), None)
    if name := str(prefill.get("name") or (position.name if position else "")).strip():
        st.session_state[NAME_HINT_KEY] = {symbol: name}
    held = position.shares if position and position.shares > 0 and kind == "sell" else None
    signal_day = fill_day = None
    day = today
    if why == MISSED_BUY:
        day = None
        st.session_state[OTHER_SYMBOL_KEY] = symbol
    elif not why:
        signal_day = schema.parse_date(prefill.get("date"))
        fill_day = next_trading_day(signal_day, load_calendar()) if signal_day else None
        day = fill_day if fill_day and fill_day <= today else None

    st.session_state[SYMBOL_KEY] = symbol
    st.session_state[KIND_KEY] = kind
    st.session_state[SOURCE_KEY] = source
    st.session_state[DATE_KEY] = day
    st.session_state[SHARES_KEY] = held
    st.session_state.pop(COST_SIG_KEY, None)
    st.session_state[PREFILLED_KEY] = None if why == FROM_CHART else Prefilled(
        symbol, kind, source, signal_day, fill_day, held, why)


def prefilled() -> Prefilled | None:
    """代码对不上就作废：记完一笔、改了代码、离开过本页，都会让代码那一格变掉。"""
    done = st.session_state.get(PREFILLED_KEY)
    if done is not None and st.session_state.get(SYMBOL_KEY) != done.symbol:
        done = st.session_state[PREFILLED_KEY] = None
    return done


def hinted_name(symbol: str, names: Mapping[str, str] | None = None) -> str:
    hint = st.session_state.get(NAME_HINT_KEY) or {}
    return str((names or {}).get(symbol) or hint.get(symbol) or "").strip()


def bars(symbol: str, cache_dir: str | Path) -> pd.DataFrame | None:
    try:
        df = BarCache(cache_dir).load(symbol)
    except CACHE_ERRORS:
        return None
    if df is None or df.empty:
        return None
    return df.sort_index()


def price_range(symbol: str, day: date | None,
                cache_dir: str | Path) -> tuple[float, float] | None:
    if not symbol or day is None:
        return None
    df = bars(symbol, cache_dir)
    if df is None or not {"low", "high"} <= set(df.columns):
        return None
    picked = df[df.index.normalize() == pd.Timestamp(day)]
    if picked.empty:
        return None
    return float(picked["low"].iloc[-1]), float(picked["high"].iloc[-1])


def sync_auto_costs(*, kind: str, day: date | None, shares, price,
                    costs: Costs) -> None:
    signature = (kind, str(day), shares, price)
    # 这不是缓存：每轮都重写的话，用户改成券商实际值的费用会被盖掉。
    if st.session_state.get(COST_SIG_KEY) == signature:
        return
    st.session_state[COST_SIG_KEY] = signature
    auto = schema.apply_defaults(
        {"kind": kind, "date": day, "shares": shares, "price": price}, costs=costs)
    st.session_state[FEE_KEY] = float(auto["fee"] or 0.0)
    st.session_state[TAX_KEY] = float(auto["tax"] or 0.0)


def exact(value: float, *, least: int = 2) -> str:
    whole, _, frac = f"{value:,.6f}".partition(".")
    frac = frac.rstrip("0").ljust(least, "0")
    return f"{whole}.{frac}" if frac else whole


def entry_summary(*, kind: str, day: date | None, shares, price, fee, tax,
                  costs: Costs) -> str:
    record = schema.apply_defaults({"kind": kind, "date": day, "shares": shares,
                                    "price": price, "fee": fee, "tax": tax}, costs=costs)
    n, unit, amount = (schema.to_number(record[k]) for k in ("shares", "price", "amount"))
    if n is None or unit is None or amount is None or n <= 0 or unit <= 0:
        return ""
    fee_v = schema.to_number(record["fee"]) or 0.0
    tax_v = schema.to_number(record["tax"]) or 0.0
    total, verb = ((amount + fee_v + tax_v, "共付出") if kind == "buy"
                   else (amount - fee_v - tax_v, "到手"))
    return (f"{KIND_LABELS.get(kind, kind)} {exact(n, least=0)} 股 × {exact(unit)} = "
            f"{fmt.fmt_amount(amount, decimals=2)} 元；"
            f"佣金 {fmt.fmt_amount(fee_v, decimals=2)}、印花税 {fmt.fmt_amount(tax_v, decimals=2)}，"
            f"{verb} {fmt.fmt_amount(total, decimals=2)} 元")


def submit(row: Mapping, *, path: str | Path, costs: Costs,
           names: Mapping[str, str] | None = None,
           price_range_: tuple[float, float] | None = None,
           position_shares: float | None = None,
           today: date) -> bool:
    record = schema.apply_defaults(row, costs=costs, names=names)
    issues = schema.validate_trade(record, today=today, context=schema.Context(
        names=names, price_range=price_range_, position_shares=position_shares))
    if schema.has_blocking(issues):
        flash("error", "这一笔**没有**记下来（下面这些必须先改）：" +
              "；".join(i.message for i in schema.blocking_issues(issues)))
        return False
    try:
        trade_id = store.append_trade(record, path)
    except (OSError, ValueError, RuntimeError) as e:
        flash("error", f"保存失败（{type(e).__name__}: {e}），这一笔没有记下来。{spent_note(e)}")
        return False
    flash("ok", f"已记下 {KIND_LABELS.get(record['kind'], record['kind'])} "
                f"{record['symbol']}（记录号 {trade_id}）")
    for issue in schema.warnings(issues):
        flash("warn", f"{trade_id} 已记下，但请复核：{issue.message}")
    clear_entry_form(record["kind"])
    return True


_TRADE_FORM_BLANK = {SYMBOL_KEY: "", SHARES_KEY: None, PRICE_KEY: None, STOP_KEY: None,
                     REASON_KEY: "", NOTE_KEY: "", TIME_KEY: ""}
_OTHER_FORM_BLANK = {OTHER_SYMBOL_KEY: "", OTHER_SHARES_KEY: None,
                     OTHER_AMOUNT_KEY: None, OTHER_REASON_KEY: ""}


def clear_entry_form(kind: str = "buy") -> None:
    st.session_state[CLEAR_KEY] = "other" if kind in OTHER_KINDS else "trade"


def apply_pending_clear() -> None:
    which = st.session_state.pop(CLEAR_KEY, None)
    # 必须写回空值，不能删键：删键只清了后台，浏览器里的旧值下一次操作又会送回来。
    if which == "trade":
        st.session_state.update(_TRADE_FORM_BLANK)
    elif which == "other":
        st.session_state.update(_OTHER_FORM_BLANK)


@dataclass(frozen=True)
class RestorePlan:
    """恢复上一版之后，现在的记录会变成什么样。"""
    back: list[dict]  # 会回来的
    gone: list[dict]  # 会消失的
    reverted: list[tuple[dict, list[str]]]  # 会改回去的：上一版里的那一条，和改回哪几项


def restore_plan(trades: pd.DataFrame, path: str | Path) -> RestorePlan:
    """上一版读不出来时，抛 store.load_trades 的那个 RuntimeError。"""
    before, now = ({str(row["trade_id"]): row for row in df.to_dict("records")}
                   for df in (store.load_trades(store.backup_path(path)), trades))
    changed = [(row, [LOG_LABELS[c] for c in schema.COLUMNS if not _same_cell(c, row[c], now[i][c])])
               for i, row in before.items() if i in now]
    return RestorePlan(back=[row for i, row in before.items() if i not in now],
                       gone=[row for i, row in now.items() if i not in before],
                       reverted=[(row, columns) for row, columns in changed if columns])


def restore_backup(*, path: str | Path) -> bool:
    """记录换没换。只恢复了一半时也算换了。"""
    try:
        n = store.restore_backup(path)
    except FileNotFoundError as e:
        flash("error", str(e))
        return False
    # RestoreHalfDone 也是 RuntimeError，必须排在下面那个 except 前面：这时记录已经换成了上一版，不能说「未被修改」。
    except store.RestoreHalfDone as e:
        why = e.__cause__ or e
        kept, bak = e.kept.name, store.backup_path(path).name
        flash("error", f"只恢复了一半（{type(why).__name__}: {why}）：记录已经换成了上一版，"
                       f"但点恢复之前的那一版没能留成新的上一版，现在点「恢复上一版」换不回它。"
                       f"它没有丢，在记录文件旁边的 `{kept}` 里。要把它换回来：\n\n"
                       f"1. 先解决括号里的问题（比如磁盘满了，就先腾出些空间）；\n"
                       f"2. 先把文件夹里现有的 `{bak}` 删掉——它现在和记录一模一样，删了不丢东西；\n"
                       f"3. 再把 `{kept}` 改名为 `{bak}`；\n"
                       f"4. 回到这里点「恢复上一版」。")
        return True
    except (OSError, ValueError, RuntimeError) as e:
        flash("error", f"恢复失败（{type(e).__name__}: {e}），记录未被修改。")
        return False
    flash("ok", f"已恢复上一版（{n:,} 条记录）。刚才那版成了备份，再点一次可以换回。")
    return True


def editor_frame(filtered: pd.DataFrame) -> pd.DataFrame:
    out = filtered.copy()
    out[DELETE_COLUMN] = [DELETE_LABEL] * len(out)
    return out


def delete_click_key(ids: Sequence[str]) -> str:
    """键里带上这一轮记录号的指纹：键固定的话，表格刚换内容时落在旧表上的点击会按新表的行认，删错记录。"""
    stamp = zlib.crc32("\x1f".join(str(i) for i in ids).encode("utf-8"))
    return f"{DELETE_CLICK_KEY}_{stamp:08x}"


def on_delete_click(ids: Sequence[str], key: str) -> None:
    """ids 必须是画表那一轮的记录号：表里是筛选后的行，重新读文件再按行号查会认到另一条。"""
    picked = clicked_id(ids, st.session_state.get(key))
    if picked is not None:
        forget_asked()
        st.session_state[DELETE_ASK_KEY] = [picked]


def ask_restore() -> None:
    forget_asked()
    st.session_state[RESTORE_ASK_KEY] = True


def clicked_id(ids: Sequence[str], click: Mapping | None) -> str | None:
    row = (click or {}).get("row")
    if isinstance(row, bool) or not isinstance(row, int) or not 0 <= row < len(ids):
        return None
    return str(ids[row])


def pending_delete() -> list[str]:
    """确认框要每轮重开，直到回答或关掉：它一弹出就抢走焦点，没回车的输入框会失焦提交、引出整页重跑，
    只在点击那一轮开的话，会一闪而过。
    """
    return list(st.session_state.get(DELETE_ASK_KEY) or [])


def pending_restore() -> bool:
    return bool(st.session_state.get(RESTORE_ASK_KEY))


def forget_asked() -> None:
    """回答、关掉、或者这一轮开不了确认框时都要调它，否则挂着的请求以后会自己弹出确认框。
    提新的请求之前也要调：一轮只许开一个框，同时挂着两个，streamlit 会报错。
    """
    for key in (DELETE_ASK_KEY, RESTORE_ASK_KEY):
        st.session_state.pop(key, None)


def describe_trade(row: Mapping) -> str:
    kind = str(row.get("kind") or "")
    name, symbol = (str(row.get(k) or "").strip() for k in ("name", "symbol"))
    shares, price, amount = (schema.to_number(row.get(k)) for k in ("shares", "price", "amount"))
    day = schema.parse_date(row.get("date"))
    parts = [f"{day}" if day else "", KIND_LABELS.get(kind, kind),
             f"{name}（{symbol}）" if name else symbol]
    if kind in TRADE_KINDS and shares is not None and price is not None:
        parts.append(f"{exact(shares, least=0)} 股 × {exact(price)}")
    elif kind == "adjust" and shares is not None:
        parts.append(f"{'+' if shares > 0 else ''}{exact(shares, least=0)} 股")
    elif kind == "dividend" and amount is not None:
        parts.append(f"到账 {fmt.fmt_amount(amount, decimals=2)} 元")
    return " ".join(part.replace(" ", "\u00a0") for part in parts if part)


def number_width(values: Iterable[float], shown: str) -> int | None:
    """表格只量前 9 行和最后一行来定列宽，比平均长出一倍的还不算。没量到的数更长时，截掉的是开头几位，
    看着还像个完整的数。这时返回够用的宽度；别的时候返回 None，让表格自己定，宽窗口里才会跟着变宽。
    """
    places = next((n for n in (2, 3) if f".{n}f" in shown), 0)
    spec = f"{'+' if '+' in shown else ''},.{places}f"
    lengths = [1 if pd.isna(v) else len(f"{v:{spec}}") + shown.count("%%") for v in values]
    measured, longest = lengths[:9] + lengths[9:][-1:], max(lengths, default=0)
    if longest in measured and (len(lengths) <= 5 or longest < 2 * sum(measured) / len(measured)):
        return None
    return round(longest * 8.4) + 18 if lengths else None


def number_style(table: pd.DataFrame | None, name: str, shown: str) -> dict:
    return {"format": shown, "width": None if table is None else number_width(table[name], shown)}


def price_format(prices: Iterable[float]) -> str:
    """分几次成交的均价有三位小数，只显示两位的话，乘上股数和「金额」对不上。"""
    return MONEY_FORMAT if all(pd.isna(p) or round(p, 2) == p for p in prices) else "%,.3f"


def editor_columns(ids: Sequence[str] = (), table: pd.DataFrame | None = None) -> dict:
    click_key = delete_click_key(ids)
    columns: dict = {
        DELETE_COLUMN: st.column_config.ButtonColumn(
            "", width=DELETE_WIDTH, pinned=True, type="tertiary",
            on_click=on_delete_click, args=(tuple(ids), click_key), key=click_key),
        "date": st.column_config.DateColumn(LOG_LABELS["date"], format="YYYY-MM-DD", pinned=True),
        "symbol": st.column_config.TextColumn(LOG_LABELS["symbol"], pinned=True),
        "name": st.column_config.TextColumn(LOG_LABELS["name"], pinned=True),
        "kind": st.column_config.SelectboxColumn(
            LOG_LABELS["kind"], options=list(schema.KINDS),
            format_func=lambda key: KIND_LABELS.get(key, key)),
        "source": st.column_config.SelectboxColumn(
            LOG_LABELS["source"], options=list(schema.SOURCES),
            format_func=lambda key: SOURCE_LABELS.get(key, key)),
        "reason": st.column_config.TextColumn(LOG_LABELS["reason"], width="medium"),
        "time": st.column_config.TextColumn(LOG_LABELS["time"]),
        "note": st.column_config.TextColumn(LOG_LABELS["note"]),
        "trade_id": st.column_config.TextColumn(
            LOG_LABELS["trade_id"], disabled=True,
            help="系统生成的记录编号，改删都靠它定位；"
                 "「持仓与盈亏」页的平仓明细也用它指回这里的某一笔。"),
    }
    formats = {"shares": "localized", "price": price_format(() if table is None else table["price"])}
    for name in ("shares", "price", "amount", "fee", "tax", "stop_plan"):
        # 宽度不能写成固定的数：放不下时截掉的是左边，1,234,500 会显示成 234,500，看不出少了一位。
        columns[name] = st.column_config.NumberColumn(
            LOG_LABELS[name], **number_style(table, name, formats.get(name, MONEY_FORMAT)))
    return columns


def _as_saved_text(value) -> str:
    try:
        if value is None or bool(pd.isna(value)):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


def _same_cell(column: str, shown, edited) -> bool:
    """口径要与落盘一致：编辑器交回的类型会变（日期成了字符串，空格子成了 None / NaN / 空串），文字则不去空白。"""
    if column in schema.NUM_COLUMNS:
        return schema.to_number(shown) == schema.to_number(edited)
    if column == schema.DATE_COLUMN:
        return schema.parse_date(shown) == schema.parse_date(edited)
    return _as_saved_text(shown) == _as_saved_text(edited)


def changed_rows(shown: pd.DataFrame, edited: pd.DataFrame, *,
                 skip: Sequence[str] = ()) -> pd.DataFrame:
    columns = [c for c in schema.COLUMNS if c in shown.columns and c in edited.columns]
    changed: list[int] = []
    if len(shown) == len(edited):
        left_out = {str(i) for i in skip}
        for pos in range(len(edited)):
            if str(edited["trade_id"].iat[pos]) in left_out:
                continue
            if any(not _same_cell(c, shown[c].iat[pos], edited[c].iat[pos]) for c in columns):
                changed.append(pos)
    return edited.iloc[changed].loc[:, columns].reset_index(drop=True)


def pending_changes(shown: pd.DataFrame, edited: pd.DataFrame) -> int:
    if len(shown) == len(edited) and shown.equals(edited):
        return 0
    return len(changed_rows(shown, edited))


def pending_note(edited: int) -> str:
    if not edited:
        return ""
    return f"改了 {edited:,} 行，**还没保存**——点「保存修改」才写入。"


def blocking_rows(rows: pd.DataFrame, *, today: date) -> list[str]:
    out: list[str] = []
    for row in rows.to_dict("records"):
        issues = schema.blocking_issues(schema.validate_trade(row, today=today))
        if issues:
            out.append(f"{_which_row(row)}：" + "；".join(i.message for i in issues))
    return out


def _which_row(row: Mapping) -> str:
    day, symbol = schema.parse_date(row.get("date")), row.get("symbol")
    # 按删除键清空的格子交回来是 NaN，算真值，不能写成 if part。
    seen = [str(part).strip() for part in (day, symbol) if not schema.is_blank(part)]
    return f"{row.get('trade_id')}（{' '.join(seen)}）" if seen else f"{row.get('trade_id')}"


def save_edits(edited: pd.DataFrame, *, path: str | Path, today: date) -> bool:
    keep = edited.drop(columns=[DELETE_COLUMN], errors="ignore")
    if broken := blocking_rows(keep, today=today):
        flash("error", "**没有保存**（下面这些行改坏了，保存后盈亏会悄悄算错）：\n\n"
              + "\n\n".join(f"- {line}" for line in broken))
        return False
    try:
        with store.locked(path):
            # 在锁里重新读：渲染时那份可能已经旧了，拿它整表重写会冲掉另一个标签页刚记的一笔。
            current = store.load_trades(path)
            merged = store.apply_edits(current, keep)
            changed = _changed_rows(current, merged, ())
            if not changed:
                # 没改就不能写盘：上一版备份只留一份，空写一次就把它顶掉了。
                flash("ok", "没有需要保存的改动。")
                return False
            store.save_trades(merged, path)
    except (OSError, ValueError, RuntimeError) as e:
        flash("error", f"保存失败（{type(e).__name__}: {e}），日志文件未被修改。{spent_note(e)}")
        return False
    flash("ok", f"已保存：改了 {changed:,} 行。改错了可以点「恢复上一版」换回。")
    return True


def change_stop(symbol: str, stop: float | None, *, path: str | Path, cache_dir: str | Path) -> bool:
    """还没卖完的每一笔都改按 stop 止损。stop 是现在的价位，None 和 0 都是不设止损。"""
    stop = round(stop, 2) if stop else None
    raw = bars(symbol, cache_dir)
    try:
        with store.locked(path):
            # 在锁里重新读，理由同 save_edits。
            current = store.load_trades(path)
            position = next((p for p in pnl.compute_pnl(current).positions if p.symbol == symbol and p.lots), None)
            if position is None:
                flash("error", "止损价没有改：账上已经没有这只票的持仓了，可能在别处卖出或删掉了。")
                return False
            position = stops.replan(position, stop, raw)
            merged = store.apply_edits(current, pd.DataFrame(
                [{"trade_id": lot.trade_id, "stop_plan": lot.stop_plan} for lot in position.lots]))
            changed = _changed_rows(current, merged, ())
            if changed:
                store.save_trades(merged, path)
    except (OSError, ValueError, RuntimeError) as e:
        flash("error", f"止损价没有改：保存失败（{type(e).__name__}: {e}）。{spent_note(e)}")
        return False
    flash("ok", f"{_stop_now(position, stops.check(position, raw))}改错了，到「记账」页点「恢复上一版」换回。"
          if changed else "止损价没有变。")
    return True


def _stop_now(position: pnl.Position, check: stops.StopCheck | None) -> str:
    name = holding_label(position)
    if check is None:
        return f"{name}不设止损价了，跌多少都不再提醒。"
    said = f"{name}的止损价改成 {exact(check.stop)} 了"
    if check.room is None:
        return f"{said}。"
    if check.room < 0:
        return f"{said}，它比最新价还高，按跌破算。"
    return f"{said}，最新价再跌 {check.room:.2%} 就到。"


def only_in_backup(trades: pd.DataFrame, path: str | Path) -> list[dict]:
    try:
        previous = store.load_trades(store.backup_path(path))
    except RuntimeError:
        return []
    current = {str(t) for t in trades["trade_id"]}
    return previous[~previous["trade_id"].isin(current)].to_dict("records")


def delete_plan(asked: Sequence[str], trades: pd.DataFrame, edited: tuple | None,
                path: str | Path) -> tuple[list[dict], pd.DataFrame, list[dict]] | None:
    wanted = {str(i) for i in asked}
    rows = trades[trades["trade_id"].isin(wanted)].to_dict("records")
    if len(rows) != len(wanted):
        return None
    if edited is None:
        pending = pd.DataFrame(columns=["trade_id"])
    else:
        pending = changed_rows(*edited, skip=list(wanted))
    return rows, pending, only_in_backup(trades, path)


def delete_trades(ids: Sequence[str], *, path: str | Path, today: date,
                  pending: pd.DataFrame | None = None) -> bool:
    """pending 是别的行上没保存的改动：删完表格内容变了，编辑器会换成新控件，不一起写进去就丢了。"""
    wanted = [str(i) for i in ids]
    extra = pending if pending is not None else pd.DataFrame(columns=["trade_id"])
    if broken := blocking_rows(extra, today=today):
        flash("error", "**没有删除，也没有保存**（表里下面这些行改坏了，保存后盈亏会悄悄算错；"
              "先改好或改回去）：\n\n" + "\n\n".join(f"- {line}" for line in broken))
        return False
    try:
        with store.locked(path):
            current = store.load_trades(path)
            known = {str(t) for t in current["trade_id"]}
            if not all(str(i) in known for i in [*wanted, *extra["trade_id"]]):
                flash("error", "要删除或要一起保存的记录里，有的已经不在了（可能在别处删过）。"
                               "这一次什么都没有改动。")
                return False
            merged = store.apply_edits(current, extra, delete_ids=wanted)
            changed = _changed_rows(current, merged, wanted)
            store.save_trades(merged, path)
    except (OSError, ValueError, RuntimeError) as e:
        flash("error", f"删除失败（{type(e).__name__}: {e}），记录没有被修改。{spent_note(e)}")
        return False
    done = f"已删除 {len(wanted):,} 条记录"
    if changed:
        done += f"，并保存了表里改动的 {changed:,} 行"
    flash("ok", f"{done}。删错了可以点「恢复上一版」换回。")
    return True


def _changed_rows(before: pd.DataFrame, after: pd.DataFrame, deleted: Sequence[str]) -> int:
    kept = before[~before["trade_id"].isin(list(deleted))].reset_index(drop=True)
    merged = after.reset_index(drop=True)
    if kept.shape != merged.shape:
        return len(merged)
    same = (kept == merged) | (kept.isna() & merged.isna())
    return int((~same.all(axis=1)).sum())


def filter_options(trades: pd.DataFrame, column: str) -> list[str]:
    return sorted({str(v) for v in trades[column] if str(v).strip()})


def current_filter() -> dict:
    return {
        "start": st.session_state.get(FILTER_START_KEY),
        "end": st.session_state.get(FILTER_END_KEY),
        "symbols": st.session_state.get(FILTER_SYMBOL_KEY) or (),
        "kinds": st.session_state.get(FILTER_KIND_KEY) or (),
        "sources": st.session_state.get(FILTER_SOURCE_KEY) or (),
        "reason": st.session_state.get(FILTER_REASON_KEY) or "",
    }


def filter_summary(flt: Mapping) -> str:
    parts: list[str] = []
    start, end = flt.get("start"), flt.get("end")
    if start and end:
        parts.append(f"{start} 至 {end}")
    elif start:
        parts.append(f"{start} 起")
    elif end:
        parts.append(f"截至 {end}")
    if symbols := [str(v) for v in flt.get("symbols") or ()]:
        parts.append("标的 " + "、".join(symbols))
    if kinds := list(flt.get("kinds") or ()):
        parts.append("类型 " + "、".join(KIND_LABELS.get(k, k) for k in kinds))
    if sources := list(flt.get("sources") or ()):
        parts.append("来源 " + "、".join(SOURCE_LABELS.get(v, v) for v in sources))
    if reason := str(flt.get("reason") or "").strip():
        parts.append(f"理由含「{reason}」")
    return "；".join(parts)


def clear_filters() -> None:
    # 写回空值而不是删键：删键之后控件显示什么由浏览器说了算。
    st.session_state[FILTER_START_KEY] = None
    st.session_state[FILTER_END_KEY] = None
    st.session_state[FILTER_SYMBOL_KEY] = []
    st.session_state[FILTER_KIND_KEY] = []
    st.session_state[FILTER_SOURCE_KEY] = []
    st.session_state[FILTER_REASON_KEY] = ""


EXPORT_ICON = ":material/download:"


def export_payloads(filtered: pd.DataFrame, today: date) -> list[dict]:
    out = [{"kind": "csv", "label": "导出 CSV", "key": CSV_KEY, "icon": EXPORT_ICON,
            "data": export.to_csv_bytes(filtered), "mime": export.CSV_MIME,
            "file_name": export.export_name(today, "csv"), "error": ""}]
    try:
        payload = export.to_excel_bytes(filtered)
    except RuntimeError as e:
        return out + [{"kind": "xlsx", "label": "", "key": XLSX_KEY, "icon": EXPORT_ICON,
                       "data": b"", "mime": "", "file_name": "", "error": str(e)}]
    return out + [{"kind": "xlsx", "label": "导出 Excel", "key": XLSX_KEY, "icon": EXPORT_ICON,
                   "data": payload, "mime": export.EXCEL_MIME,
                   "file_name": export.export_name(today, "xlsx"), "error": ""}]


def holding_label(position: pnl.Position) -> str:
    return f"{position.name}（{position.symbol}）" if position.name else position.symbol


def joined(labels: Sequence[str]) -> str:
    names = "、".join(labels)
    return names if names.endswith("）") else f"{names} "


def _points(ratio: float | None) -> float:
    return math.nan if ratio is None else ratio * 100


def positions_table(held: Iterable, today: date) -> pd.DataFrame:
    """held 是 stops_ui.holdings 给的。数字存成数，点表头才能按大小排；比率换成百分点。"""
    rows = [{
        SYMBOL_COLUMN: h.symbol,
        NAME_COLUMN: h.position.name or h.symbol,
        PRICE_COLUMN: h.quote.price,
        FLOAT_PNL_COLUMN: h.floating,
        GAIN_COLUMN: _points(h.gain),
        CHANGE_COLUMN: _points(h.quote.change),
        ROOM_COLUMN: _points(h.stop.room if h.stop else None),
        DAYS_COLUMN: h.position.days_held(today),
        SHARES_COLUMN: round(h.position.shares),
        UNIT_COST_COLUMN: h.position.unit_cost,
        STOP_COLUMN: exact(h.stop.stop) if h.stop else STOP_UNSET,
        PRICE_DAY_COLUMN: f"{h.quote.day}" if h.quote.day else fmt.MISSING,
    } for h in held]
    # 每天在变、拿来做决定的几列放前面，窄窗口里不用横着滚就看得到。
    table = pd.DataFrame(rows, columns=[
        SYMBOL_COLUMN, NAME_COLUMN, PRICE_COLUMN, FLOAT_PNL_COLUMN, GAIN_COLUMN, CHANGE_COLUMN, ROOM_COLUMN,
        DAYS_COLUMN, SHARES_COLUMN, UNIT_COST_COLUMN, STOP_COLUMN, PRICE_DAY_COLUMN])
    # 都是同一天的时候，标题旁边的「价格截至」已经说了。
    several_days = len(set(table[PRICE_DAY_COLUMN]) - {fmt.MISSING}) > 1
    return table if several_days else table.drop(columns=PRICE_DAY_COLUMN)


def positions_columns(table: pd.DataFrame | None = None) -> dict:
    text = st.column_config.TextColumn

    def number(name: str, shown: str, help: str | None = None):
        return st.column_config.NumberColumn(name, help=help, **number_style(table, name, shown))

    return {
        SYMBOL_COLUMN: text(SYMBOL_COLUMN, width=66),
        NAME_COLUMN: text(NAME_COLUMN),
        PRICE_COLUMN: number(PRICE_COLUMN, MONEY_FORMAT, "最近一个有成交的交易日的收盘价。还没有行情的显示 —。"),
        FLOAT_PNL_COLUMN: number(FLOAT_PNL_COLUMN, MONEY_FORMAT,
                                 "最新价 × 股数，减去买入花的钱（含佣金和税）。没有最新价时显示 —，不按 0 算。"),
        GAIN_COLUMN: number(GAIN_COLUMN, "%+.2f%%", "浮动盈亏占成本的百分之几。"),
        CHANGE_COLUMN: number(CHANGE_COLUMN, "%+.2f%%",
                              "最新价那天比前一个交易日涨跌多少。按复权价算，除权那天不会显示成大跌。"),
        ROOM_COLUMN: number(ROOM_COLUMN, "%.2f%%",
                            "最新价再跌百分之几就到计划止损价，负数是已经跌破。"
                            "没填止损价、或者买入之后还没有收盘价的显示 —。"),
        DAYS_COLUMN: number(DAYS_COLUMN, "%,d",
                            "从还没卖完的最早一笔算起，和「平均持仓天数」同一种算法，数的是自然日。"),
        SHARES_COLUMN: number(SHARES_COLUMN, "localized"),
        UNIT_COST_COLUMN: number(UNIT_COST_COLUMN, MONEY_FORMAT, "每股花了多少钱，含佣金和税。"),
        PRICE_DAY_COLUMN: text(PRICE_DAY_COLUMN, width=fmt.DATE_WIDTH,
                               help="「最新价」是哪天的收盘价。停牌的股票停在停牌前最后一天。"),
    }


SUMMARY_MONEY = (("total_realized", "已实现总收益"), ("realized_pnl", "平仓盈亏"),
                 ("dividends", "分红到账"))
SUMMARY_STATS = (("n_trades", "平仓笔数"), ("win_rate", "胜率"),
                 ("profit_factor", "盈亏比"), ("avg_holding_days", "平均持仓天数"))


FEW_CLOSED = "笔数太少"


def win_text(summary: Mapping) -> str:
    if analytics.too_few_closed(summary):
        wins, losses = analytics.wins_and_losses(summary)
        return f"{wins} 胜 {losses} 负"
    return fmt.fmt_metric("win_rate", summary.get("win_rate"))


def source_win_note(summary: Mapping) -> str:
    return win_text(summary) if analytics.too_few_closed(summary) else f"胜率 {win_text(summary)}"


def _stat_text(key: str, summary: Mapping) -> str:
    if key == "win_rate":
        return win_text(summary)
    if key == "profit_factor" and analytics.too_few_closed(summary):
        return FEW_CLOSED
    return fmt.fmt_metric(key, summary.get(key))


def summary_metrics(summary: Mapping) -> list[tuple[str, str, str | None]]:
    closed = int(summary.get("n_trades") or 0)
    dividends = float(summary.get("dividends") or 0.0)
    available = {
        "realized_pnl": closed > 0,
        "dividends": dividends != 0.0,
        "total_realized": closed > 0 or dividends != 0.0,
    }
    out: list[tuple[str, str, str | None]] = []
    for key, label in SUMMARY_MONEY:
        value = summary.get(key)
        if not available[key]:
            out.append((label, fmt.MISSING, None))
            continue
        out.append((label, fmt.fmt_amount(value, decimals=2), fmt.signed_color(value)))
    for key, label in SUMMARY_STATS:
        out.append((label, f"{closed:,}" if key == "n_trades" else _stat_text(key, summary), None))
    return out


def weight_steps(slices: Sequence[Mapping], ramp: int) -> list[int | None]:
    return [i if not block.get("others") and i < ramp else None for i, block in enumerate(slices)]


def dashboard_metrics(summary: Mapping, positions: Iterable, prices: Mapping[str, float]
                      ) -> tuple[list[tuple[str, str, str | None]], int]:
    market = floating = 0.0
    priced = unpriced = 0
    for position in positions:
        if position.shares <= 0:
            continue  # pnl 为了挂告警会留一行 0 股的持仓
        price = prices.get(position.symbol)
        if price is not None and math.isfinite(price) and price > 0:
            priced += 1
            market += price * position.shares
            floating += price * position.shares - position.cost
        else:
            unpriced += 1

    closed = int(summary.get("n_trades") or 0)
    dividends = float(summary.get("dividends") or 0.0)
    realized_known = closed > 0 or dividends != 0.0
    realized = float(summary.get("total_realized") or 0.0)
    # 没有任何持仓时浮动就是 0，算已知；有持仓但都没有市价才是算不出来。
    floating_known = priced > 0 or unpriced == 0
    total_known = floating_known and (priced > 0 or realized_known)
    total = realized + floating

    def money(value: float, known: bool, *, directional: bool = True
              ) -> tuple[str, str | None]:
        if not known:
            return fmt.MISSING, None
        return (fmt.fmt_amount(value, decimals=2),
                fmt.signed_color(value) if directional else None)

    out: list[tuple[str, str, str | None]] = []
    for label, (text, color) in (
            ("已实现总收益（含分红）", money(realized, realized_known)),
            ("当前持仓市值", money(market, priced > 0, directional=False)),
            ("浮动盈亏", money(floating, priced > 0)),
            ("总盈亏（已实现+浮动）", money(total, total_known))):
        out.append((label, text, color))
    for key, label in (("win_rate", "胜率"), ("profit_factor", "盈亏比")):
        out.append((label, _stat_text(key, summary), None))
    return out, unpriced


BY_SOURCE_COLUMN = "来源"


def by_source_table(by_source: Mapping[str, Mapping]) -> pd.DataFrame:
    rows = []
    for source, summary in by_source.items():
        row = {BY_SOURCE_COLUMN: SOURCE_LABELS.get(source, source or fmt.MISSING)}
        for label, text, _color in summary_metrics(summary):
            row[label] = text
        rows.append(row)
    columns = [BY_SOURCE_COLUMN] + [label for _k, label in SUMMARY_MONEY + SUMMARY_STATS]
    return pd.DataFrame(rows, columns=columns)


def by_source_columns() -> dict:
    labels = [label for _key, label in SUMMARY_MONEY + SUMMARY_STATS]
    return {BY_SOURCE_COLUMN: st.column_config.TextColumn(BY_SOURCE_COLUMN,
                                                          width="small"),
            **{label: st.column_config.TextColumn(label, alignment="right")
               for label in labels}}


MATCH_COLUMNS = ("卖出日", "代码", "名称", "股数", "成本", "卖出净额", "盈亏",
                 "持仓天数", "建仓来源", "买入日", "买入记录号", "卖出记录号")


def matches_table(matches: Iterable) -> pd.DataFrame:
    rows = [{
        "卖出日": f"{m.sell_date}", "代码": m.symbol, "名称": m.name or fmt.MISSING,
        "股数": round(m.shares), "成本": m.cost, "卖出净额": m.proceeds, "盈亏": m.pnl,
        "持仓天数": m.holding_days,
        "建仓来源": SOURCE_LABELS.get(m.buy_source, m.buy_source or fmt.MISSING),
        "买入日": f"{m.buy_date}", "买入记录号": m.buy_trade_id,
        "卖出记录号": m.sell_trade_id,
    } for m in matches]
    return pd.DataFrame(rows, columns=list(MATCH_COLUMNS))


def matches_columns(table: pd.DataFrame | None = None) -> dict:
    columns = {name: st.column_config.TextColumn(name, width="small")
               for name in ("代码", "名称", "买入记录号", "卖出记录号")}
    for name in ("卖出日", "买入日"):
        columns[name] = st.column_config.TextColumn(name, width=fmt.DATE_WIDTH)
    for name, shown in (("股数", "localized"), ("成本", MONEY_FORMAT), ("卖出净额", MONEY_FORMAT),
                        ("盈亏", MONEY_FORMAT), ("持仓天数", "%,d")):
        columns[name] = st.column_config.NumberColumn(name, alignment="right", **number_style(table, name, shown))
    return columns
