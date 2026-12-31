"""研究库只读旧的 A 股缓存，自有日线按市场、类型和代码分开存放。"""
from __future__ import annotations

import io
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from quant.data.cache import BarCache
from quant.data.pipeline import traded
from quant.filelock import locked

MARKETS = {"CN": "A 股", "HK": "港股", "US": "美股", "CRYPTO": "加密货币"}
KINDS = {"stock": "股票", "etf": "ETF", "crypto": "现货"}
_ZONES = {"CN": "Asia/Shanghai", "HK": "Asia/Hong_Kong", "US": "America/New_York", "CRYPTO": "UTC"}
_CURRENCIES = {"CN": "CNY", "HK": "HKD", "US": "USD", "CRYPTO": "USD"}
_EXAMPLES = {"CN": "600519", "HK": "00700", "US": "AAPL", "CRYPTO": "BTC-USD"}
_PATTERNS = {
    "CN": r"[0-9]{6}", "HK": r"[0-9]{5}", "US": r"[A-Z][A-Z0-9]{0,9}(?:-[A-Z0-9]{1,3})?",
    "CRYPTO": r"[A-Z0-9]{1,15}-USD",
}


@dataclass(frozen=True)
class Asset:
    market: str
    symbol: str
    kind: str

    def __post_init__(self):
        if self.market not in MARKETS or self.kind not in KINDS:
            raise ValueError("市场或标的类型无效")
        if (self.market == "CRYPTO") != (self.kind == "crypto"):
            raise ValueError("标的类型与市场不符")
        symbol = self.symbol.strip().upper()
        if self.market == "HK" and symbol:
            symbol = symbol.zfill(5)
        if self.market == "US":
            symbol = symbol.replace(".", "-")
        if self.market == "CRYPTO" and "-" not in symbol:
            symbol += "-USD"
        if not re.fullmatch(_PATTERNS[self.market], symbol):
            raise ValueError(f"请检查{MARKETS[self.market]}代码，例如 {_EXAMPLES[self.market]}")
        object.__setattr__(self, "symbol", symbol)

    @property
    def key(self) -> str:
        return f"{self.market}:{self.kind}:{self.symbol}"

    @classmethod
    def from_key(cls, key: str) -> Asset:
        market, kind, symbol = key.split(":")
        return cls(market, symbol, kind)

    @property
    def label(self) -> str:
        return f"{self.symbol} · {MARKETS[self.market]}" + (" ETF" if self.kind == "etf" else "")

    @property
    def currency(self) -> str:
        return _CURRENCIES[self.market]

    @property
    def zone(self) -> str:
        return _ZONES[self.market]

    def closed_through(self, now: datetime | None = None) -> date:
        """按交易所当地时间截断当日尚未收盘的行。实际交易日以数据源为准。"""
        zone = ZoneInfo(self.zone)
        local = datetime.now(zone) if now is None else now.astimezone(zone)
        cutoff = time(15, 30) if self.market == "CN" else time(16, 30)
        day = local.date()
        if self.market == "CRYPTO" or local.time() < cutoff:
            day -= timedelta(days=1)
        return day


_DEMO_SYMBOLS = {
    "CN": {"stock": "600519 600036 601318 000333 600900",
           "etf": "510300 510500 159915 510050 588000"},
    "HK": {"stock": "00700 09988 03690 00941 01810",
           "etf": "02800 02828 03033 03067 03188"},
    "US": {"stock": "AAPL MSFT AMZN NVDA GOOGL", "etf": "SPY QQQ IWM TLT GLD"},
    "CRYPTO": {"crypto": "BTC-USD ETH-USD SOL-USD XRP-USD ADA-USD"},
}
_DEMO = tuple(Asset(market, symbol, kind) for market, kinds in _DEMO_SYMBOLS.items()
              for kind, symbols in kinds.items() for symbol in symbols.split())


