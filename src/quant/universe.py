from __future__ import annotations

import re
from collections.abc import Iterable

# 不用 \d 和 $：\d 认全角数字，$ 允许末尾多一个换行。
SYMBOL_RE = re.compile(r"\A[0-9]{6}\Z")


def validate_symbol(symbol: str) -> str:
    if not isinstance(symbol, str):
        # 不给整数补零：没加引号的 000333 会被 YAML 当八进制读成 219，补零就成了另一只股票。
        raise TypeError(f"股票代码必须是字符串（6 位数字），实际为 {symbol!r}（{type(symbol).__name__}）")
    if not SYMBOL_RE.match(symbol):
        raise ValueError(f"股票代码必须是 6 位数字，实际为 {symbol!r}")
    return symbol


def normalize_universe(symbols: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    for s in symbols:
        validate_symbol(s)
        if s not in out:
            out.append(s)
    if not out:
        raise ValueError("信号池不能为空：至少要保留 1 只标的")
    return tuple(out)


def pool_symbols(df) -> set[str]:
    if "symbol" not in getattr(df, "columns", []):
        raise ValueError(f"扫描池缺少 symbol 列，实际列为 {list(getattr(df, 'columns', []))}")
    return {str(s) for s in df["symbol"]}


def add_symbol(current: Iterable[str], symbol: str,
               pool: Iterable[str]) -> tuple[str, ...]:
    validate_symbol(symbol)
    existing = normalize_universe(current)
    if symbol in existing:
        return existing
    if symbol not in set(pool):
        raise ValueError(
            f"{symbol} 不在扫描池内（沪深主板、非 ST、上市满 400 天）；"
            "回测与信号引擎按主板口径建模，池外标的会让结果失真")
    return existing + (symbol,)


def remove_symbol(current: Iterable[str], symbol: str) -> tuple[str, ...]:
    validate_symbol(symbol)
    existing = normalize_universe(current)
    if symbol not in existing:
        raise ValueError(f"{symbol} 不在信号池中：{list(existing)}")
    rest = tuple(s for s in existing if s != symbol)
    if not rest:
        raise ValueError("信号池不能为空：至少要保留 1 只标的")
    return rest
