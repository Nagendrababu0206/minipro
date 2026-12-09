"""Administrator pages: monitored lots, camera API keys and approved overflow facilities."""
import hashlib
import math
import secrets
import uuid
from datetime import datetime, timezone

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for, abort

from ..access import admin_required
from ..alternatives import parse_timestamp
from ..config import validate_timezone
from ..geo import valid_point
from ..util import now

bp = Blueprint('admin', __name__, url_prefix='/admin')

MAX_NAME_LENGTH = 120
MAX_ADDRESS_LENGTH = 240
MAX_RESTRICTIONS_LENGTH = 240
MAX_NOTES_LENGTH = 500
MAX_CAPACITY = 1_000_000
OPERATING_STATUSES = ('open', 'closed', 'unknown')
FACILITY_FORM_ERROR = 'Enter a name, address, valid coordinates, and non-negative capacity, vacancy, and price values.'
FACILITY_STAMP_ERROR = 'Use a valid ISO timestamp that is not in the future for the occupancy update.'
LOT_FORM_ERROR = 'Enter a name, an address, valid coordinates and (optionally) a capacity of at least 1.'
API_KEY_PREFIX = 'pv_'


def _store():
    return current_app.extensions['pv_store']


def hash_api_key(raw):
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _optional_number(raw, cast):
    raw = (raw or '').strip()
    return cast(raw) if raw else None


def parse_lot_form(form, existing=None):
    """Validate the lot form and return a lot record. Raises ValueError with a user-facing message."""
    try:
        name, address = form.get('name', '').strip(), form.get('address', '').strip()
        lat, lng = float(form.get('latitude', '')), float(form.get('longitude', ''))
        capacity = _optional_number(form.get('capacity'), int)
    except (TypeError, ValueError):
        raise ValueError(LOT_FORM_ERROR) from None
    notes = form.get('notes', '').strip()
    if (not name or not address or len(name) > MAX_NAME_LENGTH or len(address) > MAX_ADDRESS_LENGTH
            or len(notes) > MAX_NOTES_LENGTH or not valid_point(lat, lng) or (capacity is not None and not 1 <= capacity <= MAX_CAPACITY)):
        raise ValueError(LOT_FORM_ERROR)
    timezone_name = validate_timezone(form.get('timezone', '').strip() or current_app.config['DEFAULT_TIMEZONE'])
    stamp = now()
    return {'id': (existing or {}).get('id') or uuid.uuid4().hex, 'name': name, 'address': address,
            'latitude': lat, 'longitude': lng, 'capacity': capacity, 'timezone': timezone_name, 'notes': notes,
            'created_at': (existing or {}).get('created_at') or stamp, 'updated_at': stamp}


def parse_facility_form(form, username):
    """Validate the overflow form and return a facility record. Raises ValueError with a user-facing message."""
    try:
        name = form.get('name', '').strip()
        address = form.get('address', '').strip()
        lat = float(form.get('latitude', ''))
        lng = float(form.get('longitude', ''))
        capacity = _optional_number(form.get('capacity'), int)
        vacant = _optional_number(form.get('vacant_spaces'), int)
        price = _optional_number(form.get('price_value'), float)
    except (TypeError, ValueError):
        raise ValueError(FACILITY_FORM_ERROR) from None
    restrictions = form.get('vehicle_restrictions', '').strip()
    invalid = (
        not name or not address
        or len(name) > MAX_NAME_LENGTH or len(address) > MAX_ADDRESS_LENGTH or len(restrictions) > MAX_RESTRICTIONS_LENGTH
        or not valid_point(lat, lng)
        or (capacity is not None and not 1 <= capacity <= MAX_CAPACITY)
        or (vacant is not None and not 0 <= vacant <= MAX_CAPACITY)
        or (capacity is not None and vacant is not None and vacant > capacity)
        or (price is not None and (not math.isfinite(price) or price < 0)))
    if invalid:
        raise ValueError(FACILITY_FORM_ERROR)
    stamp = form.get('occupancy_updated_at', '').strip()
    if stamp:
        parsed = parse_timestamp(stamp)
        if parsed is None or parsed > datetime.now(timezone.utc):
            raise ValueError(FACILITY_STAMP_ERROR)
    elif vacant is not None:
        stamp = now()  # entering a count timestamps it now
    operating_status = form.get('operating_status', 'unknown')
    return {
        'id': form.get('id', '').strip() or uuid.uuid4().hex,
        'name': name, 'address': address, 'latitude': lat, 'longitude': lng,
        'capacity': capacity, 'vacant_spaces': vacant, 'occupancy_updated_at': stamp or None,
        'operating_hours': form.get('operating_hours', '').strip(),
        'operating_status': operating_status if operating_status in OPERATING_STATUSES else 'unknown',
        'price_label': form.get('price_label', '').strip(), 'price_value': price,
        'vehicle_restrictions': restrictions, 'approved': form.get('approved') == 'on',
        'updated_at': now(), 'updated_by': username,
    }


