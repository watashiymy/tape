"""显式更新本地研究库与模拟组合。演示数据不进入盘后简报。"""
from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from quant.filelock import take
from quant.research.engine import contributions
from quant.research.markets import MARKETS, YAHOO, Asset, MarketStore
from quant.research.notebook import DATA_ERRORS, Experiment, Monitor, Notebook


@dataclass(frozen=True)
class DailyReport:
    markdown: str
    path: Path
    errors: list[str]


def _plain(text: str) -> str:
    """实验名和上游报错只作为正文，避免生成图片链接或打断表格。"""
    line = escape(" ".join(text.split()), quote=False)
    return re.sub(r"([\\`*_|$\[\]~])", r"\\\1", line)


def _refresh(store: MarketStore, offline: bool, lines: list[str]) -> dict[Asset, str]:
    failed = {}
    assets = store.managed_assets()
    if not assets:
        lines.append("研究库还没有托管日线。可以在数据中心添加标的。")
    for asset in assets:
        prefix = f"{asset.label} · {asset.currency}"
        try:
            source = store.source(asset, False)
            before = store.load(asset, False)
            if offline or source != YAHOO:
                lines.append(f"- {prefix} · {source} · 至 {before.index[-1]:%Y-%m-%d}，仅读本地")
                continue
            frame = store.refresh(asset)
            added = len(frame.index.difference(before.index))
            lines.append(f"- {prefix} · {source} · 至 {frame.index[-1]:%Y-%m-%d}，新增 {added} 根")
        except DATA_ERRORS as exc:
            failed[asset] = f"{prefix} 更新失败。{exc}"
            lines.append(f"- **{_plain(failed[asset])}**")
    return failed


def _summary(book: Notebook, run: Experiment, track: Monitor) -> list[str]:
    if not track.metrics:
        return [f"等待 {run.plan.end} 之后的日线。所有标的都更新后才会推进。",
                *(f"- {_plain(warning)}" for warning in track.warnings)]
    out = book.result(run.id, tracking=True)
    last = out.equity.iloc[-1]
    day = last / out.equity.iloc[-2] - 1
    metrics = out.metrics
    unit = run.assets[0].currency
    status = "已触发回撤提醒" if track.breached else "未触发回撤提醒"
    freq = {"daily": "每日", "weekly": "每周", "monthly": "每月"}[run.plan.rebalance]
    lines = [
        f"行情至 **{track.through}** · 模拟资产 {last:,.2f} {unit} · 现金 {metrics['cash']:,.2f} {unit}",
        "",
        f"最近一日 {day:+.2%} · 累计 {metrics['total_return']:+.2%} · 等权持有 {metrics['benchmark_return']:+.2%}",
        "",
        f"**{status}** · 跟踪期最大回撤 {metrics['max_drawdown']:.2%} · 提醒线 {-track.limit_dd:.2%}",
        "",
        f"{freq}调仓。按最新收盘信号估算，差额为正表示加仓，为负表示减仓，执行前目标可能变化。",
        "",
        f"| 标的 | 报价日 | 模拟仓位 | 目标仓位 | 估算差额（{unit}） |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for row in out.holdings.itertuples():
        lines.append(f"| {row.symbol} | {row.as_of:%Y-%m-%d} | {row.weight:.2%} | "
                     f"{row.target_weight:.2%} | {row.delta_value:+,.2f} |")
    attribution = contributions(out)
    movers = attribution[attribution.pnl.abs() >= .005]
    if len(movers):
        best, worst = movers.iloc[0], movers.iloc[-1]
        changes = [f"{best.symbol} {best.pnl:+,.2f}"]
        if len(movers) > 1:
            changes.append(f"{worst.symbol} {worst.pnl:+,.2f}")
        lines += ["", f"跟踪期累计净盈亏（{unit}），按标的列出首尾两项　" + "　".join(changes)]
    if out.warnings:
        lines.append("")
        lines.extend(f"- {_plain(warning)}" for warning in out.warnings)
    return lines


def _tracks(book: Notebook, store: MarketStore, failed: dict[Asset, str],
            lines: list[str], errors: list[str]) -> None:
    tracks = book.monitors(False)
    active = [r for r in book.runs(False) if r.id in tracks and tracks[r.id].active]
    if not active:
        lines.append("还没有启用本地模拟跟踪。")
    for run in active:
        market = run.assets[0]
        lines.extend([f"### #{run.id}　{_plain(run.title)} · {MARKETS[market.market]} · {market.currency}", ""])
        try:
            blocked = [a.symbol for a in run.assets if a in failed]
            if blocked:
                raise ValueError(f"{'、'.join(blocked)} 的行情更新失败，跳过该组合")
            book.advance(run, store)
            track = book.monitors(False)[run.id]
            if track.error:
                raise ValueError(track.error)
            lines.extend(_summary(book, run, track))
        except DATA_ERRORS as exc:
            book.mark_error(run.id, str(exc))
            errors.append(f"组合 #{run.id} {exc}")
            lines.append(f"**未能更新** · {_plain(str(exc))}。原记录保留至 {tracks[run.id].through}。")
        lines.append("")


def _write(path: Path, body: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(body)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def run_daily(root: Path, *, offline: bool = False) -> DailyReport:
    """供面板和外部调度共用。单个标的失败不妨碍其他市场推进。"""
    directory = Path(root) / "output" / "research"
    lock = take(directory / "daily.lock")
    if lock is None:
        raise RuntimeError("盘后更新正在运行，请稍后查看最新简报")
    try:
        now = datetime.now(UTC)
        mode = "仅本地" if offline else "更新 Yahoo Finance"
        lines = [
            "# TAPE 盘后简报", "",
            f"生成于 {now:%Y-%m-%d %H:%M:%S} UTC · {mode} · 仅模拟研究，未发送委托",
            "", "## 日线更新", "",
        ]
        store, book = MarketStore(root), Notebook(root)
        failed = _refresh(store, offline, lines)
        errors = list(failed.values())
        lines.extend(["", "## 模拟跟踪", ""])
        _tracks(book, store, failed, lines, errors)
        path = directory / f"{now:%Y-%m-%d_%H%M%S_%fZ}.md"
        markdown = "\n".join(lines).rstrip() + "\n"
        _write(path, markdown)
        _write(directory / "latest.md", markdown)
        return DailyReport(markdown, path, errors)
    finally:
        os.close(lock)
