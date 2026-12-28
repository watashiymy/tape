from __future__ import annotations

from collections.abc import Callable
from datetime import date

import streamlit as st

import guide
import import_ui
import journal_ui
import pool
import theme
import ui
from quant.config import load_settings
from quant.journal import export, pnl, schema, store
from quant.report import fmt

CONFIG_ERRORS = pool.CONFIG_ERRORS

# 折叠区都要带 key：不带的按位置认，页面顶上一冒出报错，它们就会被当成新的、自己合上。
BOX_MORE_KEY = "journal_box_more"
BOX_OTHER_KEY = "journal_box_other"
BOX_FILTER_KEY = "journal_box_filter"

RESTORE_LISTED = 12


def page_journal_entry() -> None:
    ui.page_head("记账")
    journal_ui.show_flash()
    landing = import_ui.settle()
    journal_ui.apply_pending_clear()
    deleting, restoring = journal_ui.pending_delete(), journal_ui.pending_restore()
    try:
        trades = store.load_trades(ui.JOURNAL_PATH)
    except RuntimeError as e:
        st.error(str(e))
        journal_ui.forget_asked()
        return

    if looked_up := journal_ui.take_link(st.query_params, trades):
        import_ui.forget()
        st.toast(guide.JOURNAL_LOOKED_UP.format(symbol=looked_up))
    report = pnl.compute_pnl(trades)
    with st.container(border=True):
        entry, acted = _entry_section(report)
    importing: list[dict] = []
    if entry is not None:
        acted = _other_records(*entry) or acted
        importing = import_ui.section(trades, *entry)
    saved, edited = _log_section(trades)
    if importing:
        import_ui.save(importing, path=ui.JOURNAL_PATH,
                       unsaved=journal_ui.pending_changes(*edited) if edited else 0)
    if acted or saved or importing:
        # 等整页画完再重跑：按下按钮当场就 st.rerun() 的话，streamlit 1.61 会把下面还没画的控件当成已移除，
        # 筛选条件和表里没保存的改动都会丢。
        st.rerun()
    if deleting:
        _confirm_delete(deleting, trades, edited)
    elif restoring:
        _confirm_restore(trades, edited)
    if landing:
        st.html(import_ui.LAND_ON_LOG, unsafe_allow_javascript=True)


def _prefill_note(done: journal_ui.Prefilled, today: date) -> str:
    if done.why == journal_ui.MISSED_BUY:
        return guide.JOURNAL_PREFILLED_MISSED
    if done.why == journal_ui.FROM_STOP:
        return guide.JOURNAL_PREFILLED_STOP + _prefilled_shares(done) + guide.JOURNAL_PREFILL_FIX
    text = guide.JOURNAL_PREFILLED.format(
        source=journal_ui.SOURCE_LABELS.get(done.source, done.source), day=done.signal_day or "日期不详")
    dated = done.fill_day is not None and done.fill_day <= today
    if dated:
        text += guide.JOURNAL_PREFILL_DATE
    elif done.fill_day is not None:
        text += guide.JOURNAL_PREFILL_DATE_EARLY.format(day=done.fill_day)
    else:
        text += guide.JOURNAL_PREFILL_DATE_UNKNOWN
    text += _prefilled_shares(done)
    return text + (guide.JOURNAL_PREFILL_FIX if dated or done.shares is not None else "")


def _prefilled_shares(done: journal_ui.Prefilled) -> str:
    if done.shares is not None:
        return guide.JOURNAL_PREFILL_SHARES.format(shares=journal_ui.exact(done.shares, least=0))
    return guide.JOURNAL_PREFILL_NO_HOLDING if done.kind == "sell" else ""


def _four_fields() -> list:
    """一行四格，左右各两格，竖线与下一行“一长两短”的对得齐。

    1024 宽的窗口里，日期那格要到 145 像素才显示得全；右边两格要窄于 120 像素，
    再宽一点，数字框就会带上加减按钮，把数字挤掉。
    """
    left, right = _halves()
    return [*left.columns([5, 8], vertical_alignment="bottom"), *right.columns(2, vertical_alignment="bottom")]


def _halves() -> list:
    return st.columns([26, 25], vertical_alignment="bottom")


