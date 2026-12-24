from __future__ import annotations

import os
import re
import stat
import tempfile
from collections.abc import Sequence
from pathlib import Path

from quant.config import load_settings, local_universe_path
from quant.universe import normalize_universe

LOCAL_HEADER = (
    "# 本地信号池（v0.3.2）：**不受版本控制**，只属于这台机器。\n"
    "# 由面板「信号池」页整份重写，也可以手改（代码要带引号，"
    "否则 000333 会被 YAML 读成 219）。\n"
    "# 删掉这个文件即可回到 config/settings.yaml 里的默认池子。\n"
)

_KEY_RE = re.compile(r"\Auniverse[ \t]*:")

_INDENT = "  "


def _newline_of(line: str) -> str | None:
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    return None


def _find_flow_end(lines: list[str], li: int, ci: int) -> tuple[int, int]:
    depth = 0
    quote: str | None = None
    while li < len(lines):
        line = lines[li]
        while ci < len(line):
            ch = line[ci]
            if quote is not None:
                if ch == quote:
                    quote = None
            elif ch in "\"'":
                quote = ch
            elif ch == "#":
                raise ValueError(
                    f"universe 块内第 {li + 1} 行有行内注释，改写会把它弄丢；"
                    "请先把注释挪到块外再操作")
            elif ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
                if depth == 0:
                    return li, ci
            ci += 1
        if quote is not None:
            raise ValueError(f"universe 块第 {li + 1} 行的引号未闭合，无法安全改写")
        li, ci = li + 1, 0
    raise ValueError("universe 的 flow 列表未闭合（找不到配对的 ]），无法安全改写")


def replace_universe_block(text: str, symbols: Sequence[str]) -> str:
    """只替换 universe 那一段，其余逐字节保留。不用 yaml.safe_dump 回写：它会删光注释、重排键序。"""
    wanted = normalize_universe(symbols)
    lines = text.splitlines(keepends=True)
    hits = [(i, m) for i, ln in enumerate(lines) if (m := _KEY_RE.match(ln))]
    if not hits:
        raise ValueError("配置文件里找不到顶层 universe: 键，拒绝猜测写入位置")
    if len(hits) > 1:
        raise ValueError(
            f"配置文件里有 {len(hits)} 个顶层 universe: 键（行 "
            f"{[i + 1 for i, _ in hits]}），改哪个都是猜，请先手工合并")

    i, m = hits[0]
    rest = lines[i][m.end():]
    lead = len(rest) - len(rest.lstrip(" \t"))
    if not rest[lead:].startswith("["):
        raise ValueError(
            "universe 的值不是 flow 列表（[...]），本工具只改写 flow 写法；"
            f"实际为 {lines[i].rstrip()!r}")

    end_line, end_col = _find_flow_end(lines, i, m.end() + lead)
    nl = _newline_of(lines[i]) or _newline_of(lines[end_line]) or "\n"
    suffix = lines[end_line][end_col + 1:]

    body = f",{nl}".join(f'{_INDENT}"{s}"' for s in wanted)
    block = f"{lines[i][:m.end()]} [{nl}{body}{nl}]{suffix}"
    return "".join(lines[:i]) + block + "".join(lines[end_line + 1:])


def _atomic_write(path: Path, data: bytes) -> None:
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(tmp, mode)  # mkstemp 建的文件是 0600，不复位会把原文件的权限改掉
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def render_local_universe(symbols: Sequence[str]) -> str:
    body = ",\n".join(f'{_INDENT}"{s}"' for s in symbols)
    return f"{LOCAL_HEADER}universe: [\n{body}\n]\n"


def write_local_universe(settings_path: str | Path,
                         symbols: Sequence[str]) -> tuple[str, ...]:
    wanted = normalize_universe(symbols)
    path = local_universe_path(settings_path)
    original = path.read_bytes() if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, render_local_universe(wanted).encode("utf-8"))
    try:
        got = tuple(load_settings(settings_path).universe)
    except Exception as e:
        _restore(path, original)
        raise RuntimeError(
            f"写入后复核失败，已回滚 {path}：{type(e).__name__}: {e}") from e
    if got != wanted:
        _restore(path, original)
        raise RuntimeError(
            f"写入后复核不符，已回滚 {path}：期望 {list(wanted)}，实际 {list(got)}")
    return wanted


def _restore(path: Path, original: bytes | None) -> None:
    if original is None:
        path.unlink(missing_ok=True)
    else:
        _atomic_write(path, original)


def write_universe(path: str | Path, symbols: Sequence[str]) -> tuple[str, ...]:
    path = Path(path)
    wanted = normalize_universe(symbols)
    original = path.read_bytes()
    new_text = replace_universe_block(original.decode("utf-8"), wanted)
    _atomic_write(path, new_text.encode("utf-8"))
    try:
        got = tuple(load_settings(path).universe)
    except Exception as e:
        _atomic_write(path, original)
        raise RuntimeError(f"写入后复核失败，已回滚 {path}：{type(e).__name__}: {e}") from e
    if got != wanted:
        _atomic_write(path, original)
        raise RuntimeError(f"写入后复核不符，已回滚 {path}：期望 {list(wanted)}，实际 {list(got)}")
    return wanted
