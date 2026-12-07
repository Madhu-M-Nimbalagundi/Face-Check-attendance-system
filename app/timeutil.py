"""Canonical wall clock for campus operations."""

from datetime import datetime
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("Asia/Kolkata")


def now_kolkata() -> datetime:
    return datetime.now(TIMEZONE)
