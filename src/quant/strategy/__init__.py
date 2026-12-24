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


def build_strategies(strategy_cfg: dict[str, dict]) -> list[Strategy]:
    for name in strategy_cfg:
        if name not in REGISTRY:
            raise ValueError(f"未知策略 {name}，可用: {list(REGISTRY)}")
    return [REGISTRY[name](**params) for name, params in strategy_cfg.items()]
