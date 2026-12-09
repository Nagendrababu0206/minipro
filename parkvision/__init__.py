"""ParkVision: AI-based smart parking occupancy detection and guidance."""
import hmac
import logging
import re
import secrets
import time
import uuid
from pathlib import Path

from flask import Flask, abort, g, jsonify, render_template, request, session
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from .access import is_admin
from .config import ConfigError, load_config
from .detector import ParkingDetector
from .legacy import import_legacy_json
from .security import LoginThrottle
from .services import AnalysisService
from .storage import SqliteStore

__version__ = '3.0.0'
__all__ = ['create_app', 'ConfigError', '__version__']

# Per-client sign-in limits within the window (account name, and the address as a whole).
LOGIN_FAILURES_PER_ACCOUNT = 8
LOGIN_FAILURES_PER_ADDRESS = 100
LOGIN_WINDOW_SECONDS = 15 * 60
QUIET_PATHS = ('/healthz', '/readyz', '/static/')
REQUEST_ID_PATTERN = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
ERROR_MESSAGES = {
    400: 'The form expired or could not be verified. Reload and try again.',
    403: 'This page is restricted to the configured ParkVision administrator.',
    404: 'That page or record was not found.',
    405: 'That action is not allowed on this address.',
    413: 'Image exceeds the 8 MB upload limit.',
    429: 'Too many requests. Please wait a moment and try again.',
}
JSON_PREFIXES = ('/api/', '/healthz', '/readyz')


class _RequestIdFilter(logging.Filter):
    """Adds the current request id (or ``-``) to every log record."""

    def filter(self, record):
        record.request_id = getattr(g, 'request_id', '-') if g else '-'
        return True


