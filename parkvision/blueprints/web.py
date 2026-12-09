"""Signed-in pages: dashboard, image analysis, history, analytics, settings and stored media."""
from datetime import datetime

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)

from ..access import is_admin, login_required
from ..alternatives import facility_availability, occupancy_status, rank_facilities
from ..nearby import collect_lot_snapshots
from ..services import AnalysisError

bp = Blueprint('web', __name__)

MOVING_AVERAGE_WINDOW = 5
RECENT_ACTIVITY_ROWS = 5
SEARCH_RADIUS_MAX_METERS = 50_000
NO_ESTIMATE_HISTORY = ('Insufficient history for an estimate. At least five observations with '
                       'classifiable occupancy are required.')
PUBLIC_FACILITY_FIELDS = ('id', 'name', 'address', 'latitude', 'longitude', 'capacity', 'vacant_spaces',
                          'occupancy_updated_at', 'operating_hours', 'operating_status', 'price_label',
                          'price_value', 'vehicle_restrictions', 'approved')


def _store():
    return current_app.extensions['pv_store']


def _freshness():
    return current_app.config['OCCUPANCY_MAX_AGE_SECONDS']


def _primary_status(latest):
    return occupancy_status(latest, freshness_seconds=_freshness())


@bp.get('/')
def home():
    return redirect(url_for('web.dashboard') if 'user_id' in session else url_for('auth.login'))


@bp.get('/dashboard')
@login_required
def dashboard():
    rows = _store().analyses(session['user_id'], limit=RECENT_ACTIVITY_ROWS)
    latest = rows[0] if rows else None
    lots = collect_lot_snapshots(_store(), _freshness())
    return render_template('dashboard.html', rows=rows, latest=latest, primary_parking=_primary_status(latest),
                           lots=lots, lots_available=sum(l['status'] == 'available' for l in lots),
                           lots_full=sum(l['status'] == 'full' for l in lots))


@bp.route('/analyze', methods=['GET', 'POST'])
@login_required
def analyze():
    if request.method == 'GET':
        return render_template('upload.html')
    try:
        record = current_app.extensions['pv_service'].analyze(request.files.get('image'), user_id=session['user_id'])
    except AnalysisError as error:
        flash(error.message, 'error')
        return redirect(url_for('web.analyze'))
    return redirect(url_for('web.detail', analysis_id=record['id']))


@bp.get('/analysis/<analysis_id>')
@login_required
def detail(analysis_id):
    row = _store().analysis_for_user(analysis_id, session['user_id'])
    if not row:
        abort(404)
    return render_template('detail.html', row=row)


@bp.get('/history')
@login_required
def history():
    return render_template('history.html', rows=_store().analyses(session['user_id']))


@bp.get('/recommendations')
@login_required
def recommendations():
    return render_template('recommendations.html', row=_store().latest_analysis(session['user_id'], full=True))


def moving_average_estimate(observations, raw_future):
    """Return ``(estimate, data_range, note)`` for the analytics page.

    ``observations`` are oldest-first. Raises ValueError for an unparseable date.
    ``note`` explains why there is no estimate; it is None when there is one.
    """
    selected = datetime.fromisoformat(raw_future)
    if selected.tzinfo is not None:  # a crafted URL may carry an offset; compare in server-local naive time
        selected = selected.astimezone().replace(tzinfo=None)
    if selected <= datetime.now():
        return None, None, 'Choose a time in the future.'
    valid = [r for r in observations if isinstance(r.get('occupancy_percentage'), (int, float))]
    if len(valid) < MOVING_AVERAGE_WINDOW:
        return None, None, NO_ESTIMATE_HISTORY
    sample = valid[-MOVING_AVERAGE_WINDOW:]
    estimate = round(sum(r['occupancy_percentage'] for r in sample) / len(sample), 1)
    data_range = (f"{MOVING_AVERAGE_WINDOW} most recent classified observations "
                  f"({sample[0]['timestamp'][:10]} to {sample[-1]['timestamp'][:10]} UTC)")
    return estimate, data_range, None


@bp.get('/analytics')
@login_required
def analytics():
    rows = list(reversed(_store().analyses(session['user_id'])))  # oldest first for charting
    future = request.args.get('future', '')
    estimate = data_range = estimate_note = None
    if future:
        try:
            estimate, data_range, estimate_note = moving_average_estimate(rows, future)
        except (ValueError, OverflowError):
            future = ''
    return render_template('analytics.html', rows=rows, future=future, estimate=estimate,
                           data_range=data_range, estimate_note=estimate_note)


@bp.get('/settings')
@login_required
def settings():
    return render_template('settings.html')


@bp.get('/api/parking/alternatives')
@login_required
def parking_alternatives():
    """Approved overflow lots with availability, ranked, for the dashboard map."""
    latest = _store().latest_analysis(session['user_id'])
    approved = []
    for facility in _store().overflow_facilities():
        if not facility.get('approved'):
            continue
        availability = facility_availability(facility, freshness_seconds=_freshness())
        approved.append({**{key: facility.get(key) for key in PUBLIC_FACILITY_FIELDS}, 'availability': availability})
    ranked = rank_facilities([
        {**f, 'availability_status': f['availability']['status'],
         'availability_reliable': f['availability'].get('reliable', False), 'public_listing': False}
        for f in approved])
    score_by_id = {f['id']: f['recommendation_score'] for f in ranked}
    # Ranked lots first (best score first); unranked lots (e.g. full) last, alphabetically.
    approved.sort(key=lambda f: (f['id'] not in score_by_id, -score_by_id.get(f['id'], -1), f.get('name', '').casefold()))
    for facility in approved:
        facility['recommendation_score'] = score_by_id.get(facility['id'])
    return jsonify({'primary': _primary_status(latest), 'analysis_id': latest.get('id') if latest else None,
                    'overflow_facilities': approved, 'maps_configured': bool(current_app.config['GOOGLE_MAPS_BROWSER_KEY']),
                    'search_radius_max_meters': SEARCH_RADIUS_MAX_METERS})


@bp.get('/media/<kind>/<path:filename>')
@login_required
def media(kind, filename):
    visible = kind in ('original', 'result') and _store().media_visible(filename, session['user_id'], include_lots=is_admin())
    if not visible:
        abort(404)  # also hides other users' files: ownership is checked before anything is served
    folder = current_app.config['UPLOAD_DIR'] if kind == 'original' else current_app.config['RESULT_DIR']
    return send_from_directory(folder, filename)


@bp.get('/api/status')
@login_required
def status():
    detector = current_app.extensions['pv_detector']
    return jsonify({'model_ready': detector.ready, 'model_message': detector.status,
                    'analysis_count': len(_store().analyses(session['user_id']))})
