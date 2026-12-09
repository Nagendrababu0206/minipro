"""Liveness and readiness probes for load balancers, Docker and uptime monitors."""
from flask import Blueprint, current_app, jsonify

from .. import __version__

bp = Blueprint('health', __name__)


@bp.get('/healthz')
def liveness():
    """The process is up and able to answer. Never touches the database."""
    return jsonify({'status': 'ok', 'version': __version__})


@bp.get('/readyz')
def readiness():
    """Ready to serve: the database answers and, if required, the model is loaded."""
    detector = current_app.extensions['pv_detector']
    checks = {'database': 'ok', 'model': 'ready' if detector.ready else 'not_loaded'}
    healthy = True
    try:
        current_app.extensions['pv_store'].ping()
    except Exception:
        current_app.logger.exception('Readiness check: database unavailable')
        checks['database'] = 'unavailable'
        healthy = False
    if current_app.config['REQUIRE_MODEL'] and not detector.ready:
        healthy = False
    return jsonify({'status': 'ready' if healthy else 'unavailable', 'version': __version__, 'checks': checks}), \
        200 if healthy else 503
