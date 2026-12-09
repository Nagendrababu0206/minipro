"""Environment-driven configuration with validation.

Every setting has a safe development default. In production
(``PARKVISION_ENV=production``) the app refuses to start without a strong
``PARKVISION_SECRET`` so sessions can never be signed with a throw-away key.
"""
import os
import secrets
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parent.parent
ENVIRONMENTS = ('development', 'production', 'testing')
MIN_PRODUCTION_SECRET_LENGTH = 32
MAX_UPLOAD_BYTES = 8 * 1024 * 1024


class ConfigError(ValueError):
    """Raised at start-up when an environment variable has an unusable value."""


def _number(env, name, default, cast, minimum=None, maximum=None):
    raw = (env.get(name) or '').strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        raise ConfigError(f'{name} must be a number, got {raw!r}.') from None
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise ConfigError(f'{name} must be between {minimum} and {maximum}, got {raw!r}.')
    return value


def _flag(env, name, default):
    raw = (env.get(name) or '').strip().lower()
    if not raw:
        return default
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    raise ConfigError(f'{name} must be 1 or 0, got {raw!r}.')


def validate_timezone(name):
    """Return ``name`` if it is a known IANA timezone, else raise ValueError."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f'Unknown timezone {name!r}. Use an IANA name such as "Asia/Kolkata" or "UTC".') from None
    return name


def load_config(env=None, overrides=None):
    """Build the Flask config dict from ``env`` (defaults to ``os.environ``).

    ``overrides`` (used by tests) are applied last. Supplying ``SECRET_KEY``
    there satisfies the production-secret requirement.
    """
    env = os.environ if env is None else env
    overrides = overrides or {}
    environment = (env.get('PARKVISION_ENV') or 'development').strip().lower()
    if environment not in ENVIRONMENTS:
        raise ConfigError(f'PARKVISION_ENV must be one of {", ".join(ENVIRONMENTS)}, got {environment!r}.')
    production = environment == 'production'

    secret = (env.get('PARKVISION_SECRET') or '').strip()
    secret_generated = False
    if 'SECRET_KEY' not in overrides:
        if production and len(secret) < MIN_PRODUCTION_SECRET_LENGTH:
            raise ConfigError(
                f'PARKVISION_SECRET must be set to at least {MIN_PRODUCTION_SECRET_LENGTH} characters in production. '
                'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"')
        if not secret:
            secret, secret_generated = secrets.token_hex(32), True

    data_dir = Path(env.get('PARKVISION_DATA_DIR') or ROOT / 'data')
    default_tz = (env.get('PARKVISION_DEFAULT_TIMEZONE') or 'UTC').strip()
    try:
        validate_timezone(default_tz)
    except ValueError as exc:
        raise ConfigError(f'PARKVISION_DEFAULT_TIMEZONE: {exc}') from None

    config = {
        'ENVIRONMENT': environment,
        'IS_PRODUCTION': production,
        'SECRET_KEY': secret,
        'SECRET_KEY_GENERATED': secret_generated,
        'MAX_CONTENT_LENGTH': MAX_UPLOAD_BYTES,
        'DATA_DIR': data_dir,
        'UPLOAD_DIR': Path(env.get('PARKVISION_UPLOAD_DIR') or ROOT / 'uploads'),
        'RESULT_DIR': Path(env.get('PARKVISION_RESULT_DIR') or ROOT / 'results'),
        'WEIGHTS': env.get('PARKVISION_WEIGHTS') or str(ROOT / 'models' / 'best.pt'),
        'CONFIDENCE': _number(env, 'PARKVISION_CONFIDENCE', .35, float, 0.0, 1.0),
        'REQUIRE_MODEL': _flag(env, 'PARKVISION_REQUIRE_MODEL', False),
        'GOOGLE_MAPS_BROWSER_KEY': (env.get('GOOGLE_MAPS_BROWSER_KEY') or '').strip(),
        'ADMIN_USERNAME': (env.get('PARKVISION_ADMIN_USERNAME') or '').strip(),
        'OCCUPANCY_MAX_AGE_SECONDS': _number(env, 'PARKVISION_OCCUPANCY_MAX_AGE_SECONDS', 900, int, 1),
        'DEFAULT_TIMEZONE': default_tz,
        'ANALYSES_PER_USER': _number(env, 'PARKVISION_ANALYSES_PER_USER', 500, int, 1),
        'LOT_OBSERVATIONS_KEEP': _number(env, 'PARKVISION_LOT_OBSERVATIONS_KEEP', 2000, int, 10),
        'API_MIN_INTERVAL_SECONDS': _number(env, 'PARKVISION_API_MIN_INTERVAL_SECONDS', 5.0, float, 0.0),
        'TRUSTED_PROXY_HOPS': _number(env, 'PARKVISION_TRUSTED_PROXIES', 0, int, 0, 5),
        'LOG_LEVEL': (env.get('PARKVISION_LOG_LEVEL') or 'INFO').strip().upper(),
        'SESSION_COOKIE_HTTPONLY': True,
        'SESSION_COOKIE_SAMESITE': 'Lax',
        'SESSION_COOKIE_SECURE': _flag(env, 'PARKVISION_SECURE_COOKIE', production),
        'PERMANENT_SESSION_LIFETIME': timedelta(hours=_number(env, 'PARKVISION_SESSION_HOURS', 12, int, 1, 24 * 30)),
    }
    config.update(overrides)
    # The database follows DATA_DIR unless it was set explicitly (env var or override).
    if 'DATABASE_PATH' not in overrides:
        config['DATABASE_PATH'] = Path(env.get('PARKVISION_DATABASE') or Path(config['DATA_DIR']) / 'parkvision.sqlite3')
    return config


def load_dotenv(path=None, environ=None):
    """Load ``KEY=VALUE`` lines from a ``.env`` file into the environment (never overriding real variables).

    A tiny reader on purpose: no extra dependency, and it is only called by the entry points
    (``app.py``, ``wsgi.py``, ``serve.py``), never by ``create_app``, so tests stay isolated.
    """
    environ = os.environ if environ is None else environ
    path = Path(path) if path else ROOT / '.env'
    try:
        lines = path.read_text(encoding='utf-8-sig').splitlines()
    except OSError:
        return 0
    loaded = 0
    for line in lines:
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        if key and key not in environ:
            environ[key] = value
            loaded += 1
    return loaded
