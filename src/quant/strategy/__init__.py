import inspect

from quant.strategy.base import Strategy
from quant.strategy.donchian import Donchian
from quant.strategy.ma_cross import MaCross
from quant.strategy.tsmom import TSMomentum

REGISTRY: dict[str, type[Strategy]] = {
    "ma_cross": MaCross, "donchian": Donchian, "tsmom": TSMomentum}


def strategy_label(key: str) -> str:
    """未知的键原样返回：旧的扫描结果里可能有已经下架的策略。"""
    cls = REGISTRY.get(key)
    return cls.label if cls is not None else key


def param_defaults(key: str) -> dict:
    return {p.name: None if p.default is p.empty else p.default
            for p in inspect.signature(REGISTRY[key]).parameters.values()}


def param_label(name: str) -> str:
    for cls in REGISTRY.values():
        if name in cls.param_labels:
            return cls.param_labels[name]
    return name


def build_strategies(strategy_cfg: dict[str, dict]) -> list[Strategy]:
    for name in strategy_cfg:
        if name not in REGISTRY:
            raise ValueError(f"未知策略 {name}，可用: {list(REGISTRY)}")
    return [REGISTRY[name](**params) for name, params in strategy_cfg.items()]