def _entry_section(report: pnl.PnlReport) -> tuple[tuple | None, bool]:
    st.html(theme.task_head("记一笔"))
    today = date.today()
    journal_ui.apply_prefill(report.positions, ui.market_store().load_calendar, today)
    if done := journal_ui.prefilled():
        st.caption(_prefill_note(done, today))
    try:
        costs = load_settings(ui.CONFIG_PATH).costs
    except CONFIG_ERRORS as e:
        st.error(f"读不到成本模型 `{ui.CONFIG_PATH}`（{type(e).__name__}: {e}）。"
                 "费用没法自动算，本页**暂不提供录入**（避免把 0 元费用写进日志）；"
                 "下面的历史记录与导出不依赖它，照常可用。")
        return None, False

    names = ui.symbol_names()
    st.session_state.setdefault(journal_ui.KIND_KEY, TRADE_OPTIONS[0])
    kind = st.segmented_control("方向", TRADE_OPTIONS, format_func=journal_ui.KIND_LABELS.get,
                                key=journal_ui.KIND_KEY, required=True,
                                label_visibility="collapsed")
    head = _four_fields()
    symbol = str(head[0].text_input("代码", key=journal_ui.SYMBOL_KEY, placeholder="600519",
                                    help=guide.JOURNAL_SYMBOL_HELP) or "").strip()
    # 默认值也要跟着空：默认值是今天的话，预填时特意留空的日期下一轮会自己变成今天。
    blank = st.session_state.get(journal_ui.DATE_KEY, today) is None
    day = head[1].date_input("成交日期", value=None if blank else today, max_value=today,
                             min_value=journal_ui.EARLIEST_DAY,
                             key=journal_ui.DATE_KEY, format="YYYY-MM-DD")
    shares = head[2].number_input("股数", value=None, min_value=0.0, step=100.0,
                                  key=journal_ui.SHARES_KEY, placeholder="1000")
    price = head[3].number_input("成交价", value=None, min_value=0.0, step=0.01,
                                 format="%.3f", key=journal_ui.PRICE_KEY,
                                 placeholder="71.500")

    name = journal_ui.hinted_name(symbol, names)
    span = journal_ui.price_range(symbol, day, ui.CACHE_DIR)
    journal_ui.sync_auto_costs(kind=kind, day=day, shares=shares, price=price,
                               costs=costs)

    why, rest = _halves()
    reason = why.text_input("理由", key=journal_ui.REASON_KEY,
                            placeholder="例如：20日线金叉且放量 1.8 倍")
    source_col, stop_col = rest.columns(2, vertical_alignment="bottom")
    source = source_col.selectbox("来源", list(schema.SOURCES),
                                  format_func=journal_ui.SOURCE_LABELS.get,
                                  index=list(schema.SOURCES).index(
                                      journal_ui.DEFAULT_SOURCE),
                                  key=journal_ui.SOURCE_KEY, help=guide.JOURNAL_SOURCE_HELP)
    stop_plan = stop_col.number_input("计划止损价", value=None, min_value=0.0, step=0.01,
                                      format="%.3f", key=journal_ui.STOP_KEY,
                                      help=guide.JOURNAL_STOP_HELP)
    with st.expander(guide.JOURNAL_MORE, type="compact", key=BOX_MORE_KEY):
        more = _four_fields()
        fee = more[0].number_input("佣金", min_value=0.0, step=0.01, format="%.2f",
                                   key=journal_ui.FEE_KEY,
                                   help="默认按系统的成本模型算（与回测同口径），"
                                        "改成券商实际值即可。")
        tax = more[1].number_input("印花税", min_value=0.0, step=0.01, format="%.2f",
                                   key=journal_ui.TAX_KEY,
                                   help="A 股只在卖出时收，按**成交日**的税率算。")
        trade_time = more[2].text_input("成交时刻", key=journal_ui.TIME_KEY,
                                        placeholder="14:35")
        note = more[3].text_input("备注", key=journal_ui.NOTE_KEY)

    # 顶端对齐：核对那两行要填完最后一格才出现，底端对齐的话会把按钮顶下去。
    check, action = st.columns([3, 1], vertical_alignment="top")
    meta = theme.task_meta(
        _entry_hint(symbol, name, day, span), guide.JOURNAL_CHECK_KEY,
        journal_ui.entry_summary(kind=kind, day=day, shares=shares, price=price,
                                 fee=fee, tax=tax, costs=costs))
    if meta:
        check.html(meta)
    with action.container(horizontal=True, horizontal_alignment="right"):
        clicked = st.button("记这一笔", key=journal_ui.SUBMIT_KEY, type="primary",
                            icon=":material/add:")
    if clicked:
        journal_ui.submit(
            dict(date=day, time=trade_time, symbol=symbol, name=name, kind=kind,
                 shares=shares, price=price, fee=fee, tax=tax, source=source,
                 stop_plan=stop_plan, reason=reason, note=note),
            path=ui.JOURNAL_PATH, costs=costs, names=names, price_range_=span,
            position_shares=journal_ui.held_shares(report.positions, symbol), today=today)
    return (costs, names, today), clicked


