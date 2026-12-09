"""Turn lots, camera observations and overflow facilities into comparable candidates,
then rank the best alternatives when a lot is full.

Honesty rule (shared with ``alternatives.py``): a lot is only called *available*
when a fresh, sufficiently reliable observation says so. Everything else keeps
an explicit "unknown" status and is ranked *after* verified-available lots.
"""
from .alternatives import facility_availability, occupancy_status
from .geo import (bearing_degrees, compass_point, estimate_minutes, google_directions_url,
                  haversine_m, osm_directions_url)

UNUSABLE_STATUSES = frozenset({'full', 'closed', 'unauthorized'})


def lot_snapshot(lot, observation, freshness_seconds, now=None):
    """Public, JSON-friendly status of one camera-monitored lot."""
    state = occupancy_status(observation, now, freshness_seconds)
    return {
        'kind': 'lot', 'ref': f"lot:{lot['id']}", 'id': lot['id'], 'name': lot['name'], 'address': lot['address'],
        'latitude': lot['latitude'], 'longitude': lot['longitude'], 'capacity': lot.get('capacity'),
        'timezone': lot.get('timezone') or 'UTC', 'notes': lot.get('notes') or '',
        'status': state['status'], 'reliable': state.get('reliable', False), 'reason': state.get('reason', ''),
        'vacant_spaces': state.get('vacant_spaces'), 'occupied_spaces': state.get('occupied_spaces'),
        'uncertain_spaces': state.get('uncertain_spaces'), 'occupancy_percentage': state.get('occupancy_percentage'),
        'age_seconds': state.get('age_seconds'), 'observed_at': state.get('observed_at'),
        'source': state.get('source') or (observation or {}).get('source'),
    }


def overflow_snapshot(facility, freshness_seconds, now=None):
    """Public status of an administrator-approved overflow facility (manual counts, no camera)."""
    state = facility_availability(facility, now, freshness_seconds)
    return {
        'kind': 'overflow', 'ref': f"overflow:{facility['id']}", 'id': facility['id'], 'name': facility.get('name', ''),
        'address': facility.get('address', ''), 'latitude': facility.get('latitude'), 'longitude': facility.get('longitude'),
        'capacity': facility.get('capacity'), 'status': state['status'], 'reliable': state.get('reliable', False),
        'reason': state.get('reason', ''), 'vacant_spaces': state.get('vacant_spaces'),
        'age_seconds': state.get('age_seconds'), 'observed_at': state.get('observed_at'),
        'price_label': facility.get('price_label') or '', 'source': state.get('source') or 'administrator',
    }


def rank_alternatives(origin, candidates, exclude_ref=None, limit=5, mode='driving'):
    """Best places to go instead, nearest first.

    ``origin`` is ``(lat, lng)``. Full, closed and unapproved places are dropped.
    Places whose availability is *verified* come first (nearest first), then
    places whose availability is unknown (nearest first) so the driver can still
    decide, but is never told they have space when we cannot know.
    """
    ranked = []
    for candidate in candidates:
        if candidate['ref'] == exclude_ref or candidate['status'] in UNUSABLE_STATUSES:
            continue
        lat, lng = candidate['latitude'], candidate['longitude']
        if lat is None or lng is None:
            continue
        distance = haversine_m(origin[0], origin[1], lat, lng)
        destination = (lat, lng)
        ranked.append({
            **candidate,
            'distance_m': round(distance),
            'bearing': compass_point(bearing_degrees(origin[0], origin[1], lat, lng)),
            'eta_minutes': estimate_minutes(distance, mode),
            'eta_is_estimate': True,
            'verified_available': candidate['status'] == 'available' and bool(candidate.get('reliable')),
            'directions_url': google_directions_url(destination, origin, mode),
            'osm_url': osm_directions_url(destination, origin, mode),
        })
    ranked.sort(key=lambda c: (not c['verified_available'], c['distance_m'], c['name'].casefold()))
    return ranked[:max(0, int(limit))]


def collect_lot_snapshots(store, freshness_seconds, now=None):
    """Status of every monitored lot, using one query for all newest observations."""
    latest = store.latest_lot_observations()
    return [lot_snapshot(lot, latest.get(lot['id']), freshness_seconds, now) for lot in store.lots()]


def collect_candidates(store, freshness_seconds, now=None):
    """Monitored lots plus approved overflow facilities that have usable coordinates."""
    candidates = collect_lot_snapshots(store, freshness_seconds, now)
    for facility in store.overflow_facilities():
        if facility.get('approved') and facility.get('latitude') is not None and facility.get('longitude') is not None:
            candidates.append(overflow_snapshot(facility, freshness_seconds, now))
    return candidates
