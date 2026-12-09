"""Signed-in lot pages: overview map, per-lot detail with directions, camera upload and CSV export."""
import csv
import io

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for

from ..access import admin_required, is_admin, login_required
from ..nearby import collect_lot_snapshots, lot_snapshot
from ..patterns import best_and_busiest, hour_label, hourly_profile, sparkline_points
from ..services import AnalysisError

bp = Blueprint('lots', __name__, url_prefix='/lots')

HISTORY_FOR_PATTERNS = 2000
RECENT_OBSERVATIONS = 10
CSV_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def _store():
    return current_app.extensions['pv_store']


def _freshness():
    return current_app.config['OCCUPANCY_MAX_AGE_SECONDS']


def _lot_or_404(lot_id):
    lot = _store().lot(lot_id)
    if lot is None:
        abort(404)
    return lot


def csv_safe(value):
    """Neutralise spreadsheet formula injection in exported text cells."""
    text = '' if value is None else str(value)
    return "'" + text if text.startswith(CSV_FORMULA_PREFIXES) else text


@bp.get('')
@login_required
def index():
    return render_template('lots.html', lots=collect_lot_snapshots(_store(), _freshness()))


@bp.get('/<lot_id>')
@login_required
def detail(lot_id):
    lot = _lot_or_404(lot_id)
    observations = _store().lot_observations(lot_id, limit=HISTORY_FOR_PATTERNS)
    snapshot = lot_snapshot(lot, observations[0] if observations else None, _freshness())
    profile = hourly_profile(observations, lot.get('timezone'))
    quiet, busy = best_and_busiest(profile)
    values = [p['average'] if p['average'] is not None else 0 for p in profile]
    return render_template(
        'lot_detail.html', lot=lot, snapshot=snapshot, profile=profile, quiet=quiet, busy=busy, hour_label=hour_label,
        spark=sparkline_points(values, 240, 48) if any(p['average'] is not None for p in profile) else '',
        recent=observations[:RECENT_OBSERVATIONS], observation_count=len(observations),
        latest_image=(observations[0].get('annotated_image') if observations and is_admin() else None))


@bp.post('/<lot_id>/observe')
@admin_required
def observe(lot_id):
    _lot_or_404(lot_id)
    try:
        current_app.extensions['pv_service'].analyze(request.files.get('image'), lot_id=lot_id, source='admin_upload')
    except AnalysisError as error:
        flash(error.message, 'error')
    else:
        flash('Observation recorded.', 'success')
    return redirect(url_for('lots.detail', lot_id=lot_id))


@bp.get('/<lot_id>/export.csv')
@login_required
def export(lot_id):
    lot = _lot_or_404(lot_id)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['timestamp_utc', 'lot', 'occupied', 'vacant', 'uncertain', 'occupancy_percentage', 'source'])
    for row in reversed(_store().lot_observations(lot_id)):
        writer.writerow([row.get('timestamp'), csv_safe(lot['name']), row.get('occupied_spaces'), row.get('vacant_spaces'),
                         row.get('uncertain_spaces'), row.get('occupancy_percentage'), csv_safe(row.get('source'))])
    filename = ''.join(c if c.isascii() and c.isalnum() else '-' for c in lot['name'].lower()).strip('-') or 'lot'
    return Response(out.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{filename}-observations.csv"'})