TRADE_OPTIONS = list(journal_ui.TRADE_KINDS)


def _entry_hint(symbol: str, name: str, day, span) -> str:
    if not symbol:
        return ""
    parts = [symbol, name or "查不到名称（可能是新股或退市股，照常记录即可）"]
    if day is None:
        parts.append("填了成交日期才能核对价格区间")
    elif span is None:
        parts.append(f"本地还没有 {day} 的行情数据，无法核对价格区间")
    else:
        parts.append(f"{day} 区间 [{span[0]:.2f}, {span[1]:.2f}]")
    return " · ".join(parts)


def _other_records(costs, names, today: date) -> bool:
    with st.expander("其他记录：送股/转增/拆股、现金分红", expanded=False, key=BOX_OTHER_KEY):
        st.session_state.setdefault(journal_ui.OTHER_KIND_KEY, OTHER_OPTIONS[0])
        kind = st.segmented_control("记录类型", OTHER_OPTIONS,
                                    format_func=journal_ui.KIND_LABELS.get,
                                    key=journal_ui.OTHER_KIND_KEY, required=True,
                                    label_visibility="collapsed")
        cols = _four_fields()
        symbol = str(cols[0].text_input("代码", key=journal_ui.OTHER_SYMBOL_KEY,
                                        placeholder="600519") or "").strip()
        day = cols[1].date_input("日期", value=today, max_value=today,
                                 min_value=journal_ui.EARLIEST_DAY,
                                 key=journal_ui.OTHER_DATE_KEY, format="YYYY-MM-DD")
        shares = cols[2].number_input("股数变化", value=None,
                                      step=100.0, key=journal_ui.OTHER_SHARES_KEY,
                                      disabled=kind != "adjust",
                                      placeholder=guide.JOURNAL_ADJUST_PLACEHOLDER,
                                      help=guide.JOURNAL_ADJUST_HELP)
        amount = cols[3].number_input("到账金额", value=None, min_value=0.0,
                                      step=0.01, format="%.2f",
                                      key=journal_ui.OTHER_AMOUNT_KEY,
                                      disabled=kind != "dividend",
                                      help=guide.JOURNAL_DIVIDEND_HELP)
        why, rest = _halves()
        reason = why.text_input("理由/说明", key=journal_ui.OTHER_REASON_KEY,
                                placeholder="例如：10送1 / 2025年度分红")
        source_col, action = rest.columns(2, vertical_alignment="bottom")
        source = source_col.selectbox("来源", list(schema.SOURCES),
                                      format_func=journal_ui.SOURCE_LABELS.get,
                                      index=list(schema.SOURCES).index(
                                          journal_ui.DEFAULT_SOURCE),
                                      key=journal_ui.OTHER_SOURCE_KEY,
                                      help=guide.JOURNAL_OTHER_SOURCE_HELP)
        with action.container(horizontal=True, horizontal_alignment="right"):
            clicked = st.button("记这一条", key=journal_ui.OTHER_SUBMIT_KEY,
                                icon=":material/add:")
        if clicked:
            journal_ui.submit(
                dict(date=day, symbol=symbol, kind=kind,
                     shares=shares if kind == "adjust" else None,
                     amount=amount if kind == "dividend" else None,
                     source=source, reason=reason),
                path=ui.JOURNAL_PATH, costs=costs, names=names, today=today)
    return clicked


OTHER_OPTIONS = list(journal_ui.OTHER_KINDS)


