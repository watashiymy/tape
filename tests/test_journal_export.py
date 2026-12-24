import io
import sys
from datetime import date, datetime

import pandas as pd
import pytest

from quant.config import Costs, StampTaxRule
from quant.journal import export, schema, store

CFG = Costs(
    commission_rate=0.00025, commission_min=5.0, slippage=0.001,
    stamp_tax=(StampTaxRule(rate=0.001, until=date(2023, 8, 27)),
               StampTaxRule(rate=0.0005, frm=date(2023, 8, 28))),
)


def _frame(*rows) -> pd.DataFrame:
    records = []
    for i, row in enumerate(rows, 1):
        record = schema.apply_defaults(row, costs=CFG)
        record["trade_id"] = record["trade_id"] or f"T{i}"
        records.append(record)
    # 必须过一遍 _coerce：直接 DataFrame(records) 的 date 列是 object，和 load_trades 读出来的不是同一种表。
    return store._coerce(pd.DataFrame(records, columns=list(schema.COLUMNS)))


def _sample() -> pd.DataFrame:
    return _frame(
        dict(date=date(2026, 8, 3), symbol="000333", name="美的集团", kind="buy",
             shares=1000.0, price=71.5, source="ma_cross", reason="20日线金叉"),
        dict(date=date(2026, 8, 10), symbol="600519", name="贵州茅台", kind="buy",
             shares=100.0, price=1600.0, source="discretionary", reason="跌到心理价位"),
        dict(date=date(2026, 8, 17), symbol="000333", kind="dividend", amount=320.0,
             source="ma_cross", reason="年度分红到账", note="含税"),
        dict(date=date(2026, 8, 24), symbol="000333", kind="sell",
             shares=1000.0, price=75.0, source="ma_cross", reason="跌破20日线"),
        dict(date=date(2026, 8, 27), symbol="600519", kind="adjust", shares=10.0,
             source="discretionary", reason="10送1", note="送股"),
    )


def ids(df) -> list[str]:
    return list(df["trade_id"])


def test_no_filter_returns_everything():
    df = _sample()
    assert ids(export.filter_trades(df)) == ids(df)


def test_empty_selections_mean_no_filter_not_nothing():
    df = _sample()
    out = export.filter_trades(df, symbols=[], kinds=[], sources=[], reason="")
    assert ids(out) == ids(df)


def test_date_range_is_inclusive_on_both_ends():
    out = export.filter_trades(_sample(), start=date(2026, 8, 3), end=date(2026, 8, 24))
    assert ids(out) == ["T1", "T2", "T3", "T4"]


def test_only_start_or_only_end_is_allowed():
    df = _sample()
    assert ids(export.filter_trades(df, start=date(2026, 8, 17))) == ["T3", "T4", "T5"]
    assert ids(export.filter_trades(df, end=date(2026, 8, 10))) == ["T1", "T2"]


def test_start_after_end_gives_nothing_not_an_exception():
    out = export.filter_trades(_sample(), start=date(2026, 8, 24), end=date(2026, 8, 3))
    assert ids(out) == []


def test_symbols_filter_accepts_several_codes():
    out = export.filter_trades(_sample(), symbols=["600519"])
    assert ids(out) == ["T2", "T5"]
    assert set(out["symbol"]) == {"600519"}


def test_symbol_filter_matches_as_text_so_leading_zeros_survive():
    df = _sample()
    assert ids(export.filter_trades(df, symbols=["000333"])) == ["T1", "T3", "T4"]
    assert ids(export.filter_trades(df, symbols=["333"])) == []


def test_kind_filter_separates_the_four_record_types():
    df = _sample()
    assert ids(export.filter_trades(df, kinds=["buy"])) == ["T1", "T2"]
    assert ids(export.filter_trades(df, kinds=["sell", "dividend"])) == ["T3", "T4"]
    assert ids(export.filter_trades(df, kinds=["adjust"])) == ["T5"]


def test_source_filter_is_the_point_of_the_whole_field():
    out = export.filter_trades(_sample(), sources=["discretionary"])
    assert ids(out) == ["T2", "T5"]


