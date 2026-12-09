import pytest

from parkvision import ConfigError, create_app
from conftest import PASSWORD, csrf_token, login, register, sign_in
from parkvision.security import LoginThrottle, safe_next_url


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# ---- LoginThrottle (pure unit tests, no web server) ----

def test_throttle_blocks_at_limit_and_recovers_after_window():
    clock = FakeClock()
    throttle = LoginThrottle(max_failures=3, window_seconds=60, clock=clock)
    for _ in range(2):
        throttle.record_failure('k')
    assert not throttle.is_blocked('k')
    throttle.record_failure('k')
    assert throttle.is_blocked('k') and 0 < throttle.retry_after('k') <= 61
    clock.now += 61
    assert not throttle.is_blocked('k') and throttle.retry_after('k') == 0


def test_throttle_keys_are_independent_and_reset_clears():
    throttle = LoginThrottle(max_failures=2, window_seconds=60, clock=FakeClock())
    throttle.record_failure('a'); throttle.record_failure('a')
    assert throttle.is_blocked('a') and not throttle.is_blocked('b')
    throttle.reset('a')
    assert not throttle.is_blocked('a')


def test_throttle_memory_is_bounded():
    throttle = LoginThrottle(max_failures=2, window_seconds=60, clock=FakeClock())
    throttle.MAX_TRACKED_KEYS = 5
    for i in range(50):
        throttle.record_failure(f'identity-{i}')
    assert len(throttle._failures) <= 5


@pytest.mark.parametrize('target', [
    'https://evil.example/x', '//evil.example', '/\\evil.example', 'javascript:alert(1)',
    '', None, 'dashboard', '/ok\r\nSet-Cookie: x=1'])
def test_safe_next_url_rejects_unsafe_targets(target):
    assert safe_next_url(target, '/fallback') == '/fallback'


@pytest.mark.parametrize('target', ['/analyze', '/analysis/abc123', '/history?page=2'])
def test_safe_next_url_accepts_same_site_paths(target):
    assert safe_next_url(target, '/fallback') == target


# ---- Through the Flask app ----

def test_login_locks_out_repeated_failures_even_with_correct_password(make_app):
    client = make_app().test_client()
    register(client)
    token = csrf_token(client, '/login')
    for _ in range(8):
        response = client.post('/login', data={'_csrf': token, 'identity': 'driver', 'password': 'wrong-guess'})
        assert response.status_code == 200
    locked = client.post('/login', data={'_csrf': token, 'identity': 'driver', 'password': PASSWORD})
    assert locked.status_code == 429 and b'Too many failed' in locked.data
    assert client.get('/dashboard').status_code == 302  # the correct password did not sign us in


def test_lockout_is_per_account_not_global(make_app):
    client = make_app().test_client()
    register(client, 'victim')
    register(client, 'other')
    token = csrf_token(client, '/login')
    for _ in range(8):
        client.post('/login', data={'_csrf': token, 'identity': 'victim', 'password': 'wrong-guess'})
    assert login(client, 'other').status_code == 302


def test_login_returns_to_requested_page(make_app):
    client = make_app().test_client()
    register(client)
    redirect = client.get('/analyze')
    assert redirect.status_code == 302 and redirect.headers['Location'].endswith('/login?next=/analyze')
    assert login(client, path='/login?next=/analyze').headers['Location'].endswith('/analyze')


def test_login_ignores_external_next_target(make_app):
    client = make_app().test_client()
    register(client)
    location = login(client, path='/login?next=https://evil.example/').headers['Location']
    assert 'evil.example' not in location and location.endswith('/dashboard')


def test_responses_carry_security_headers(make_app):
    response = make_app().test_client().get('/login')
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert response.headers['X-Frame-Options'] == 'DENY'


def test_non_admin_cannot_open_overflow_admin(make_app):
    client = sign_in(make_app(ADMIN_USERNAME='boss').test_client(), 'regular')
    assert client.get('/admin/overflow').status_code == 403