def _log_section(trades) -> tuple[bool, tuple | None]:
    if not len(trades):
        st.html(theme.section(guide.JOURNAL_LOG_TITLE, note=guide.JOURNAL_LOG_COUNT.format(n=0)))
        st.write(guide.JOURNAL_EMPTY)
        with st.container(horizontal=True, horizontal_alignment="right"):
            _restore_button()
        return False, None
    st.html(theme.section(guide.JOURNAL_LOG_TITLE, note=guide.JOURNAL_LOG_COUNT.format(n=len(trades)),
                          help=guide.TABLE_HINTS["journal"]))
    with st.expander(guide.JOURNAL_FILTER, type="compact", key=BOX_FILTER_KEY):
        _filters(trades)
        ui.toolbar_room()
    conditions = journal_ui.current_filter()
    filtered = export.filter_trades(trades, **conditions)
    summary = journal_ui.filter_summary(conditions)
    just = import_ui.just_imported(trades)
    if just.any() and not just.all():
        filtered = filtered[import_ui.just_imported(filtered)].reset_index(drop=True)
        summary = "；".join(part for part in (guide.JOURNAL_IMPORT_FILTER, summary) if part)
    if summary:
        note, clear = st.columns([5, 1], vertical_alignment="center")
        note.caption(guide.JOURNAL_FILTERED.format(shown=len(filtered), total=len(trades),
                                                   summary=summary))
        with clear.container(horizontal=True, horizontal_alignment="right"):
            st.button(guide.JOURNAL_FILTER_CLEAR, key=journal_ui.FILTER_CLEAR_KEY,
                      type="tertiary", icon=":material/filter_alt_off:",
                      on_click=_clear_filters)
    edited = None
    if not len(filtered):
        st.write(guide.JOURNAL_FILTER_NONE)
    else:
        if summary:
            ui.toolbar_room()
        edited = _editor(filtered)
    return _log_actions(filtered, edited), edited


def _clear_filters() -> None:
    journal_ui.clear_filters()
    import_ui.forget()


def _filters(trades) -> None:
    cols = [*st.columns(3, vertical_alignment="bottom"), *st.columns(3, vertical_alignment="bottom")]
    cols[0].date_input("起（含）", value=None, min_value=journal_ui.EARLIEST_DAY,
                       key=journal_ui.FILTER_START_KEY, format="YYYY-MM-DD")
    cols[1].date_input("止（含）", value=None, min_value=journal_ui.EARLIEST_DAY,
                       key=journal_ui.FILTER_END_KEY, format="YYYY-MM-DD")
    cols[2].multiselect("标的", journal_ui.filter_options(trades, "symbol"),
                        key=journal_ui.FILTER_SYMBOL_KEY, placeholder="不限")
    cols[3].multiselect("类型", list(schema.KINDS), key=journal_ui.FILTER_KIND_KEY,
                        format_func=journal_ui.KIND_LABELS.get, placeholder="不限")
    cols[4].multiselect("来源", list(schema.SOURCES), key=journal_ui.FILTER_SOURCE_KEY,
                        format_func=journal_ui.SOURCE_LABELS.get, placeholder="不限")
    cols[5].text_input("理由关键词", key=journal_ui.FILTER_REASON_KEY,
                       placeholder="例如 金叉")


def _editor(filtered):
    shown = journal_ui.editor_frame(filtered)
    # 不能给 key：带 key 时改动按行号记，换成行数相同的另一批筛选结果，没保存的改动会落到别的交易上。
    edited = st.data_editor(shown, column_config=journal_ui.editor_columns(
                                [str(t) for t in shown["trade_id"]], shown),
                            column_order=journal_ui.EDITOR_ORDER,
                            num_rows="fixed", hide_index=True, width="stretch",
                            disabled=["trade_id"], placeholder=fmt.MISSING)
    return shown, edited


def _log_actions(filtered, edited) -> bool:
    pending = ""
    if edited is not None:
        pending = journal_ui.pending_note(journal_ui.pending_changes(*edited))
    clicked = False
    with st.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center"):
        _restore_button()
        _exports(filtered)
        if edited is not None:
            clicked = st.button("保存修改", key=journal_ui.SAVE_KEY, icon=":material/save:",
                                type="primary" if pending else "secondary",
                                help=guide.JOURNAL_EDIT_HINT)
    # 这句要放在按钮行下面：它改了第一格才冒出来，放在上面会把整行按钮顶下去，
    # 奔着“保存修改”去的点击会落到“恢复上一版”上。
    if pending:
        with st.container(horizontal=True, horizontal_alignment="right"):
            st.caption(pending, width="content")
    if clicked:
        journal_ui.save_edits(edited[1], path=ui.JOURNAL_PATH, today=date.today())
    return clicked


def _confirm_delete(asked: list[str], trades, edited) -> None:
    plan = journal_ui.delete_plan(asked, trades, edited, ui.JOURNAL_PATH)
    if plan is None:
        journal_ui.forget_asked()
        st.toast(guide.JOURNAL_DELETE_GONE)
        return
    _delete_dialog(*plan)