def _synthetic(asset: Asset) -> pd.DataFrame:
    """示例序列仅演示交互。市场共振叠加各自噪声；股票简化为工作日。"""
    if asset not in _DEMO:
        raise ValueError(f"{asset.label} 不在演示库中")
    crypto = asset.kind == "crypto"
    dates = pd.date_range("2022-01-01", "2025-12-31", freq="D" if crypto else "B", name="date")
    n = len(dates)
    common = np.random.default_rng(1000 + list(MARKETS).index(asset.market))
    rng = np.random.default_rng(2000 + _DEMO.index(asset))
    scale = {"stock": 0.015, "etf": 0.009, "crypto": 0.032}[asset.kind]
    base = {"BTC-USD": 43000, "ETH-USD": 2800, "SOL-USD": 120, "XRP-USD": 0.7, "ADA-USD": 1.0}
    start = base.get(asset.symbol, rng.uniform(20, 190))
    changes = 0.0003 + scale * (common.normal(0, 0.65, n) + rng.normal(0, 0.8, n))
    close = start * np.exp(changes.cumsum())
    opened = np.r_[start, close[:-1]]
    if not crypto:
        opened *= np.exp(rng.normal(0, scale / 3, n))
    bars = pd.DataFrame({
        "open": opened, "close": close,
        "high": np.maximum(opened, close) * (1 + rng.uniform(0, scale, n)),
        "low": np.minimum(opened, close) * (1 - rng.uniform(0, scale, n)),
        "volume": rng.lognormal(16, 0.6, n).round(),
    }, index=dates)
    bars["amount"] = bars["volume"] * bars["close"]
    bars["adj_factor"] = 1.0
    return _adjusted(bars)


_PRICES = ["open", "high", "low", "close"]
_REQUIRED = [*_PRICES, "volume"]
_COLUMNS = [*_REQUIRED, "amount", "adj_factor"]
YAHOO = "Yahoo Finance"
CSV = "CSV"
BAOSTOCK = "baostock"


def _adjusted(bars: pd.DataFrame) -> pd.DataFrame:
    return bars.assign(**{f"adj_{c}": bars[c] * bars["adj_factor"] for c in _PRICES})


def _validated(raw: pd.DataFrame, asset: Asset, *, reject_live: bool = False) -> pd.DataFrame:
    missing = {"date", *_REQUIRED} - set(raw.columns)
    if missing:
        raise ValueError("日线缺少列 " + "、".join(sorted(missing)))
    if raw.empty:
        raise ValueError("没有可用日线")
    try:
        idx = pd.to_datetime(raw["date"], format="%Y-%m-%d").astype("datetime64[ns]")
    except (ValueError, OverflowError) as exc:
        raise ValueError("日期格式应为 YYYY-MM-DD") from exc
    if idx.isna().any() or (idx < "1900-01-01").any() or (idx != idx.dt.normalize()).any():
        raise ValueError("请检查日期，需为 1900 年以后的交易日")
    if idx.duplicated().any():
        raise ValueError(f"日期重复，请合并 {idx[idx.duplicated()].iloc[0]:%Y-%m-%d} 的记录")
    fields = [c for c in (*_COLUMNS, "adj_close") if c in raw.columns]
    bars = raw[fields].set_index(pd.DatetimeIndex(idx, name="date")).sort_index()
    through = asset.closed_through()
    if reject_live and bars.index[-1].date() > through:
        raise ValueError(f"文件含尚未收盘或未来的日线，请只保留 {through} 及以前的记录")
    bars = bars.loc[:str(through)].copy()
    if asset.market != "CRYPTO" and (bars.index.day_of_week >= 5).any():
        raise ValueError("股票或 ETF 存在周末日线，请检查日期和时区")
    bars = bars.apply(pd.to_numeric, errors="coerce").astype(float)
    if "amount" not in bars:
        bars["amount"] = bars["close"] * bars["volume"]
    if "adj_factor" not in bars:
        bars["adj_factor"] = bars["adj_close"] / bars["close"] if "adj_close" in bars else 1.0
    bad = (~np.isfinite(bars).all(axis=1) | (bars[_PRICES] <= 0).any(axis=1)
           | (bars["low"] > bars[["open", "close"]].min(axis=1))
           | (bars["high"] < bars[["open", "close"]].max(axis=1))
           | (bars["volume"] < 0) | (bars["amount"] < 0) | (bars["adj_factor"] <= 0))
    if "adj_close" in bars:
        bad |= ~np.isclose(bars["adj_close"], bars["adj_factor"] * bars["close"])
    if bad.any():
        raise ValueError(f"{bars.index[bad][0]:%Y-%m-%d} 行情无效，请检查开高低收、量额和复权数据")
    bars = bars.loc[bars["volume"] > 0, _COLUMNS]
    adjusted = bars[_PRICES].mul(bars["adj_factor"], axis=0)
    if not (np.isfinite(adjusted) & (adjusted > 0)).all(axis=None):
        raise ValueError("复权价格超出范围")
    if bars.empty:
        raise ValueError("没有已收盘且有成交的日线")
    return bars


