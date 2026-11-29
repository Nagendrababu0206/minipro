"""ParkVision: local Flask parking occupancy demonstrator."""
import hmac
import math
import os
import secrets
import time
import uuid
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

from flask import (Flask, abort, flash, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from alternatives import facility_availability, occupancy_status, parse_timestamp, rank_facilities
from detector import ModelUnavailable, ParkingDetector
from security import LoginThrottle, safe_next_url
from storage import JsonStore

ROOT = Path(__file__).resolve().parent

# ---- Limits and constants (one place, instead of numbers scattered through routes) ----
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
ANALYSES_PER_USER = 500
ALLOWED_IMAGE_SUFFIXES = ('.jpg', '.jpeg', '.png')
JPEG_SIGNATURE = b'\xff\xd8\xff'
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
MOVING_AVERAGE_WINDOW = 5
USERNAME_LENGTH = (3, 40)
MIN_PASSWORD_LENGTH = 10
LOGIN_FAILURES_PER_ACCOUNT = 8    # per (client address, account name)
LOGIN_FAILURES_PER_ADDRESS = 30   # per client address, across all account names
LOGIN_WINDOW_SECONDS = 15 * 60
MAX_NAME_LENGTH = 120
MAX_ADDRESS_LENGTH = 240
MAX_RESTRICTIONS_LENGTH = 240
OPERATING_STATUSES = ('open', 'closed', 'unknown')
PUBLIC_FACILITY_FIELDS = ('id', 'name', 'address', 'latitude', 'longitude', 'capacity', 'vacant_spaces',
                          'occupancy_updated_at', 'operating_hours', 'operating_status', 'price_label',
                          'price_value', 'vehicle_restrictions', 'approved')

FACILITY_FORM_ERROR = 'Enter a name, address, valid coordinates, and non-negative capacity, vacancy, and price values.'
FACILITY_STAMP_ERROR = 'Use a valid ISO timestamp that is not in the future for the occupancy update.'
NO_ESTIMATE_HISTORY = ('Insufficient history for an estimate. At least five observations with '
                       'classifiable occupancy are required.')


class ConfigError(ValueError):
    """Raised at start-up when an environment variable has an unusable value."""


def _env_number(name, default, cast, minimum=None, maximum=None):
    """Read a numeric environment variable, failing with a clear message instead of a traceback."""
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        raise ConfigError(f'{name} must be a number, got {raw!r}.') from None
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise ConfigError(f'{name} must be between {minimum} and {maximum}, got {raw!r}.')
    return value


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _check_image_file(path, suffix):
    """Raise ValueError unless ``path`` is a genuine, reasonably sized JPG/PNG.

    The file's magic bytes must match its extension *and* OpenCV must decode it,
    so a renamed non-image never reaches the model.
    """
    import cv2
    with path.open('rb') as handle:
        header = handle.read(len(PNG_SIGNATURE))
    signature_ok = header.startswith(JPEG_SIGNATURE) if suffix in ('.jpg', '.jpeg') else header == PNG_SIGNATURE
    image = cv2.imread(str(path)) if signature_ok else None
    if image is None:
        raise ValueError('The uploaded file is not a readable JPG or PNG image.')
    if image.shape[0] * image.shape[1] > MAX_IMAGE_PIXELS:
        raise ValueError('Image dimensions exceed the 25-megapixel limit.')


def _optional_number(raw, cast):
    raw = (raw or '').strip()
    return cast(raw) if raw else None


def _parse_facility_form(form, username):
    """Validate the admin overflow form and return a facility record.

    Raises ValueError with a user-facing message when anything is invalid.
    """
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
        # math.isfinite also rejects NaN/inf, which would otherwise be written to the JSON file as invalid JSON
        or not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180)
        or (capacity is not None and capacity < 1)
        or (vacant is not None and vacant < 0)
        or (capacity is not None and vacant is not None and vacant > capacity)
        or (price is not None and (not math.isfinite(price) or price < 0))
    )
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
        'vehicle_restrictions': restrictions,
        'approved': form.get('approved') == 'on',
        'updated_at': now(), 'updated_by': username,
    }


def _moving_average_estimate(observations, raw_future):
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