@st.dialog(guide.JOURNAL_DELETE_TITLE, on_dismiss=journal_ui.forget_asked)
def _delete_dialog(rows: list[dict], pending, fading: list[dict]) -> None:
    st.write(guide.JOURNAL_DELETE_ASK)
    st.html(theme.record_lines([journal_ui.describe_trade(row) for row in rows]))
    if len(pending):
        st.write(guide.JOURNAL_DELETE_ALSO_SAVES.format(n=len(pending)))
    if fading:
        st.write(guide.JOURNAL_DELETE_FADING.format(n=len(fading)))
        st.html(theme.record_lines([journal_ui.describe_trade(row) for row in fading]))
    st.caption(guide.JOURNAL_DELETE_UNDO)
    _answer(journal_ui.DELETE_CANCEL_KEY, journal_ui.DELETE_OK_KEY, guide.JOURNAL_DELETE_OK, ":material/delete:",
            lambda: journal_ui.delete_trades([row["trade_id"] for row in rows], path=ui.JOURNAL_PATH,
                                             today=date.today(), pending=pending))


def _answer(cancel_key: str, ok_key: str, label: str, icon: str, act: Callable[[], bool], *,
            disabled: bool = False) -> None:
    """act 没做成时框不关，原因写在框里：写到页顶，人在表格那儿看不到。"""
    refused = st.container()
    with st.container(horizontal=True, horizontal_alignment="right"):
        cancel = st.button(guide.JOURNAL_DELETE_CANCEL, key=cancel_key)
        confirm = st.button(label, key=ok_key, type="primary", icon=icon, disabled=disabled)
    if confirm and not act():
        with refused:
            journal_ui.show_flash()
        return
    if confirm or cancel:
        journal_ui.forget_asked()
        st.rerun()


def _restore_button() -> None:
    has_backup = store.backup_path(ui.JOURNAL_PATH).exists()
    st.button(guide.JOURNAL_RESTORE_TITLE, key=journal_ui.RESTORE_KEY, icon=":material/undo:",
              disabled=not has_backup, on_click=journal_ui.ask_restore,
              help=guide.JOURNAL_RESTORE_HELP if has_backup else guide.JOURNAL_RESTORE_NONE)


def _confirm_restore(trades, edited) -> None:
    if not store.backup_path(ui.JOURNAL_PATH).exists():
        journal_ui.forget_asked()
        return
    try:
        plan, why = journal_ui.restore_plan(trades, ui.JOURNAL_PATH), ""
    except RuntimeError as e:
        plan, why = None, f"{type(e.__cause__ or e).__name__}: {e.__cause__ or e}"
    _restore_dialog(plan, why, journal_ui.pending_changes(*edited) if edited else 0)


@st.dialog(guide.JOURNAL_RESTORE_TITLE, on_dismiss=journal_ui.forget_asked)
def _restore_dialog(plan: journal_ui.RestorePlan | None, why: str, pending: int) -> None:
    changes = _restore_changes(plan) if plan else []
    if plan is None:
        st.write(guide.JOURNAL_RESTORE_UNREADABLE.format(why=why))
    elif not changes:
        st.write(guide.JOURNAL_RESTORE_SAME)
    else:
        st.write(guide.JOURNAL_RESTORE_ASK)
        for said, lines in changes:
            st.write(said.format(n=len(lines)))
            st.html(theme.record_lines(import_ui.brief(lines, keep=RESTORE_LISTED)))
        if pending:
            st.write(guide.JOURNAL_RESTORE_LOSES.format(n=pending))
        st.caption(guide.JOURNAL_RESTORE_UNDO)
    _answer(journal_ui.RESTORE_CANCEL_KEY, journal_ui.RESTORE_OK_KEY, guide.JOURNAL_RESTORE_OK, ":material/undo:",
            lambda: journal_ui.restore_backup(path=ui.JOURNAL_PATH), disabled=not changes)


def _restore_changes(plan: journal_ui.RestorePlan) -> list[tuple[str, list[str]]]:
    tell = journal_ui.describe_trade
    sections = [
        (guide.JOURNAL_RESTORE_BACK, [tell(row) for row in plan.back]),
        (guide.JOURNAL_RESTORE_GONE, [tell(row) for row in plan.gone]),
        (guide.JOURNAL_RESTORE_REVERTED,
         [guide.JOURNAL_RESTORE_COLUMNS.format(record=tell(row), columns="、".join(columns))
          for row, columns in plan.reverted])]
    return [(said, lines) for said, lines in sections if lines]


def _exports(filtered) -> None:
    for payload in journal_ui.export_payloads(filtered, date.today()):
        if payload["error"]:
            st.caption(payload["error"], width="content")
        else:
            st.download_button(payload["label"], data=payload["data"],
                               file_name=payload["file_name"],
                               mime=payload["mime"], key=payload["key"],
                               icon=payload["icon"],
                               help=guide.JOURNAL_EXPORT_HELP[payload["kind"]])
