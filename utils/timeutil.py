"""
Time helpers. Everything stored in the database is naive UTC.
"""
import re
from datetime import datetime, timezone
from typing import Optional


def utcnow() -> datetime:
    """Current time as naive UTC (matches what we store in the DB)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


_FRACTION_RE = re.compile(r'(\.\d{1,6})\d*')


def parse_event_time(value: Optional[str], assume_tz: timezone = timezone.utc) -> Optional[datetime]:
    """
    Parse an ISO-8601 timestamp from a calendar API into naive UTC.

    Handles 'Z' suffixes, explicit offsets (converted to UTC), and the
    7-digit fractional seconds Microsoft Graph returns (which
    datetime.fromisoformat rejects on older Pythons). Timestamps without
    an offset are interpreted in ``assume_tz``.
    """
    if not value:
        return None
    value = value.strip().replace('Z', '+00:00')
    value = _FRACTION_RE.sub(r'\1', value, count=1)
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=assume_tz)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def is_all_day(value: Optional[str]) -> bool:
    """Google returns bare dates (YYYY-MM-DD) for all-day events."""
    return bool(value) and len(value.strip()) == 10


def iso_utc(dt: Optional[datetime]) -> Optional[str]:
    """Serialize a naive-UTC datetime so browsers parse it as UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).isoformat().replace('+00:00', 'Z')


def from_timestamp(ts: float) -> datetime:
    """Unix timestamp -> naive UTC datetime."""
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)
