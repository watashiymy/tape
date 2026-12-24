from __future__ import annotations

import math
from dataclasses import dataclass, fields
from datetime import date, datetime
from pathlib import Path

import yaml

from quant.universe import normalize_universe

LOCAL_UNIVERSE_NAME = "universe.local.yaml"


def _to_date(v) -> date:
    # datetime 也是 date 的实例，必须先判断。
    if isinstance(v, datetime):
        return v.date()
    return v if isinstance(v, date) else date.fromisoformat(str(v))


@dataclass(frozen=True)
class StampTaxRule:
    rate: float
    until: date | None = None
    frm: date | None = None


@dataclass(frozen=True)
class Costs:
    commission_rate: float
    commission_min: float
    slippage: float
    stamp_tax: tuple[StampTaxRule, ...]

    def stamp_rate(self, d: date) -> float:
        for r in self.stamp_tax:
            if r.frm is not None and d < r.frm:
                continue
            if r.until is not None and d > r.until:
                continue
            return r.rate
        raise ValueError(f"没有覆盖 {d} 的印花税规则")


def _positive_int(name: str, v) -> int:
    """bool 是 int 的子类，要单独挡掉：YAML 写成 n: true 会变成 rolling(1)。"""
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ValueError(f"参数 {name} 必须是不小于 1 的整数，实际为 {v!r}")
    return v


