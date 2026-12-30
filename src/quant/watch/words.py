from __future__ import annotations

from datetime import date


def price(x: float) -> str:
    return f"{x:.2f}"


def pct(x: float) -> str:
    """差得很小的时候多留一位，免得写成 0.0%。"""
    value = abs(x) * 100
    return f"{value:.1f}%" if value >= 0.095 or value == 0 else f"{value:.2f}%"


def money(x: float) -> str:
    if x >= 1e8:
        return f"{x / 1e8:,.2f} 亿元"
    return f"{x / 1e4:,.0f} 万元"


def span(seconds: float) -> str:
    total = max(0, round(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{hours} 小时" if hours else "", f"{minutes} 分" if minutes else "",
             f"{secs} 秒" if secs or not total else ""]
    return " ".join(p for p in parts if p)


def month_day(d: date) -> str:
    return f"{d.month} 月 {d.day} 日"


def names(items: list[str], limit: int = 3) -> str:
    """列几个名字，太多就只列前几个。"""
    if len(items) <= limit:
        return "、".join(items)
    return "、".join(items[:limit]) + f" 等 {len(items)} 只"
