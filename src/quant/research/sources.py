from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from quant.research.markets import Asset


def yahoo_symbol(asset: Asset) -> str:
    symbol = asset.symbol
    if asset.market == "CN":
        if symbol[0] in "48" or symbol.startswith("92"):
            raise ValueError("在线更新只支持沪深市场，其他标的可导入 CSV")
        return symbol + (".SS" if symbol[0] in "569" else ".SZ")
    if asset.market == "HK":
        return f"{int(symbol):04d}.HK"
    return symbol


def yahoo_bars(asset: Asset, start: date) -> pd.DataFrame:
    symbol = yahoo_symbol(asset)
    zone = ZoneInfo(asset.zone)

    def epoch(day: date) -> int:
        return int(datetime.combine(day, time.min, tzinfo=zone).timestamp())

    params = {
        "interval": "1d", "includeAdjustedClose": "true",
        "period1": epoch(start),
        "period2": epoch(asset.closed_through() + timedelta(days=1)),
    }
    try:
        response = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                                params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=(5, 20))
        response.raise_for_status()
        data = response.json()["chart"]["result"][0]
        meta = data["meta"]
        expected_type = {"stock": "EQUITY", "etf": "ETF", "crypto": "CRYPTOCURRENCY"}[asset.kind]
        if (str(meta["symbol"]).upper() != symbol or meta["currency"] != asset.currency
                or meta["instrumentType"] != expected_type):
            raise ValueError("数据源的代码、类型或币种与所选标的不符，请检查后重试")
        dates = pd.to_datetime(data["timestamp"], unit="s", utc=True)
        dates = dates.tz_convert(zone).tz_localize(None).normalize()
        fields = data["indicators"]
        quotes = fields["quote"][0]
        frame = pd.DataFrame({c: quotes[c] for c in ("open", "high", "low", "close", "volume")},
                             index=dates)
        if asset.kind != "crypto":
            frame["adj_close"] = fields["adjclose"][0]["adjclose"]
        # 停牌时有些市场保留一个日期，但所有价格都为空。
        frame = frame.dropna(subset=["open", "high", "low", "close"], how="all")
        return frame.rename_axis("date").reset_index()
    except requests.RequestException as exc:
        raise ValueError("无法连接 Yahoo Finance，请检查网络、代码或稍后重试。也可导入 CSV 文件。") from exc
    except (KeyError, IndexError, TypeError, OverflowError, AttributeError) as exc:
        raise ValueError("Yahoo Finance 未返回完整的日线，请检查代码或导入 CSV 文件。") from exc
