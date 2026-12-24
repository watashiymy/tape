from __future__ import annotations

from datetime import date

from quant.config import Costs


def commission(notional: float, cfg: Costs) -> float:
    return max(notional * cfg.commission_rate, cfg.commission_min)


def stamp_tax(notional: float, d: date, cfg: Costs) -> float:
    return notional * cfg.stamp_rate(d)
