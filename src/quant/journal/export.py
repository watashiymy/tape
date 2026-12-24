from __future__ import annotations

import io
from collections.abc import Iterable
from datetime import date, datetime

import pandas as pd

from quant.journal import schema, store

CSV_MIME = "text/csv"
EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

SHEET_NAME = "交易日志"


def filter_trades(trades: pd.DataFrame, *,
                  start: date | None = None, end: date | None = None,
                  symbols: Iterable[str] | None = None,
                  kinds: Iterable[str] | None = None,
                  sources: Iterable[str] | None = None,
                  reason: str = "") -> pd.DataFrame:
    out = trades.copy()
    day = out[schema.DATE_COLUMN]

    if start is not None:
        out = out[day >= pd.Timestamp(start)]
        day = out[schema.DATE_COLUMN]
    if end is not None:
        out = out[day <= pd.Timestamp(end)]

    for column, wanted in (("symbol", symbols), ("kind", kinds), ("source", sources)):
        picked = [str(v) for v in (wanted or ())]
        if picked:
            out = out[out[column].astype(str).isin(picked)]

    keyword = str(reason or "").strip()
    if keyword:
        out = out[out["reason"].astype(str).str.contains(keyword, case=False,
                                                         regex=False, na=False)]
    return out.reset_index(drop=True)


def to_csv_bytes(trades: pd.DataFrame) -> bytes:
    text = store.serialize(trades).to_csv(index=False, lineterminator="\n")
    return text.encode(store.ENCODING)


def to_excel_bytes(trades: pd.DataFrame) -> bytes:
    _require_openpyxl()
    buffer = io.BytesIO()
    # 要先 serialize：日期写成文本，否则 Excel 按各台机器的区域设置显示，两台机器上看着不一样。
    store.serialize(trades).to_excel(buffer, index=False, engine="openpyxl",
                                     sheet_name=SHEET_NAME)
    return buffer.getvalue()


def export_name(day: date | datetime, suffix: str) -> str:
    return f"trades_{schema.parse_date(day):%Y%m%d}.{suffix}"


def _require_openpyxl() -> None:
    try:
        import openpyxl  # noqa: F401
    except ImportError as e:
        raise RuntimeError(
            "导出 Excel 需要 openpyxl（它是可选依赖，不在主依赖里）："
            "请在项目根目录跑 `.venv/bin/pip install -e \".[excel]\"` 后重试；"
            "CSV 导出不依赖它，随时可用。"
        ) from e