def _positive_float(name: str, v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        raise ValueError(f"参数 {name} 必须是大于 0 的数，实际为 {v!r}")
    return float(v)


def _flag(name: str, v) -> bool:
    if not isinstance(v, bool):
        raise ValueError(f"参数 {name} 必须是布尔值（true/false），实际为 {v!r}")
    return v


def _mapping(where: str, v) -> dict:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise ValueError(
            f"配置段 {where} 必须是映射（写成 `键: 值`），实际为 {type(v).__name__}: {v!r}")
    return v


def _reject_unknown(where: str, raw: dict, known: set[str]) -> None:
    unknown = [k for k in raw if k not in known]
    if unknown:
        raise ValueError(
            f"配置段 {where} 里有认不出的键 {', '.join(map(repr, unknown))}，"
            f"可用: {sorted(known)!r}")


@dataclass(frozen=True)
class AtrStopCfg:
    enabled: bool = False
    n: int = 20
    k: float = 3.0

    def __post_init__(self) -> None:
        _flag("atr_stop.enabled", self.enabled)
        _positive_int("atr_stop.n", self.n)
        _positive_float("atr_stop.k", self.k)


@dataclass(frozen=True)
class TrendFilterCfg:
    enabled: bool = False
    n: int = 200

    def __post_init__(self) -> None:
        _flag("trend_filter.enabled", self.enabled)
        _positive_int("trend_filter.n", self.n)


@dataclass(frozen=True)
class OverlaysCfg:
    """默认全关是兼容约定：旧配置没有 overlays 段，结果必须和没有叠加层时一致。"""
    trend_filter: TrendFilterCfg = TrendFilterCfg()
    atr_stop: AtrStopCfg = AtrStopCfg()


def _load_overlays(raw: dict | None) -> OverlaysCfg:
    raw = _mapping("overlays", raw)
    _reject_unknown("overlays", raw, {f.name for f in fields(OverlaysCfg)})

    trend_raw = _mapping("overlays.trend_filter", raw.get("trend_filter"))
    _reject_unknown("overlays.trend_filter", trend_raw,
                    {f.name for f in fields(TrendFilterCfg)})
    td = TrendFilterCfg()

    atr_raw = _mapping("overlays.atr_stop", raw.get("atr_stop"))
    _reject_unknown("overlays.atr_stop", atr_raw, {f.name for f in fields(AtrStopCfg)})
    d = AtrStopCfg()
    return OverlaysCfg(
        trend_filter=TrendFilterCfg(
            enabled=trend_raw.get("enabled", td.enabled),
            n=trend_raw.get("n", td.n),
        ),
        atr_stop=AtrStopCfg(
            enabled=atr_raw.get("enabled", d.enabled),
            n=atr_raw.get("n", d.n),
            k=atr_raw.get("k", d.k),
        ),
    )


@dataclass(frozen=True)
class ScanConfig:
    history_days: int = 400  # 自然日，约 270 根 K 线
    min_avg_amount: float = 50_000_000  # 20 日均成交额，元
    top_n: int = 20  # 只影响终端打印的条数


@dataclass(frozen=True)
class Settings:
    universe: tuple[str, ...]
    benchmark: str
    start: date
    capital: float
    costs: Costs
    strategies: dict[str, dict]
    scan: ScanConfig = ScanConfig()
    overlays: OverlaysCfg = OverlaysCfg()


def local_universe_path(settings_path: str | Path) -> Path:
    return Path(settings_path).parent / LOCAL_UNIVERSE_NAME


def load_local_universe(settings_path: str | Path) -> tuple[str, ...] | None:
    path = local_universe_path(settings_path)
    if not path.exists():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "universe" not in raw:
            raise ValueError(
                f"缺少顶层 universe: 键，实际读到 {type(raw).__name__}")
        items = raw["universe"]
        if not isinstance(items, list):
            raise ValueError(
                f"universe 必须是列表（[...]），实际是 {type(items).__name__}: {items!r}")
        return normalize_universe(items)
    except Exception as e:
        raise ValueError(
            f"本地信号池文件用不了: {path}（{type(e).__name__}: {e}）。"
            f"这里不猜、也不悄悄回退到种子池子（那会让你盯着一批标的、"
            f"而三个脚本每天在跑另一批）。出路二选一：删除该文件即可回到 "
            f"settings.yaml 里的默认池子；或按 `universe: [\"600519\", \"000333\"]` "
            f"的写法把它改好（代码要带引号，否则 000333 会被读成 219）。"
        ) from e


def universe_source(settings_path: str | Path) -> Path | None:
    if load_local_universe(settings_path) is None:
        return None
    return local_universe_path(settings_path)


def _default_universe(raw: dict) -> tuple[str, ...]:
    return tuple(str(s) for s in raw["universe"] or ())


def load_default_universe(path: str | Path) -> tuple[str, ...]:
    return _default_universe(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def load_settings(path: str | Path) -> Settings:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    rules = tuple(
        StampTaxRule(
            rate=float(item["rate"]),
            until=_to_date(item["until"]) if "until" in item else None,
            frm=_to_date(item["from"]) if "from" in item else None,
        )
        for item in raw["costs"]["stamp_tax"]
    )
    costs = Costs(
        commission_rate=float(raw["costs"]["commission_rate"]),
        commission_min=float(raw["costs"]["commission_min"]),
        slippage=float(raw["costs"]["slippage"]),
        stamp_tax=rules,
    )
    universe = load_local_universe(path)
    if universe is None:
        universe = _default_universe(raw)
    if not universe:
        raise ValueError("universe 不能为空")
    capital = float(raw["backtest"]["capital"])
    if capital <= 0:
        raise ValueError(f"capital 必须大于 0，实际为 {capital!r}")
    scan_raw = _mapping("scan", raw.get("scan"))
    _reject_unknown("scan", scan_raw, {f.name for f in fields(ScanConfig)})
    d = ScanConfig()
    scan = ScanConfig(
        history_days=int(scan_raw.get("history_days", d.history_days)),
        min_avg_amount=float(scan_raw.get("min_avg_amount", d.min_avg_amount)),
        top_n=int(scan_raw.get("top_n", d.top_n)),
    )
    return Settings(
        universe=universe,
        benchmark=str(raw["benchmark"]),
        start=_to_date(raw["backtest"]["start"]),
        capital=capital,
        costs=costs,
        strategies={k: dict(v) for k, v in (raw.get("strategies") or {}).items()},
        scan=scan,
        overlays=_load_overlays(raw.get("overlays")),
    )
