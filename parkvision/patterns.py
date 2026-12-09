"""Typical-occupancy patterns learned from a lot's own stored observations."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .alternatives import parse_timestamp

MIN_SAMPLES_PER_HOUR = 3   # an hour with fewer observations is shown but never recommended
HOURS = range(24)


def hourly_profile(observations, tz_name='UTC'):
    """Average occupancy for each local hour of day.

    ``observations`` need ``timestamp`` and ``occupancy_percentage`` (rows without
    a usable percentage are skipped). Returns 24 dicts ``{hour, average, samples}``
    where ``average`` is ``None`` when the hour has no data.
    """
    try:
        zone = ZoneInfo(tz_name or 'UTC')
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo('UTC')
    sums, counts = [0.0] * 24, [0] * 24
    for row in observations:
        percentage, stamp = row.get('occupancy_percentage'), parse_timestamp(row.get('timestamp'))
        if stamp is None or not isinstance(percentage, (int, float)):
            continue
        hour = stamp.astimezone(zone).hour
        sums[hour] += percentage
        counts[hour] += 1
    return [{'hour': h, 'average': round(sums[h] / counts[h], 1) if counts[h] else None, 'samples': counts[h]}
            for h in HOURS]


def best_and_busiest(profile, min_samples=MIN_SAMPLES_PER_HOUR):
    """``(quietest_hour, busiest_hour)`` among hours with enough samples, else ``(None, None)``."""
    usable = [p for p in profile if p['average'] is not None and p['samples'] >= min_samples]
    if not usable:
        return None, None
    # min/max return the first of equal values, so ties resolve to the earliest hour.
    return min(usable, key=lambda p: p['average']), max(usable, key=lambda p: p['average'])


def hour_label(hour):
    """24h clock label such as ``'09:00'``."""
    return f'{hour:02d}:00'


def sparkline_points(values, width=240, height=48, pad=3):
    """SVG ``points`` string for a small trend line of 0-100 values (``None`` entries are skipped)."""
    points = [(i, v) for i, v in enumerate(values) if isinstance(v, (int, float))]
    if len(points) < 2:
        return ''
    last = len(values) - 1
    inner_w, inner_h = width - 2 * pad, height - 2 * pad
    return ' '.join(f'{pad + i / last * inner_w:.1f},{pad + (1 - min(100, max(0, v)) / 100) * inner_h:.1f}'
                    for i, v in points)