def test_reason_keyword_is_a_substring_match():
    out = export.filter_trades(_sample(), reason="20日线")
    assert ids(out) == ["T1", "T4"]


def test_reason_keyword_ignores_case_and_surrounding_spaces():
    df = _frame(dict(date=date(2026, 8, 3), symbol="000333", kind="buy", shares=100.0,
                     price=10.0, reason="MA金叉"))
    assert ids(export.filter_trades(df, reason="  ma  ")) == ["T1"]


def test_reason_keyword_does_not_leak_into_the_note_column():
    assert ids(export.filter_trades(_sample(), reason="含税")) == []


def test_conditions_are_combined_with_and():
    out = export.filter_trades(_sample(), symbols=["000333"], kinds=["sell"],
                               start=date(2026, 8, 1))
    assert ids(out) == ["T4"]


def test_filter_keeps_columns_dtypes_and_order():
    out = export.filter_trades(_sample(), symbols=["000333"])
    assert list(out.columns) == list(schema.COLUMNS)
    assert dict(out.dtypes.astype(str)) == dict(store.empty_trades().dtypes.astype(str))
    assert out["symbol"].tolist()[0] == "000333"
    assert pd.api.types.is_datetime64_any_dtype(out["date"])
    assert out["shares"].dtype == "float64"


def test_filter_does_not_touch_the_input_frame():
    df = _sample()
    before = df.copy(deep=True)
    export.filter_trades(df, symbols=["600519"], reason="茅台")
    pd.testing.assert_frame_equal(df, before)


def test_filter_of_an_empty_journal_stays_an_empty_typed_frame():
    out = export.filter_trades(store.empty_trades(), symbols=["000333"])
    assert out.empty
    assert list(out.columns) == list(schema.COLUMNS)
    assert pd.api.types.is_datetime64_any_dtype(out["date"])


def test_filter_index_is_reset_so_row_numbers_mean_what_they_look_like():
    out = export.filter_trades(_sample(), symbols=["000333"])
    assert list(out.index) == [0, 1, 2]


def test_csv_starts_with_a_utf8_bom():
    blob = export.to_csv_bytes(_sample())
    # 没有 BOM 时 Excel 按 GBK 解，中文全是乱码；而 pandas 有没有 BOM 都读得对，所以只能比字节。
    assert blob[:3] == b"\xef\xbb\xbf", f"CSV 开头不是 UTF-8 BOM: {blob[:8]!r}"


def test_csv_keeps_chinese_readable_after_the_bom():
    blob = export.to_csv_bytes(_sample())
    text = blob.decode("utf-8-sig")
    assert "美的集团" in text and "20日线金叉" in text
    assert not text.startswith("﻿"), "utf-8-sig 解码后不该再留一个裸 BOM 字符"


def test_csv_uses_unix_line_endings_like_the_journal_file():
    blob = export.to_csv_bytes(_sample())
    assert b"\r\n" not in blob


def test_csv_contains_exactly_the_filtered_rows():
    filtered = export.filter_trades(_sample(), symbols=["000333"], kinds=["buy", "sell"])
    text = export.to_csv_bytes(filtered).decode("utf-8-sig")
    body = [line for line in text.strip().splitlines()[1:] if line]
    assert len(body) == 2, text
    assert "600519" not in text
    assert all(tid in text for tid in ids(filtered))


def test_csv_round_trips_through_the_journal_loader(tmp_path):
    df = _sample()
    path = tmp_path / "exported.csv"
    path.write_bytes(export.to_csv_bytes(df))
    back = store.load_trades(path)

    assert ids(back) == ids(df)
    assert back["symbol"].tolist() == df["symbol"].tolist()
    pd.testing.assert_frame_equal(back, df)


def test_empty_export_is_a_header_only_csv_not_a_zero_byte_file():
    blob = export.to_csv_bytes(store.empty_trades())
    assert blob[:3] == b"\xef\xbb\xbf"
    text = blob.decode("utf-8-sig")
    assert text.splitlines()[0] == ",".join(schema.COLUMNS)
    assert len(text.strip().splitlines()) == 1