@bp.route('/lots', methods=['GET', 'POST'])
@admin_required
def lots():
    store = _store()
    if request.method == 'POST':
        existing = store.lot(request.form['id']) if request.form.get('id') else None
        if request.form.get('id') and existing is None:
            abort(404)
        try:
            lot = parse_lot_form(request.form, existing)
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('admin.lots', edit=request.form.get('id') or None))
        store.save_lot(lot)
        flash('Lot saved.', 'success')
        return redirect(url_for('admin.lots'))
    all_lots = store.lots()
    editing = next((l for l in all_lots if l['id'] == request.args.get('edit')), None)
    keys = {lot['id']: store.api_keys(lot['id']) for lot in all_lots}
    return render_template('admin_lots.html', lots=all_lots, editing=editing, keys=keys,
                           default_timezone=current_app.config['DEFAULT_TIMEZONE'], new_key=None)


@bp.post('/lots/<lot_id>/delete')
@admin_required
def delete_lot(lot_id):
    removed = _store().delete_lot(lot_id)
    if removed is None:
        abort(404)
    current_app.extensions['pv_service'].delete_files(removed)
    flash('Lot and its observations removed.', 'success')
    return redirect(url_for('admin.lots'))


@bp.post('/lots/<lot_id>/keys')
@admin_required
def create_key(lot_id):
    store = _store()
    lot = store.lot(lot_id)
    if lot is None:
        abort(404)
    raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
    label = request.form.get('label', '').strip()[:60] or 'Camera'
    store.add_api_key({'id': uuid.uuid4().hex, 'lot_id': lot_id, 'label': label,
                       'key_hash': hash_api_key(raw), 'created_at': now()})
    # Rendered directly (not redirected) so the raw key is shown exactly once and never stored.
    response = current_app.make_response(render_template(
        'admin_lots.html', lots=store.lots(), editing=None, keys={l['id']: store.api_keys(l['id']) for l in store.lots()},
        default_timezone=current_app.config['DEFAULT_TIMEZONE'], new_key={'lot': lot, 'value': raw, 'label': label}))
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.post('/lots/<lot_id>/keys/<key_id>/revoke')
@admin_required
def revoke_key(lot_id, key_id):
    if not _store().revoke_api_key(key_id, lot_id):
        abort(404)
    flash('API key revoked.', 'success')
    return redirect(url_for('admin.lots'))


@bp.route('/overflow', methods=['GET', 'POST'])
@admin_required
def overflow():
    store = _store()
    if request.method == 'POST':
        if request.form.get('action', 'save') == 'delete':
            ident = request.form.get('id', '').strip()
            if ident:
                store.delete_overflow_facility(ident)
            flash('Overflow facility removed.', 'success')
            return redirect(url_for('admin.overflow'))
        try:
            facility = parse_facility_form(request.form, session.get('username'))
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('admin.overflow'))
        store.save_overflow_facility(facility)
        flash('Overflow facility saved.', 'success')
        return redirect(url_for('admin.overflow'))
    facilities = store.overflow_facilities()
    editing = next((f for f in facilities if f.get('id') == request.args.get('edit')), None)
    return render_template('admin_overflow.html', facilities=facilities, editing=editing)
