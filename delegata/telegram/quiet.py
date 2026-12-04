"""Quiet hours and the daily briefing clock. Defaults are Asia/Singapore."""

from __future__ import annotations

import re
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import TelegramSettings

_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_hhmm(value: str) -> time:
    match = _TIME.match(value.strip())
    if not match:
        raise ValueError(f"Expected HH:MM, got {value!r}")
    return time(int(match.group(1)), int(match.group(2)))


def zone(settings: TelegramSettings) -> ZoneInfo:
    try:
        return ZoneInfo(settings.timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone: {settings.timezone}") from exc


def local_now(moment: datetime, settings: TelegramSettings) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(zone(settings))


def in_quiet_hours(moment: datetime, settings: TelegramSettings) -> bool:
    """True from quiet_start inclusive until quiet_end exclusive.

    A window that passes midnight (23:00–07:00) wraps. An empty window
    (start == end) mutes nothing.
    """
    start = parse_hhmm(settings.quiet_start)
    end = parse_hhmm(settings.quiet_end)
    if start == end:
        return False
    current = local_now(moment, settings).time()
    if start < end:
        return start <= current < end
    return current >= start or current < end


def local_date(moment: datetime, settings: TelegramSettings) -> str:
    return local_now(moment, settings).date().isoformat()


def briefing_due(
    moment: datetime, settings: TelegramSettings, last_date: str | None
) -> bool:
    """True once local time has reached the briefing time and not during quiet hours.

    A machine that was asleep at 08:00 delivers on the next wake, as long as
    quiet hours have not started and today's briefing has not been sent.
    """
    if not settings.briefing_enabled:
        return False
    if in_quiet_hours(moment, settings):
        return False
    local = local_now(moment, settings)
    if last_date == local.date().isoformat():
        return False
    return local.time() >= parse_hhmm(settings.briefing_time)


def should_deliver(urgent: bool, moment: datetime, settings: TelegramSettings) -> bool:
    """User replies are urgent and always go out. Other messages wait."""
    if urgent:
        return True
    return not in_quiet_hours(moment, settings)