def create_app(test_config=None, detector=None):
    """Application factory.

    ``detector`` lets tests (or other deployments) inject any object with the
    ``ready`` / ``status`` / ``analyze(path, out_path)`` interface instead of
    loading YOLO weights.
    """
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get('PARKVISION_SECRET') or secrets.token_hex(32),
        MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
        DATA_DIR=ROOT / 'data', UPLOAD_DIR=ROOT / 'uploads', RESULT_DIR=ROOT / 'results',
        WEIGHTS=os.environ.get('PARKVISION_WEIGHTS', str(ROOT / 'models' / 'best.pt')),
        CONFIDENCE=_env_number('PARKVISION_CONFIDENCE', .35, float, 0.0, 1.0),
        GOOGLE_MAPS_BROWSER_KEY=os.environ.get('GOOGLE_MAPS_BROWSER_KEY', ''),
        ADMIN_USERNAME=os.environ.get('PARKVISION_ADMIN_USERNAME', ''),
        OCCUPANCY_MAX_AGE_SECONDS=_env_number('PARKVISION_OCCUPANCY_MAX_AGE_SECONDS', 900, int, 1),
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=os.environ.get('PARKVISION_SECURE_COOKIE', '0') == '1',
    )
    if test_config:
        app.config.update(test_config)
    if not os.environ.get('PARKVISION_SECRET') and not (test_config and 'SECRET_KEY' in test_config):
        app.logger.warning('PARKVISION_SECRET is not set: using a random key, so sessions end whenever the server restarts.')
    for key in ('DATA_DIR', 'UPLOAD_DIR', 'RESULT_DIR'):
        Path(app.config[key]).mkdir(parents=True, exist_ok=True)

    store = JsonStore(Path(app.config['DATA_DIR']))
    if detector is None:
        detector = ParkingDetector(app.config['WEIGHTS'], app.config['CONFIDENCE'])
    account_throttle = LoginThrottle(LOGIN_FAILURES_PER_ACCOUNT, LOGIN_WINDOW_SECONDS)
    address_throttle = LoginThrottle(LOGIN_FAILURES_PER_ADDRESS, LOGIN_WINDOW_SECONDS)
    app.extensions.update(pv_store=store, pv_detector=detector,
                          pv_account_throttle=account_throttle, pv_address_throttle=address_throttle)

    # ---- Request hooks ----
    @app.before_request
    def protect_posts():
        if request.method == 'POST':
            expected = session.get('_csrf', '')
            actual = request.form.get('_csrf', '')
            if not expected or not hmac.compare_digest(expected, actual):
                abort(400)

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        return response

    @app.context_processor
    def csrf_context():
        if '_csrf' not in session:
            session['_csrf'] = secrets.token_urlsafe(24)
        return {'csrf_token': session['_csrf']}

    def is_admin():
        admin = app.config.get('ADMIN_USERNAME', '')
        return bool(admin) and session.get('username', '').casefold() == admin.casefold()

    def login_required(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if 'user_id' not in session:
                return redirect(url_for('login', next=request.path))
            return fn(*args, **kwargs)
        return wrapped

    def admin_required(fn):
        @wraps(fn)
        @login_required
        def wrapped(*args, **kwargs):
            if not is_admin():
                abort(403)
            return fn(*args, **kwargs)
        return wrapped

    app.jinja_env.globals['model_ready'] = lambda: detector.ready
    app.jinja_env.globals['model_status'] = lambda: detector.status

    @app.context_processor
    def maps_context():
        key = app.config['GOOGLE_MAPS_BROWSER_KEY']
        return {'maps_configured': bool(key), 'maps_browser_key': key, 'is_admin': is_admin()}

    def user_records():
        return store.analyses(session['user_id'])

    def primary_status(latest):
        return occupancy_status(latest, freshness_seconds=app.config['OCCUPANCY_MAX_AGE_SECONDS'])

    # ---- Accounts ----
    @app.get('/')
    def home():
        return redirect(url_for('dashboard') if 'user_id' in session else url_for('login'))

    @app.route('/register', methods=['GET', 'POST'])
    def register():
        if request.method == 'POST':
            username = request.form.get('username', '').strip()
            email = request.form.get('email', '').strip().lower()
            password = request.form.get('password', '')
            username_ok = USERNAME_LENGTH[0] <= len(username) <= USERNAME_LENGTH[1]
            if not username_ok or '@' not in email or len(password) < MIN_PASSWORD_LENGTH:
                flash('Use a username (3–40 characters), valid email, and password of at least 10 characters.', 'error')
            elif store.user_by_name(username) or store.user_by_email(email):
                flash('That username or email is already registered.', 'error')
            else:
                store.add_user({'id': uuid.uuid4().hex, 'username': username, 'email': email,
                                'password_hash': generate_password_hash(password), 'created_at': now()})
                flash('Account created. Sign in to continue.', 'success')
                return redirect(url_for('login'))
        return render_template('auth.html', register=True)

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if request.method == 'POST':
            identity = request.form.get('identity', '').strip()
            address = request.remote_addr or ''
            account_key, address_key = (address, identity.casefold()), address
            # Check the throttle *before* the password so a locked-out client learns nothing about guesses.
            wait = max(account_throttle.retry_after(account_key), address_throttle.retry_after(address_key))
            if wait:
                flash(f'Too many failed sign-in attempts. Try again in about {math.ceil(wait / 60)} minute(s).', 'error')
                return render_template('auth.html', register=False), 429
            user = store.user_by_name(identity) or store.user_by_email(identity.lower())
            if not user or not check_password_hash(user.get('password_hash', ''), request.form.get('password', '')):
                account_throttle.record_failure(account_key)
                address_throttle.record_failure(address_key)
                flash('Sign-in failed. Check your details and try again.', 'error')
            else:
                account_throttle.reset(account_key)
                session.clear()
                session['user_id'] = user['id']
                session['username'] = user['username']
                return redirect(safe_next_url(request.args.get('next'), url_for('dashboard')))
        return render_template('auth.html', register=False)

    @app.get('/logout')
    def logout():
        session.clear()
        return redirect(url_for('login'))

    # ---- Analysis pages ----
    @app.get('/dashboard')
    @login_required
    def dashboard():
        rows = user_records()
        latest = rows[0] if rows else None
        return render_template('dashboard.html', rows=rows[:5], latest=latest, primary_parking=primary_status(latest))

    @app.route('/analyze', methods=['GET', 'POST'])
    @login_required
    def analyze():
        if request.method == 'GET':
            return render_template('upload.html')
        upload = request.files.get('image')
        if not upload or not upload.filename:
            flash('Choose a parking image to analyze.', 'error')
            return redirect(url_for('analyze'))
        suffix = Path(secure_filename(upload.filename)).suffix.lower()
        if suffix not in ALLOWED_IMAGE_SUFFIXES:
            flash('Upload a JPG or PNG image.', 'error')
            return redirect(url_for('analyze'))

        ident = uuid.uuid4().hex
        original_path = Path(app.config['UPLOAD_DIR']) / (ident + suffix)
        annotated_path = Path(app.config['RESULT_DIR']) / (ident + '.jpg')
        upload.save(original_path)
        try:
            _check_image_file(original_path, suffix)
            started = time.perf_counter()
            inference = detector.analyze(original_path, annotated_path)
            elapsed = round(time.perf_counter() - started, 3)
        except (ModelUnavailable, ValueError) as exc:
            original_path.unlink(missing_ok=True)
            annotated_path.unlink(missing_ok=True)
            flash(str(exc), 'error')
            return redirect(url_for('analyze'))
        except Exception:
            original_path.unlink(missing_ok=True)
            annotated_path.unlink(missing_ok=True)
            app.logger.exception('Analysis failed')
            flash('Image analysis failed. Check image and model configuration.', 'error')
            return redirect(url_for('analyze'))

        record = {'id': ident, 'user_id': session['user_id'], 'timestamp': now(), 'source': 'uploaded_image',
                  'original_image': ident + suffix, 'annotated_image': ident + '.jpg',
                  'processing_time': elapsed, **inference}
        # Retention: delete the image files of any analyses pushed past the per-user limit.
        for old in store.add_analysis(record, keep=ANALYSES_PER_USER):
            for key, folder in (('original_image', app.config['UPLOAD_DIR']), ('annotated_image', app.config['RESULT_DIR'])):
                if old.get(key):
                    (Path(folder) / Path(old[key]).name).unlink(missing_ok=True)
        return redirect(url_for('detail', analysis_id=ident))

    @app.get('/analysis/<analysis_id>')
    @login_required
    def detail(analysis_id):
        row = store.analysis_for_user(analysis_id, session['user_id'])
        if not row:
            abort(404)
        return render_template('detail.html', row=row)

    @app.get('/history')
    @login_required
    def history():
        return render_template('history.html', rows=user_records())

    @app.get('/recommendations')
    @login_required
    def recommendations():
        rows = user_records()
        return render_template('recommendations.html', row=rows[0] if rows else None)

    @app.get('/analytics')
    @login_required
    def analytics():
        rows = list(reversed(user_records()))  # oldest first for charting
        future = request.args.get('future', '')
        estimate = data_range = estimate_note = None
        if future:
            try:
                estimate, data_range, estimate_note = _moving_average_estimate(rows, future)
            except ValueError:
                future = ''
        return render_template('analytics.html', rows=rows, future=future, estimate=estimate,
                               data_range=data_range, estimate_note=estimate_note)

    @app.get('/settings')
    @login_required
    def settings():
        return render_template('settings.html')

    # ---- Alternative parking ----
    @app.get('/api/parking/alternatives')
    @login_required
    def parking_alternatives():
        rows = user_records()
        latest = rows[0] if rows else None
        approved = []
        for facility in store.overflow_facilities():
            if not facility.get('approved'):
                continue
            availability = facility_availability(facility, freshness_seconds=app.config['OCCUPANCY_MAX_AGE_SECONDS'])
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
        return jsonify({'primary': primary_status(latest), 'analysis_id': latest.get('id') if latest else None,
                        'overflow_facilities': approved, 'maps_configured': bool(app.config['GOOGLE_MAPS_BROWSER_KEY']),
                        'search_radius_max_meters': 50000})

    @app.route('/admin/overflow', methods=['GET', 'POST'])
    @admin_required
    def admin_overflow():
        if request.method == 'POST':
            if request.form.get('action', 'save') == 'delete':
                ident = request.form.get('id', '').strip()
                if ident:
                    store.delete_overflow_facility(ident)
                flash('Overflow facility removed.', 'success')
                return redirect(url_for('admin_overflow'))
            try:
                facility = _parse_facility_form(request.form, session.get('username'))
            except ValueError as exc:
                flash(str(exc), 'error')
                return redirect(url_for('admin_overflow'))
            store.save_overflow_facility(facility)
            flash('Overflow facility saved.', 'success')
            return redirect(url_for('admin_overflow'))
        facilities = store.overflow_facilities()
        editing = next((f for f in facilities if f.get('id') == request.args.get('edit')), None)
        return render_template('admin_overflow.html', facilities=facilities, editing=editing)

    # ---- Files and status ----
    @app.get('/media/<kind>/<path:filename>')
    @login_required
    def media(kind, filename):
        if kind not in ('original', 'result') or not store.analysis_by_media(filename, session['user_id']):
            abort(404)  # also hides other users' files: ownership is checked before anything is served
        folder = app.config['UPLOAD_DIR'] if kind == 'original' else app.config['RESULT_DIR']
        return send_from_directory(folder, filename)

    @app.get('/api/status')
    @login_required
    def status():
        return jsonify({'model_ready': detector.ready, 'model_message': detector.status,
                        'analysis_count': len(user_records())})

    # ---- Error pages ----
    @app.errorhandler(413)
    def too_large(_):
        return render_template('error.html', message='Image exceeds the 8 MB upload limit.'), 413

    @app.errorhandler(404)
    def not_found(_):
        return render_template('error.html', message='That page or analysis was not found.'), 404

    @app.errorhandler(400)
    def bad_request(_):
        return render_template('error.html', message='The form expired or could not be verified. Reload and try again.'), 400

    @app.errorhandler(403)
    def forbidden(_):
        return render_template('error.html', message='This page is restricted to the configured ParkVision administrator.'), 403

    return app


if __name__ == '__main__':
    # The app is built only when run directly (or via `flask --app app run`), so importing
    # this module -- e.g. from the tests -- no longer loads the YOLO model or creates folders.
    create_app().run(host='127.0.0.1', port=5000, debug=False)
