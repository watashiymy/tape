from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from functools import lru_cache
from pathlib import Path

import pandas as pd
import streamlit as st

import guide
import journal_ui
import theme
import ui
from quant import market
from quant.config import Costs
from quant.journal import importer, schema
from quant.market import session

# 上传框和折叠区的 key 都带着这个数：导入成功加一，两个都成了新的，文件清掉、折叠区合上。
ROUND_KEY = "journal_import_round"
JUST_KEY = "journal_import_just"
REFUSED_KEY = "journal_import_refused"
SOURCE_KEY = "journal_import_source"
SUBMIT_KEY = "journal_import_submit"

# 不用「自主决策」：文件里看不出是照信号做的还是自己决定的，记成它就混进来源对比里了。
DEFAULT_SOURCE = "other"

STATUS_COLUMN = "状态"
STATUS_LABELS = {importer.NEW: "会导入", importer.EXISTS: "已经有了"}
SHOWN = ("date", "symbol", "name", "kind", "shares", "price", "amount", "fee", "tax")
LISTED = 6
MAX_MB = 10

# 折叠区一收，浏览器会让历史记录留在屏幕上原来的位置，多半正好在窗口下沿以外。
LAND_ON_LOG = ('<script>{const title = document.querySelector(".qd-section"); if (title) {'
               'title.style.scrollMarginTop = "5rem"; title.scrollIntoView();}}</script>')


def box_key() -> str:
    return f"journal_box_import_{st.session_state.get(ROUND_KEY, 0)}"


def file_key() -> str:
    return f"journal_import_file_{st.session_state.get(ROUND_KEY, 0)}"


def section(trades: pd.DataFrame, costs: Costs, names: Mapping[str, str], today: date) -> list[dict]:
    """点了「导入」时交回要写的记录，由页面在整页画完之后再写。"""
    refused = st.session_state.pop(REFUSED_KEY, "")
    with st.expander(guide.JOURNAL_IMPORT_TITLE, key=box_key()):
        uploaded = st.file_uploader(guide.JOURNAL_IMPORT_PICK, key=file_key(), max_upload_size=MAX_MB,
                                    help=guide.JOURNAL_IMPORT_HELP)
        if uploaded is None:
            return []
        try:
            table = importer.read_table(uploaded.getvalue())
        except importer.ImportFileError as e:
            st.error(str(e))
            return []
        if table.missing:
            table = _completed(table, uploaded.file_id, today)
        if table.missing:
            return []
        found = importer.preview(table, trades, costs=costs, names=names, today=today,
                                 price_range=_price_ranges(ui.CACHE_DIR))
        records = _preview(found)
        if refused:
            st.error(refused)
        return records


def _completed(table: importer.Table, file_id: str, today: date) -> importer.Table:
    missing, dates = table.missing, table.date_like
    undated = importer.DATE in missing and not dates
    if undated:
        missing.remove(importer.DATE)
    if missing:
        table = _pointed_out(table, missing, dates, file_id)
    if undated:
        st.write(guide.JOURNAL_IMPORT_NO_DATE)
        day = st.columns(3)[0].date_input(
            importer.FIELD_NAMES[importer.DATE], value=_last_session(today), max_value=today,
            min_value=journal_ui.EARLIEST_DAY, key=f"journal_import_day_{file_id}", format="YYYY-MM-DD",
            help=guide.JOURNAL_IMPORT_NO_DATE_HELP)
        table = replace(table, day=day)
    return table


def _pointed_out(table: importer.Table, missing: Sequence[str], dates: Sequence[int],
                 file_id: str) -> importer.Table:
    st.write(guide.JOURNAL_IMPORT_MISSING.format(
        names="、".join(f"「{importer.FIELD_NAMES[field]}」" for field in missing)))
    taken = {i for field, columns in table.columns.items() if field in importer.REQUIRED for i in columns}
    options = [i for i, title in enumerate(table.header) if title and i not in taken]
    picked = {}
    for column, field in zip(st.columns(max(3, len(missing))), missing):
        at = column.selectbox(importer.FIELD_NAMES[field], dates if field == importer.DATE else options,
                              index=None, format_func=lambda i: table.header[i],
                              key=f"journal_import_{field}_{file_id}",
                              placeholder=guide.JOURNAL_IMPORT_CHOOSE)
        if at is not None:
            picked[field] = at
    return table.pointing(picked)


def _last_session(today: date) -> date:
    """最近一个开过盘的日子：周末或第二天一早才来导的，默认成今天就记错了。"""
    day = session.last_closed_day(market.now(), ui.market_store().load_calendar(), session.OPEN)
    return min(day or today, today)


def _preview(found: importer.Preview) -> list[dict]:
    st.html(theme.notice(summary(found), help=guide.JOURNAL_IMPORT_FOUND_HELP, plain=True))
    if broken := broken_rows(found.broken):
        st.html(theme.record_lines(broken))
    if careful := careful_rows(found.lines):
        st.write(guide.JOURNAL_IMPORT_CAREFUL)
        st.html(theme.record_lines(careful))
    if found.lines:
        table = preview_table(found.lines)
        ui.data_table(table, preview_columns(table), "")
    if not (fresh := found.fresh):
        return []
    if found.estimated:
        st.html(theme.notice(guide.JOURNAL_IMPORT_ESTIMATED.format(names="和".join(found.estimated))))
    _, rest = st.columns([26, 25], vertical_alignment="bottom")
    source_column, action = rest.columns(2, vertical_alignment="bottom")
    source = source_column.selectbox(
        journal_ui.LOG_LABELS["source"], list(schema.SOURCES), format_func=journal_ui.SOURCE_LABELS.get,
        index=list(schema.SOURCES).index(DEFAULT_SOURCE), key=SOURCE_KEY,
        help=guide.JOURNAL_IMPORT_SOURCE_HELP)
    with action.container(horizontal=True, horizontal_alignment="right"):
        clicked = st.button(guide.JOURNAL_IMPORT_DO.format(n=len(fresh)), key=SUBMIT_KEY, type="primary",
                            icon=":material/playlist_add:")
    return [{**record, "source": source} for record in fresh] if clicked else []


