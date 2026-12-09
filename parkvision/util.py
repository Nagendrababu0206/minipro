"""Tiny shared helpers."""
from datetime import datetime, timezone


def now():
    """Current UTC time as an ISO-8601 string with second precision."""
    return datetime.now(timezone.utc).isoformat(timespec='seconds')
