from __future__ import annotations

from datetime import date, timedelta

# 自然日。盖得住春节长假（最长连休 9 天）再加两个周末。
LOOKBACK_DAYS = 21


class CalendarError(ValueError):
    pass


class NotTradingDay(ValueError):
    pass


def latest_trading_day(provider, today: date | None = None) -> date:
    today = today or date.today()
    cal = provider.get_trade_calendar(today - timedelta(days=LOOKBACK_DAYS), today)
    if not cal:
        raise CalendarError(f"近 {LOOKBACK_DAYS} 天无交易日？交易日历异常，退出")
    return cal[-1]


def require_trading_day(provider, day: date) -> None:
    if day not in provider.get_trade_calendar(day, day):
        raise NotTradingDay(
            f"{day}（周{'一二三四五六日'[day.weekday()]}）不是交易日，"
            f"没有当日行情可算；换个交易日重跑（不带 --date 会自动取最近交易日）")


def weekday_note(day: date, today: date | None = None) -> str | None:
    today = today or date.today()
    if day == today:
        return None
    return f"[注意] 今天 {today} 非交易日，基准为最近交易日 {day}"