def test_csv_writes_dates_as_iso_text():
    text = export.to_csv_bytes(_sample()).decode("utf-8-sig")
    assert "2026-08-03" in text
    assert "00:00:00" not in text, "日期不该带时间部分（datetime64 直接落盘的痕迹）"


def _sheet(blob: bytes):
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(blob))
    return wb[export.SHEET_NAME]


def test_excel_can_be_reopened_by_openpyxl_with_the_same_header():
    sheet = _sheet(export.to_excel_bytes(_sample()))
    header = [c.value for c in sheet[1]]
    assert header == list(schema.COLUMNS)


def test_excel_keeps_chinese_correct():
    sheet = _sheet(export.to_excel_bytes(_sample()))
    values = [c.value for row in sheet.iter_rows() for c in row]
    assert "美的集团" in values and "20日线金叉" in values


def test_excel_writes_the_symbol_as_text_so_000333_stays_six_digits():
    sheet = _sheet(export.to_excel_bytes(_sample()))
    col = list(schema.COLUMNS).index("symbol") + 1
    cell = sheet.cell(row=2, column=col)
    assert cell.value == "000333"
    assert isinstance(cell.value, str), f"symbol 被写成了 {type(cell.value)}"


def test_excel_writes_dates_as_iso_text_not_a_locale_dependent_datetime():
    sheet = _sheet(export.to_excel_bytes(_sample()))
    col = list(schema.COLUMNS).index("date") + 1
    cell = sheet.cell(row=2, column=col)
    assert cell.value == "2026-08-03"
    assert isinstance(cell.value, str), f"date 被写成了 {type(cell.value)}"


def test_excel_contains_exactly_the_filtered_rows():
    filtered = export.filter_trades(_sample(), sources=["discretionary"])
    sheet = _sheet(export.to_excel_bytes(filtered))
    col = list(schema.COLUMNS).index("trade_id") + 1
    got = [sheet.cell(row=r, column=col).value for r in range(2, sheet.max_row + 1)]
    assert got == ids(filtered) == ["T2", "T5"]


def test_empty_excel_still_has_the_header_row():
    sheet = _sheet(export.to_excel_bytes(store.empty_trades()))
    assert [c.value for c in sheet[1]] == list(schema.COLUMNS)
    assert sheet.max_row == 1


def test_missing_openpyxl_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    with pytest.raises(RuntimeError, match="openpyxl"):
        export.to_excel_bytes(_sample())


def test_export_filename_carries_the_day_and_the_extension():
    assert export.export_name(date(2026, 8, 28), "csv") == "trades_20260828.csv"
    assert export.export_name(datetime(2026, 8, 28, 15, 4), "xlsx") == "trades_20260828.xlsx"


def test_editing_one_field_leaves_every_other_row_byte_identical():
    df = _sample()
    edited = pd.DataFrame([{"trade_id": "T2", "reason": "改过的理由"}])
    out = store.apply_edits(df, edited)

    assert out.loc[out["trade_id"] == "T2", "reason"].item() == "改过的理由"
    pd.testing.assert_frame_equal(out.drop(index=1), df.drop(index=1))


def test_edits_are_located_by_trade_id_not_by_row_number():
    df = _sample()
    out = store.apply_edits(df, pd.DataFrame([{"trade_id": "T5", "note": "已送到"}]))
    assert out.loc[out["trade_id"] == "T5", "note"].item() == "已送到"
    assert out.loc[out["trade_id"] == "T1", "note"].item() == ""


def test_unknown_trade_id_is_refused_instead_of_appended():
    with pytest.raises(ValueError, match="trade_id"):
        store.apply_edits(_sample(), pd.DataFrame([{"trade_id": "T99", "reason": "x"}]))


def test_duplicate_trade_id_in_the_edit_is_refused():
    edited = pd.DataFrame([{"trade_id": "T1", "reason": "甲"},
                           {"trade_id": "T1", "reason": "乙"}])
    with pytest.raises(ValueError, match="重复"):
        store.apply_edits(_sample(), edited)


