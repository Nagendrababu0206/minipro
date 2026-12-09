"""JSON API: public lot status for apps and displays, and an authenticated camera upload endpoint.

Reading lot status needs no sign-in (it is the same information a driver would see on a
sign at the entrance). Uploading an observation needs a per-lot API key sent as ``X-API-Key``.
"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, jsonify, request

from ..geo import TRAVEL_MODES, valid_point
from ..nearby import collect_candidates, collect_lot_snapshots, lot_snapshot, rank_alternatives
from ..services import AnalysisError
from ..util import now
from .admin import hash_api_key

bp = Blueprint('api', __name__, url_prefix='/api/v1')

DEFAULT_ALTERNATIVES = 5
MAX_ALTERNATIVES = 10


def _store():
    return current_app.extensions['pv_store']


def _freshness():
    return current_app.config['OCCUPANCY_MAX_AGE_SECONDS']


def _error(status, message, **headers):
    response = jsonify({'error': {'status': status, 'message': message}})
    response.status_code = status
    for key, value in headers.items():
        response.headers[key.replace('_', '-')] = str(value)
    return response


def _public(snapshot):
    """Fields safe to publish. Never includes images or internal notes."""
    return {k: v for k, v in snapshot.items() if k not in ('notes', 'source')}


@bp.get('/lots')
def list_lots():
    return jsonify({'lots': [_public(s) for s in collect_lot_snapshots(_store(), _freshness())]})


@bp.get('/lots/<lot_id>')
def get_lot(lot_id):
    lot = _store().lot(lot_id)
    if lot is None:
        return _error(404, 'Lot not found.')
    return jsonify(_public(lot_snapshot(lot, _store().latest_lot_observation(lot_id), _freshness())))


@bp.get('/lots/<lot_id>/alternatives')
def alternatives(lot_id):
    """Nearest places that can take cars instead of this lot, from the caller's position or the lot's."""
    lot = _store().lot(lot_id)
    if lot is None:
        return _error(404, 'Lot not found.')
    raw_lat, raw_lng = request.args.get('lat'), request.args.get('lng')
    if raw_lat is None and raw_lng is None:
        origin = (lot['latitude'], lot['longitude'])
    elif valid_point(raw_lat, raw_lng):
        origin = (float(raw_lat), float(raw_lng))
    else:
        return _error(400, 'lat and lng must both be valid coordinates.')
    mode = request.args.get('mode', 'driving')
    if mode not in TRAVEL_MODES:
        return _error(400, f"mode must be one of: {', '.join(TRAVEL_MODES)}.")
    try:
        limit = min(MAX_ALTERNATIVES, max(1, int(request.args.get('limit', DEFAULT_ALTERNATIVES))))
    except ValueError:
        return _error(400, 'limit must be a whole number.')
    candidates = collect_candidates(_store(), _freshness())
    ranked = rank_alternatives(origin, candidates, exclude_ref=f'lot:{lot_id}', limit=limit, mode=mode)
    here = lot_snapshot(lot, _store().latest_lot_observation(lot_id), _freshness())
    return jsonify({'lot': _public(here), 'origin': {'latitude': origin[0], 'longitude': origin[1]}, 'mode': mode,
                    'alternatives': [_public(c) for c in ranked]})


@bp.post('/lots/<lot_id>/observations')
def post_observation(lot_id):
    """Camera upload: multipart ``image`` with header ``X-API-Key``. Returns the new occupancy summary."""
    raw_key = request.headers.get('X-API-Key', '')
    record = _store().api_key_by_hash(hash_api_key(raw_key)) if raw_key else None
    if record is None or record['revoked'] or record['lot_id'] != lot_id:
        return _error(401, 'A valid API key for this lot is required.')
    interval = current_app.config['API_MIN_INTERVAL_SECONDS']
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=interval)).isoformat(timespec='seconds')
    # Claim the slot before the (slow) analysis so a burst of uploads cannot all run the model.
    if not _store().claim_api_key(record['id'], now(), cutoff):
        return _error(429, 'Uploading too quickly for this key.', Retry_After=max(1, int(interval)))
    try:
        observation = current_app.extensions['pv_service'].analyze(
            request.files.get('image'), lot_id=lot_id, source='camera_api', extra={'api_key_id': record['id']})
    except AnalysisError as error:
        return _error(error.status, error.message)
    lot = _store().lot(lot_id)
    return jsonify({'observation_id': observation['id'], 'timestamp': observation['timestamp'],
                    'lot': _public(lot_snapshot(lot, observation, _freshness()))}), 201