def configure_logging(level):
    """Send readable, request-tagged logs to stderr (captured by gunicorn/docker). Idempotent."""
    logger = logging.getLogger('parkvision')
    logger.setLevel(logging.getLevelNamesMapping().get(level, logging.INFO))
    if not any(getattr(h, '_parkvision', False) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler._parkvision = True  # noqa: SLF001
        handler.addFilter(_RequestIdFilter())
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s'))
        logger.addHandler(handler)
        logger.propagate = False
    return logger


def create_app(test_config=None, detector=None, env=None):
    """Application factory.

    ``detector`` lets tests (or other deployments) inject any object with the
    ``ready`` / ``status`` / ``analyze(path, out_path)`` interface instead of
    loading YOLO weights. ``env`` replaces ``os.environ`` for configuration; when
    ``TESTING`` is set and no ``env`` is given, an empty one is used so a
    developer's own PARKVISION_* variables can never leak into the tests.
    """
    if env is None and test_config and test_config.get('TESTING'):
        env = {}
    app = Flask(__name__)
    app.config.update(load_config(env, test_config))
    log = configure_logging(app.config['LOG_LEVEL'])
    if app.config['SECRET_KEY_GENERATED']:
        log.warning('PARKVISION_SECRET is not set: using a random key, so sessions end whenever the server restarts.')
    for key in ('DATA_DIR', 'UPLOAD_DIR', 'RESULT_DIR'):
        Path(app.config[key]).mkdir(parents=True, exist_ok=True)
    if app.config['TRUSTED_PROXY_HOPS']:
        hops = app.config['TRUSTED_PROXY_HOPS']
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

    store = SqliteStore(app.config['DATABASE_PATH'])
    import_legacy_json(store, app.config['DATA_DIR'])
    if detector is None:
        detector = ParkingDetector(app.config['WEIGHTS'], app.config['CONFIDENCE'])
    if app.config['REQUIRE_MODEL'] and not detector.ready:
        raise ConfigError(f'PARKVISION_REQUIRE_MODEL is set but the detector is not ready: {detector.status}')
    log.info('ParkVision %s starting (%s). %s', __version__, app.config['ENVIRONMENT'], detector.status)

    service = AnalysisService(store, detector, app.config['UPLOAD_DIR'], app.config['RESULT_DIR'],
                              app.config['ANALYSES_PER_USER'], app.config['LOT_OBSERVATIONS_KEEP'])
    app.extensions.update(
        pv_store=store, pv_detector=detector, pv_service=service,
        pv_account_throttle=LoginThrottle(LOGIN_FAILURES_PER_ACCOUNT, LOGIN_WINDOW_SECONDS),
        pv_address_throttle=LoginThrottle(LOGIN_FAILURES_PER_ADDRESS, LOGIN_WINDOW_SECONDS))

    _register_hooks(app, log)
    _register_errors(app, log)
    _register_template_helpers(app, detector)

    from .blueprints import admin, api, auth, health, lots, web
    for module in (auth, web, lots, admin, api, health):
        app.register_blueprint(module.bp)
    from .cli import register_cli
    register_cli(app)
    return app


def _register_hooks(app, log):
    @app.before_request
    def start_request():
        supplied = request.headers.get('X-Request-ID', '')
        g.request_id = supplied if REQUEST_ID_PATTERN.match(supplied) else uuid.uuid4().hex[:16]
        g.started = time.perf_counter()
        if request.url_rule is None:
            return  # unknown path: let the router answer 404/405 instead of a misleading CSRF 400
        if request.headers.get('X-Forwarded-For') and not app.config['TRUSTED_PROXY_HOPS'] and not app.config.get('_proxy_warned'):
            app.config['_proxy_warned'] = True
            log.warning('X-Forwarded-For received but PARKVISION_TRUSTED_PROXIES=0: every visitor will share the proxy address '
                        'for sign-in throttling. Set PARKVISION_TRUSTED_PROXIES to the number of proxies in front of the app.')
        # Browsers send the CSRF token with forms. The camera API authenticates with an API key
        # instead (no cookies, so nothing for an attacker's page to ride on), so it is exempt.
        if request.method == 'POST' and request.blueprint != 'api':
            expected, actual = session.get('_csrf', ''), request.form.get('_csrf', '')
            if not expected or not hmac.compare_digest(expected, actual):
                abort(400)

    @app.after_request
    def finish_request(response):
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        response.headers.setdefault('Permissions-Policy', 'geolocation=(self), camera=(), microphone=()')
        if app.config['IS_PRODUCTION'] and request.is_secure:
            response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        if request.path.startswith(JSON_PREFIXES):
            response.headers.setdefault('Cache-Control', 'no-store')
        request_id = getattr(g, 'request_id', None)
        if request_id:
            response.headers['X-Request-ID'] = request_id
            if not request.path.startswith(QUIET_PATHS):
                log.info('%s %s -> %s (%.0f ms)', request.method, request.path, response.status_code,
                         (time.perf_counter() - g.started) * 1000)
        return response


def _wants_json():
    return request.path.startswith(JSON_PREFIXES)


def _register_errors(app, log):
    def respond(status, message):
        if _wants_json():
            return jsonify({'error': {'status': status, 'message': message, 'request_id': getattr(g, 'request_id', None)}}), status
        return render_template('error.html', message=message, status=status), status

    @app.errorhandler(HTTPException)
    def http_error(error):
        status = error.code or 500
        response = respond(status, ERROR_MESSAGES.get(status, error.description or 'Something went wrong.'))
        if status == 429 and getattr(error, 'retry_after', None):
            response[0].headers['Retry-After'] = str(error.retry_after)
        return response

    if not app.testing:  # in tests, let unexpected exceptions propagate so they fail loudly
        @app.errorhandler(Exception)
        def unexpected_error(error):
            log.exception('Unhandled error')
            return respond(500, 'Something went wrong on our side. Please try again; the error has been logged.')


def _register_template_helpers(app, detector):
    app.jinja_env.globals['model_ready'] = lambda: detector.ready
    app.jinja_env.globals['model_status'] = lambda: detector.status
    app.jinja_env.globals['app_version'] = __version__

    @app.context_processor
    def common_context():
        if '_csrf' not in session:
            session['_csrf'] = secrets.token_urlsafe(24)
        key = app.config['GOOGLE_MAPS_BROWSER_KEY']
        return {'csrf_token': session['_csrf'], 'maps_configured': bool(key), 'maps_browser_key': key,
                'is_admin': is_admin()}