def test_blank_trade_id_is_refused():
    with pytest.raises(ValueError, match="trade_id"):
        store.apply_edits(_sample(), pd.DataFrame([{"trade_id": "", "reason": "x"}]))


def test_unknown_column_in_the_edit_is_refused():
    with pytest.raises(ValueError, match="未知字段"):
        store.apply_edits(_sample(), pd.DataFrame([{"trade_id": "T1", "symbol_code": "1"}]))


def test_delete_removes_exactly_the_named_rows():
    out = store.apply_edits(_sample(), pd.DataFrame(), delete_ids=["T2", "T4"])
    assert ids(out) == ["T1", "T3", "T5"]


def test_delete_of_an_unknown_id_is_refused():
    with pytest.raises(ValueError, match="trade_id"):
        store.apply_edits(_sample(), pd.DataFrame(), delete_ids=["T99"])


def test_row_order_is_preserved_so_the_diff_against_the_backup_stays_small():
    df = _sample()
    out = store.apply_edits(df, pd.DataFrame([{"trade_id": "T4", "reason": "止损"}]))
    assert ids(out) == ids(df)


def test_edit_and_delete_in_one_call():
    out = store.apply_edits(_sample(),
                            pd.DataFrame([{"trade_id": "T1", "reason": "改了"}]),
                            delete_ids=["T5"])
    assert ids(out) == ["T1", "T2", "T3", "T4"]
    assert out.loc[0, "reason"] == "改了"


def test_edits_keep_dtypes_and_leading_zeros():
    out = store.apply_edits(_sample(),
                            pd.DataFrame([{"trade_id": "T1", "shares": "1200"}]))
    assert out["shares"].dtype == "float64"
    assert out.loc[0, "shares"] == 1200.0
    assert out.loc[0, "symbol"] == "000333"
    assert pd.api.types.is_datetime64_any_dtype(out["date"])


def test_apply_edits_does_not_touch_the_input_frames():
    df = _sample()
    before = df.copy(deep=True)
    edited = pd.DataFrame([{"trade_id": "T1", "reason": "改了"}])
    edited_before = edited.copy(deep=True)
    store.apply_edits(df, edited, delete_ids=["T5"])
    pd.testing.assert_frame_equal(df, before)
    pd.testing.assert_frame_equal(edited, edited_before)


def test_editing_the_date_is_accepted_as_iso_text():
    out = store.apply_edits(_sample(),
                            pd.DataFrame([{"trade_id": "T1", "date": "2026-08-04"}]))
    assert out.loc[0, "date"] == pd.Timestamp("2026-08-04")
    with pytest.raises(Exception):
        store.apply_edits(_sample(),
                          pd.DataFrame([{"trade_id": "T1", "date": "八月四日"}]))


def test_apply_edits_of_nothing_is_a_no_op():
    df = _sample()
    pd.testing.assert_frame_equal(store.apply_edits(df, pd.DataFrame()), df)


def test_saving_the_edited_table_survives_a_round_trip(tmp_path):
    path = tmp_path / "trades.csv"
    store.save_trades(_sample(), path)
    out = store.apply_edits(store.load_trades(path),
                            pd.DataFrame([{"trade_id": "T3", "note": "已到账"}]),
                            delete_ids=["T2"])
    store.save_trades(out, path)
    back = store.load_trades(path)

    assert ids(back) == ["T1", "T3", "T4", "T5"]
    assert back.loc[1, "note"] == "已到账"
    assert back["symbol"].tolist() == ["000333", "000333", "000333", "600519"]


def test_serialize_turns_dates_into_iso_text_and_keeps_symbols_as_text():
    out = store.serialize(_sample())
    assert out.loc[0, "date"] == "2026-08-03"
    assert out.loc[0, "symbol"] == "000333"


def test_serialize_does_not_touch_the_input_frame():
    df = _sample()
    before = df.copy(deep=True)
    store.serialize(df)
    pd.testing.assert_frame_equal(df, before)