def parse_csv(asset: Asset, payload: bytes) -> pd.DataFrame:
    if len(payload) > 10 * 1024 * 1024:
        raise ValueError("单个日线文件不能超过 10 MB")
    try:
        raw = pd.read_csv(io.BytesIO(payload), encoding="utf-8-sig", dtype=str, nrows=50001)
    except ValueError as exc:
        raise ValueError("请上传带有表头、用逗号分隔的 UTF-8 CSV 文件") from exc
    if not isinstance(raw.index, pd.RangeIndex):
        raise ValueError("请检查 CSV 表头和数据的列数是否一致")
    if len(raw) > 50000:
        raise ValueError("单个文件最多 50,000 行")
    raw.columns = raw.columns.str.strip().str.lower().str.replace(" ", "_")
    if "synthetic" in raw.columns:
        raise ValueError("不能将演示用的合成日线导入本地行情")
    if raw.columns.duplicated().any() or any(re.search(r"\.[0-9]+$", c) for c in raw.columns):
        raise ValueError("CSV 文件含重复列名")
    if "symbol" in raw:
        codes = raw["symbol"].fillna("").unique()
        if len(codes) != 1 or Asset(asset.market, codes[0], asset.kind) != asset:
            raise ValueError("文件中的 symbol 和当前标的不符，请每次导入一只标的")
    if "currency" in raw and not raw["currency"].fillna("").str.upper().eq(asset.currency).all():
        raise ValueError(f"文件币种与当前市场不符，请使用 {asset.currency} 报价")
    # 下载的表头包含可选列，整列留空也按省略处理。只漏填部分行时仍会报错。
    optional = ("amount", "adj_factor", "adj_close")
    raw = raw.drop(columns=[c for c in optional if c in raw and raw[c].isna().all()])
    return _validated(raw, asset, reject_live=True)


class MarketStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._bars = self.root / "data" / "research" / "bars"
        self._cache = self.root / "data" / "cache"

    def _path(self, asset: Asset) -> Path:
        return self._bars / (asset.key.replace(":", "_") + ".parquet")

    def managed_assets(self) -> list[Asset]:
        assets = []
        for path in sorted(self._bars.glob("*.parquet")):
            try:
                asset = Asset.from_key(path.stem.replace("_", ":"))
            except ValueError:
                continue
            if self._path(asset) == path:
                assets.append(asset)
        return assets

    def assets(self, demo: bool) -> list[Asset]:
        if demo:
            return list(_DEMO)
        managed = self.managed_assets()
        old = {Asset("CN", path.stem, "stock") for path in self._cache.glob("*.parquet")
               if re.fullmatch(r"[036][0-9]{5}", path.stem)}
        return managed + sorted(old - set(managed), key=lambda a: a.symbol)

    def source(self, asset: Asset, demo: bool) -> str:
        if demo:
            return "合成日线"
        path = self._path(asset)
        if not path.exists():
            if asset.market == "CN" and asset.kind == "stock" and (self._cache / f"{asset.symbol}.parquet").is_file():
                return BAOSTOCK
            raise ValueError(f"{asset.label} 尚未添加日线")
        meta = pq.read_schema(path).metadata or {}
        source = meta.get(b"tape_source", b"").decode()
        if source not in (YAHOO, CSV):
            raise ValueError(f"{asset.label} 缺少数据来源")
        return source

    def load(self, asset: Asset, demo: bool) -> pd.DataFrame:
        if demo:
            return _synthetic(asset)
        path = self._path(asset)
        try:
            if path.exists():
                bars = pd.read_parquet(path)
            elif asset.market == "CN" and asset.kind == "stock" and self._cache.is_dir():
                cached = BarCache(self._cache).load(asset.symbol)
                if cached is None:
                    raise ValueError("尚未添加日线")
                bars = traded(cached)
            else:
                raise ValueError("尚未添加日线")
            frame = _validated(bars.rename_axis("date").reset_index(), asset)
        except (ValueError, KeyError, RuntimeError, OSError) as exc:
            raise ValueError(f"{asset.label} 无法读取日线。{exc}") from exc
        return _adjusted(frame)

    def _write(self, asset: Asset, bars: pd.DataFrame, source: str) -> pd.DataFrame:
        path = self._path(asset)
        path.parent.mkdir(parents=True, exist_ok=True)
        table = pa.Table.from_pandas(bars, preserve_index=True)
        table = table.replace_schema_metadata({**table.schema.metadata, b"tape_source": source.encode()})
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        os.close(fd)
        try:
            pq.write_table(table, tmp)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return _adjusted(bars)

    def _current(self, asset: Asset, expected: str) -> pd.DataFrame | None:
        if not self._path(asset).exists():
            return None
        if self.source(asset, False) != expected:
            raise ValueError(f"{asset.label} 已有其他来源的数据，请使用原来源更新，避免混用不同的复权基准")
        return self.load(asset, False)[_COLUMNS]

    def import_csv(self, asset: Asset, payload: bytes) -> pd.DataFrame:
        incoming = parse_csv(asset, payload)
        with locked(self._path(asset)):
            old = self._current(asset, CSV)
            if old is not None and not old.index.difference(incoming.index).empty:
                overlap = old.index.intersection(incoming.index)
                if not np.allclose(old.loc[overlap, "adj_factor"], incoming.loc[overlap, "adj_factor"]):
                    raise ValueError("重叠日期的复权因子变了，请导入同一复权口径的完整历史")
            return self._write(asset, BarCache.merge(old, incoming), CSV)

    def refresh(self, asset: Asset) -> pd.DataFrame:
        """增量更新重叠两周。若历史价格或复权口径变动，整段重取，禁止断点拼接。"""
        from quant.research.sources import yahoo_bars

        with locked(self._path(asset)):
            old = self._current(asset, YAHOO)
            if old is None:
                start = asset.closed_through() - timedelta(days=3653)
            else:
                start = old.index[-1].date() - timedelta(days=14)
            bars = _validated(yahoo_bars(asset, start), asset)
            if old is not None:
                overlap = bars.index.intersection(old.index)
                cols = ["close", "adj_factor"]
                if (overlap.empty or not np.allclose(old.loc[overlap, cols], bars.loc[overlap, cols],
                                                     rtol=1e-5, atol=1e-10)):
                    bars = _validated(yahoo_bars(asset, old.index[0].date()), asset)
                    if not old.index.difference(bars.index).empty:
                        raise ValueError("复权数据发生变化，但重拉的历史不完整，保留原日线")
            return self._write(asset, BarCache.merge(old, bars), YAHOO)
