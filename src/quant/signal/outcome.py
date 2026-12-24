"""以前报出的买入信号后来怎么样：次日开盘买、持有若干交易日后收盘卖，与同一天的全市场平均比。"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from quant.data.pipeline import prepare_bars
from quant.signal.market_scan import AMOUNT_WINDOW
from quant.signal.scan_meta import is_day

HOLD_DAYS = 20
LIMIT_UP_OPEN = 1.095
RULES_VERSION = 1  # 改了算法要加 1，否则面板会一直显示按旧算法存下来的结果
ALL = "all"

COUNTED, PENDING, LIMIT_UP, SUSPENDED, MISSING = (
    "counted", "pending", "limit_up", "suspended", "missing")
_PRICES = ("open", "close", "adj_open", "adj_close", "avg_amount")


@dataclass(frozen=True)
class Score:
    counted: int
    scan_days: int
    first_day: str | None
    last_day: str | None
    mean_return: float | None
    mean_market: float | None
    beat_rate: float | None
    pending: int
    limit_up: int
    suspended: int
    missing: int

    @property
    def total(self) -> int:
        return self.counted + self.pending + self.limit_up + self.suspended + self.missing


@dataclass(frozen=True)
class Report:
    scores: dict[str, Score]  # ALL 是全部信号合在一起，其余的键是策略
    priced_to: str | None
    unreadable: tuple[str, ...] = ()


@dataclass(frozen=True)
class Market:
    prices: dict[str, pd.DataFrame]  # 每张表一行一个交易日、一列一只股票，没有成交的格子是 NaN
    updated: pd.Series

    @property
    def days(self) -> pd.DatetimeIndex:
        return self.prices["close"].index


def load_signals(scan_dir: str | Path) -> tuple[pd.DataFrame, tuple[str, ...]]:
    frames, unreadable = [pd.DataFrame(columns=["day", "symbol", "strategy"], dtype=str)], []
    for path in sorted(p for p in Path(scan_dir).glob("*.csv") if is_day(p)):
        try:
            df = pd.read_csv(path, dtype={"symbol": str})[["symbol", "strategy"]]
        except (ValueError, KeyError, OSError):
            unreadable.append(path.name)
            continue
        if len(df):
            frames.append(df.assign(day=path.stem))
    signals = pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]
    return signals.drop_duplicates(ignore_index=True), tuple(unreadable)


def _read_bars(cache_dir: str | Path) -> Iterator[tuple[str, pd.DataFrame, pd.Timestamp]]:
    for path in sorted(Path(cache_dir).glob("*.parquet")):
        try:
            raw = pd.read_parquet(path)
            bars, _warns = prepare_bars(raw)
        except Exception:  # 单只股票的文件坏了只少算这一只
            continue
        if len(bars):
            yield path.stem, bars, raw.index.max()


def load_market(cache_dir: str | Path, since: pd.Timestamp) -> Market:
    columns: dict[str, dict[str, pd.Series]] = {name: {} for name in _PRICES}
    updated: dict[str, pd.Timestamp] = {}
    for symbol, bars, last in _read_bars(cache_dir):
        # 均额要在截取之前算，截取之后头 19 天就不够 20 根了。
        bars = bars.assign(avg_amount=bars["amount"].rolling(AMOUNT_WINDOW).mean())
        bars = bars[bars.index >= since]
        updated[symbol] = last
        for name in _PRICES:
            columns[name][symbol] = bars[name]
    upto = _common_last_day(updated)
    prices = {name: _wide(series, upto) for name, series in columns.items()}
    return Market(prices, pd.Series(updated, dtype="datetime64[ns]"))


def _common_last_day(updated: dict[str, pd.Timestamp]) -> pd.Timestamp | None:
    """至少一半股票更新到了的那一天。信号跟踪每天只更新信号池那几只，按最新的一只算，
    其余几千只会被当成停牌，对照组也只剩池子里那几只。"""
    days = sorted(updated.values(), reverse=True)
    return days[(len(days) - 1) // 2] if days else None


def _wide(series: dict[str, pd.Series], upto: pd.Timestamp | None) -> pd.DataFrame:
    if not series:
        return pd.DataFrame(index=pd.DatetimeIndex([]), dtype=float)
    table = pd.DataFrame(series).sort_index()
    return table[table.index <= upto]


def evaluate(signals: pd.DataFrame, market: Market, min_avg_amount: float,
             hold_days: int = HOLD_DAYS) -> pd.DataFrame:
    """给每条信号补上 status、ret（这条信号的涨跌）与 market（同一天对照组的平均涨跌）。"""
    parts = []
    for day, group in signals.groupby("day", sort=True):
        outcome = _day_outcome(pd.Timestamp(day), market, min_avg_amount, hold_days)
        found = outcome.reindex(group["symbol"])
        parts.append(group.assign(
            status=found["status"].fillna(MISSING).to_numpy(dtype=object),
            ret=found["ret"].to_numpy(dtype=float), market=found["market"].to_numpy(dtype=float)))
    if not parts:
        return signals.assign(status="", ret=np.nan, market=np.nan)
    return pd.concat(parts, ignore_index=True)


def _day_outcome(day: pd.Timestamp, market: Market, min_avg_amount: float,
                 hold_days: int) -> pd.DataFrame:
    days, p = market.days, market.prices
    symbols = p["close"].columns
    out = pd.DataFrame({"status": MISSING, "ret": np.nan, "market": np.nan},
                       index=symbols, dtype=object)
    if not len(days):
        return out
    if day > days[-1]:
        return out.assign(status=PENDING)
    at = days.searchsorted(day)
    if days[at] != day:
        return out

    def row(name: str, i: int) -> np.ndarray:
        return p[name].iloc[i].to_numpy() if i < len(days) else np.full(len(symbols), np.nan)

    def not_updated(i: int) -> np.ndarray:
        if i >= len(days):
            return np.zeros(len(symbols), dtype=bool)
        return (market.updated.reindex(symbols) < days[i]).to_numpy()

    buy, sell = at + 1, at + hold_days
    close, buy_open = row("close", at), row("open", buy)
    # 顺序就是判定的先后：买不进的不必等持有期走完。
    status = np.select(
        [np.isnan(close), np.full(len(symbols), buy >= len(days)),
         not_updated(buy), np.isnan(buy_open), buy_open >= close * LIMIT_UP_OPEN,
         np.full(len(symbols), sell >= len(days)),
         not_updated(sell), np.isnan(row("adj_close", sell))],
        [MISSING, PENDING, MISSING, SUSPENDED, LIMIT_UP, PENDING, MISSING, SUSPENDED],
        default=COUNTED)
    ret = np.where(status == COUNTED, row("adj_close", sell) / row("adj_open", buy) - 1.0, np.nan)
    peers = ret[(status == COUNTED) & (row("avg_amount", at) >= min_avg_amount)]
    average = peers.mean() if len(peers) else np.nan
    return pd.DataFrame({"status": status, "ret": ret, "market": average}, index=symbols)


def summarize(outcomes: pd.DataFrame) -> dict[str, Score]:
    scores = {ALL: _score(outcomes.drop_duplicates(["day", "symbol"]))}
    for strategy, rows in outcomes.groupby("strategy", sort=True):
        scores[str(strategy)] = _score(rows)
    return scores


def _score(rows: pd.DataFrame) -> Score:
    tally = rows["status"].value_counts()
    counted = rows[rows["status"] == COUNTED]
    compared = counted.dropna(subset=["market"])
    some, any_market = len(counted) > 0, len(compared) > 0
    return Score(
        counted=len(counted), scan_days=int(counted["day"].nunique()),
        first_day=counted["day"].min() if some else None,
        last_day=counted["day"].max() if some else None,
        mean_return=float(counted["ret"].mean()) if some else None,
        mean_market=float(compared["market"].mean()) if any_market else None,
        beat_rate=float((compared["ret"] > compared["market"]).mean()) if any_market else None,
        **{name: int(tally.get(name, 0)) for name in (PENDING, LIMIT_UP, SUSPENDED, MISSING)})


def build(scan_dir: str | Path, cache_dir: str | Path, min_avg_amount: float) -> Report:
    signals, unreadable = load_signals(scan_dir)
    if signals.empty:
        return Report(summarize(evaluate(signals, Market({}, pd.Series()), min_avg_amount)),
                      None, unreadable)
    market = load_market(cache_dir, pd.Timestamp(signals["day"].min()))
    priced_to = f"{market.days[-1]:%Y-%m-%d}" if len(market.days) else None
    return Report(summarize(evaluate(signals, market, min_avg_amount)), priced_to, unreadable)


@dataclass(frozen=True)
class Inputs:
    key: str
    changed_at: float


def inputs(scan_dir: str | Path, cache_dir: str | Path, min_avg_amount: float) -> Inputs:
    """只看文件名、大小和修改时间，不读内容：几千个文件也只要几十毫秒，每次打开页面都能查。"""
    digest = hashlib.sha256(f"{RULES_VERSION}|{HOLD_DAYS}|{min_avg_amount}".encode())
    newest = 0.0
    for folder, suffix in ((scan_dir, ".csv"), (cache_dir, ".parquet")):
        if not Path(folder).is_dir():
            continue
        with os.scandir(folder) as entries:
            files = sorted((e.name, e.stat()) for e in entries if e.name.endswith(suffix)
                           and (suffix != ".csv" or is_day(e.name)))
        for name, info in files:
            digest.update(f"{name}|{info.st_size}|{info.st_mtime_ns}\n".encode())
            newest = max(newest, info.st_mtime)
    return Inputs(digest.hexdigest(), newest)


def save(report: Report, key: str, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"key": key, **asdict(report)}, f, ensure_ascii=False, indent=2,
                      allow_nan=False)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def load(path: str | Path) -> tuple[str, Report] | None:
    """读不出来就当没有：这份文件随时能重算。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return str(data["key"]), Report(
            scores={name: Score(**fields) for name, fields in data["scores"].items()},
            priced_to=data["priced_to"], unreadable=tuple(data["unreadable"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