def test_invalid_confidence_environment_value_fails_clearly(tmp_path):
    for bad in ('abc', '1.5', '-0.1'):
        with pytest.raises(ConfigError, match='PARKVISION_CONFIDENCE'):
            create_app({'TESTING': True, 'SECRET_KEY': 's', 'DATA_DIR': tmp_path / 'd',
                        'UPLOAD_DIR': tmp_path / 'u', 'RESULT_DIR': tmp_path / 'r',
                        'WEIGHTS': str(tmp_path / 'missing.pt')}, env={'PARKVISION_CONFIDENCE': bad})


# ---- findings from the independent audit ----

def test_admin_username_cannot_be_claimed_through_open_registration(make_app):
    app = make_app(ADMIN_USERNAME='boss')
    client = app.test_client()
    page = client.post('/register', data={'_csrf': csrf_token(client, '/register'), 'username': 'BOSS',
                                          'email': 'x@example.com', 'password': PASSWORD})
    assert page.status_code == 200 and b'reserved' in page.data
    assert app.extensions['pv_store'].user_count() == 0


def test_username_containing_at_sign_is_rejected_and_email_login_wins(make_app):
    app = make_app()
    client = app.test_client()
    page = client.post('/register', data={'_csrf': csrf_token(client, '/register'), 'username': 'victim@e.com',
                                          'email': 'evil@e.com', 'password': PASSWORD})
    assert b'no @' in page.data and app.extensions['pv_store'].user_count() == 0
    # An older account whose username looks like another user's email must not capture that user's sign-in.
    from werkzeug.security import generate_password_hash
    store = app.extensions['pv_store']
    for ident, name, email in (('1', 'victim@e.com', 'evil@e.com'), ('2', 'victim', 'victim@e.com')):
        store.add_user({'id': ident, 'username': name, 'email': email, 'created_at': '',
                        'password_hash': generate_password_hash(PASSWORD)})
    client.post('/login', data={'_csrf': csrf_token(client, '/login'), 'identity': 'victim@e.com', 'password': PASSWORD})
    with client.session_transaction() as sess:
        assert sess['user_id'] == '2'


def test_unknown_post_path_is_404_not_a_csrf_400(make_app):
    client = make_app().test_client()
    assert client.post('/api/v1/nope').status_code == 404 and client.post('/nope').status_code == 404


def test_extreme_analytics_dates_do_not_crash(make_app):
    client = sign_in(make_app().test_client())
    for value in ('9999-12-31T23:59:59-12:00', '0001-01-01T00:00:00+14:00', 'garbage'):
        assert client.get('/analytics', query_string={'future': value}).status_code == 200


def test_huge_capacity_is_rejected_cleanly(make_app):
    app = make_app(ADMIN_USERNAME='boss')
    client = sign_in(app.test_client(), 'boss')
    page = client.post('/admin/lots', data={'_csrf': csrf_token(client, '/admin/lots'), 'name': 'L', 'address': 'a',
                                            'latitude': '1', 'longitude': '2', 'capacity': str(10 ** 30)}, follow_redirects=True)
    assert page.status_code == 200 and app.extensions['pv_store'].lots() == []


def test_csv_download_name_is_ascii_for_non_latin_lot_names(make_app):
    app = make_app(ADMIN_USERNAME='boss')
    client = sign_in(app.test_client(), 'boss')
    client.post('/admin/lots', data={'_csrf': csrf_token(client, '/admin/lots'), 'name': '停车场 Café', 'address': 'a',
                                     'latitude': '1', 'longitude': '2'})
    lot = app.extensions['pv_store'].lots()[0]
    disposition = client.get(f'/lots/{lot["id"]}/export.csv').headers['Content-Disposition']
    disposition.encode('latin-1')  # would raise UnicodeEncodeError under a real WSGI server
    assert 'caf' in disposition