def summary(found: importer.Preview) -> str:
    fresh, booked = len(found.fresh), len(found.lines) - len(found.fresh)
    parts = [guide.JOURNAL_IMPORT_FRESH.format(n=fresh) if fresh else guide.JOURNAL_IMPORT_NOTHING]
    if booked:
        parts.append(guide.JOURNAL_IMPORT_BOOKED.format(n=booked))
    if found.broken:
        parts.append(guide.JOURNAL_IMPORT_BROKEN.format(n=len(found.broken)))
    said = "，".join(parts) + "。"
    if found.skipped:
        counts = sorted(found.skipped.items(), key=lambda item: -item[1])
        said += guide.JOURNAL_IMPORT_SKIPPED.format(
            n=sum(found.skipped.values()), what="、".join(f"{what} {n}" for what, n in counts))
    return said


def broken_rows(broken: Sequence[tuple[int, str]]) -> list[str]:
    rows: dict[str, list[int]] = {}
    for number, why in broken:
        rows.setdefault(why, []).append(number)
    return brief([guide.JOURNAL_IMPORT_ROW.format(
        rows="、".join(map(str, numbers[:LISTED])) + (f" 等 {len(numbers)}" if len(numbers) > LISTED else ""),
        why=why) for why, numbers in rows.items()])


def careful_rows(lines: Sequence[importer.Line]) -> list[str]:
    said = {f"{journal_ui.describe_trade({k: line.record[k] for k in ('date', 'kind', 'name', 'symbol')})}"
            f"：{line.note}": None for line in lines if line.note}
    return brief(list(said))


def brief(lines: Sequence[str], keep: int = LISTED) -> list[str]:
    if len(lines) <= keep + 1:
        return list(lines)
    return [*lines[:keep], guide.JOURNAL_IMPORT_MORE.format(n=len(lines) - keep)]


def preview_table(lines: Sequence[importer.Line]) -> pd.DataFrame:
    rows = []
    for line in lines:
        shown = {**line.record, "date": f"{line.record['date']}",
                 "kind": journal_ui.KIND_LABELS[line.record["kind"]]}
        rows.append({STATUS_COLUMN: STATUS_LABELS[line.status],
                     **{journal_ui.LOG_LABELS[column]: shown[column] for column in SHOWN}})
    return pd.DataFrame(rows)


def preview_columns(table: pd.DataFrame) -> dict:
    labels, money = journal_ui.LOG_LABELS, journal_ui.MONEY_FORMAT
    columns = {labels[name]: st.column_config.NumberColumn(
                   labels[name], **journal_ui.number_style(table, labels[name], shown))
               for name, shown in (("shares", "localized"), ("price", journal_ui.price_format(table[labels["price"]])),
                                   ("amount", money), ("fee", money), ("tax", money))}
    return {labels["date"]: st.column_config.TextColumn(labels["date"], width=95), **columns}


def _price_ranges(cache_dir: str | Path) -> Callable[[str, date], tuple[float, float] | None]:
    @lru_cache(maxsize=None)
    def by_day(symbol: str) -> dict:
        df = journal_ui.bars(symbol, cache_dir)
        if df is None or not {"low", "high"} <= set(df.columns):
            return {}
        return dict(zip(df.index.date, zip(df["low"].astype(float), df["high"].astype(float))))

    return lambda symbol, day: by_day(symbol).get(day)


def save(records: Sequence[Mapping], *, path: str | Path, unsaved: int) -> None:
    if unsaved:
        # 导入之后表格只列新的那些，没保存的改动会跟着没了，也不报错。
        st.session_state[REFUSED_KEY] = guide.JOURNAL_IMPORT_UNSAVED.format(n=unsaved)
        return
    try:
        ids = importer.write(records, path)
    except (OSError, ValueError, RuntimeError) as e:
        st.session_state[REFUSED_KEY] = (f"导入失败（{type(e).__name__}: {e}），记录未被修改。"
                                         f"{journal_ui.spent_note(e)}")
        return
    if not ids:
        journal_ui.flash("ok", guide.JOURNAL_IMPORT_ALREADY)
        return
    st.session_state[ROUND_KEY] = st.session_state.get(ROUND_KEY, 0) + 1
    st.session_state[JUST_KEY] = {"ids": frozenset(ids), "shown": False}
    journal_ui.flash("ok", guide.JOURNAL_IMPORT_DONE.format(n=len(ids)))


def settle() -> bool:
    """这一轮是不是刚导入完。要在 apply_pending_clear 和筛选控件之前调。"""
    just = st.session_state.get(JUST_KEY)
    if just is None:
        return False
    if not just["shown"]:
        journal_ui.clear_filters()
        st.session_state[JUST_KEY] = {**just, "shown": True}
        return True
    recorded = journal_ui.CLEAR_KEY in st.session_state
    # 上一轮没画「清除筛选」，多半是去过别的页：别的筛选条件都没了，这一条也不留。
    left = journal_ui.FILTER_CLEAR_KEY not in st.session_state
    if recorded or left:
        forget()
    return False


def forget() -> None:
    st.session_state.pop(JUST_KEY, None)


def just_imported(trades: pd.DataFrame) -> pd.Series:
    ids = (st.session_state.get(JUST_KEY) or {}).get("ids", ())
    return trades["trade_id"].isin(ids)
