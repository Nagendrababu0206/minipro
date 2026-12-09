"""Lots, administration, the camera API, health probes, CSV export and the CLI."""
import re

import pytest

from conftest import StubDetector, csrf_token, default_slots, png_bytes, sign_in

ADMIN = 'boss'


@pytest.fixture
def app(make_app):
    return make_app(StubDetector(), ADMIN_USERNAME=ADMIN, API_MIN_INTERVAL_SECONDS=0)


@pytest.fixture
def admin(app):
    return sign_in(app.test_client(), ADMIN)


def lot_form(**over):
    form = {'name': 'North Lot', 'address': '1 Road', 'latitude': '17.4', 'longitude': '78.4', 'capacity': '10',
            'timezone': 'Asia/Kolkata', 'notes': ''}
    form.update(over)
    return form


def add_lot(client, **over):
    token = csrf_token(client, '/admin/lots')
    return client.post('/admin/lots', data={'_csrf': token, **lot_form(**over)}, follow_redirects=True)


def make_lot(app, admin, **over):
    assert b'Lot saved.' in add_lot(admin, **over).data
    name = over.get('name', 'North Lot')
    return [lot for lot in app.extensions['pv_store'].lots() if lot['name'] == name][-1]


def make_key(admin, lot_id):
    token = csrf_token(admin, '/admin/lots')
    page = admin.post(f'/admin/lots/{lot_id}/keys', data={'_csrf': token, 'label': 'gate'})
    assert page.status_code == 200 and page.headers['Cache-Control'] == 'no-store'
    return re.search(rb'id="new-key">(pv_[^<]+)<', page.data).group(1).decode()


def upload(client, lot_id, key=None, image=None, **kw):
    import io
    headers = {'X-API-Key': key} if key else {}
    data = {'image': (io.BytesIO(png_bytes() if image is None else image), 'frame.png')}
    return client.post(f'/api/v1/lots/{lot_id}/observations', data=data, headers=headers,
                       content_type='multipart/form-data', **kw)


# ---- administration ----

def test_non_admin_cannot_manage_lots(app):
    client = sign_in(app.test_client(), 'regular')
    assert client.get('/admin/lots').status_code == 403
    assert client.post('/admin/lots', data={'_csrf': 'x'}).status_code in (400, 403)


@pytest.mark.parametrize('over', [{'latitude': '95'}, {'longitude': 'abc'}, {'name': ' '}, {'capacity': '0'},
                                  {'timezone': 'Nowhere/Land'}, {'latitude': 'nan'}])
def test_invalid_lot_forms_are_rejected(app, admin, over):
    page = add_lot(admin, **over)
    assert b'Lot saved.' not in page.data and app.extensions['pv_store'].lots() == []


def test_lot_can_be_edited_and_deleted(app, admin):
    lot = make_lot(app, admin)
    token = csrf_token(admin, '/admin/lots')
    admin.post('/admin/lots', data={'_csrf': token, 'id': lot['id'], **lot_form(name='Renamed')})
    assert app.extensions['pv_store'].lot(lot['id'])['name'] == 'Renamed'
    admin.post(f'/admin/lots/{lot["id"]}/delete', data={'_csrf': token})
    assert app.extensions['pv_store'].lots() == []
    assert admin.post('/admin/lots/missing/delete', data={'_csrf': token}).status_code == 404


def test_raw_api_key_is_shown_once_and_only_its_hash_is_stored(app, admin):
    lot = make_lot(app, admin)
    key = make_key(admin, lot['id'])
    stored = app.extensions['pv_store'].api_keys(lot['id'])
    assert len(stored) == 1 and key not in repr(stored)
    assert key.encode() not in admin.get('/admin/lots').data


# ---- camera API ----

def test_camera_upload_records_a_fresh_observation(app, admin):
    lot = make_lot(app, admin)
    key = make_key(admin, lot['id'])
    client = app.test_client()
    response = upload(client, lot['id'], key)
    body = response.get_json()
    assert response.status_code == 201 and body['lot']['status'] == 'available' and body['lot']['vacant_spaces'] == 6
    listed = client.get('/api/v1/lots').get_json()['lots'][0]
    assert listed['status'] == 'available' and 'notes' not in listed
    assert client.get(f'/api/v1/lots/{lot["id"]}').get_json()['occupancy_percentage'] == 40.0


def test_camera_upload_does_not_keep_the_original_photo(app, admin, tmp_path):
    lot = make_lot(app, admin)
    upload(app.test_client(), lot['id'], make_key(admin, lot['id']))
    assert list((tmp_path / 'uploads').iterdir()) == []


@pytest.mark.parametrize('key', [None, '', 'pv_wrong'])
def test_camera_upload_needs_a_valid_key(app, admin, key):
    lot = make_lot(app, admin)
    response = upload(app.test_client(), lot['id'], key)
    assert response.status_code == 401 and response.get_json()['error']['status'] == 401


def test_key_is_bound_to_its_own_lot(app, admin):
    first, second = make_lot(app, admin), make_lot(app, admin, name='South Lot')
    assert upload(app.test_client(), second['id'], make_key(admin, first['id'])).status_code == 401


def test_revoked_key_stops_working(app, admin):
    lot = make_lot(app, admin)
    key = make_key(admin, lot['id'])
    key_id = app.extensions['pv_store'].api_keys(lot['id'])[0]['id']
    token = csrf_token(admin, '/admin/lots')
    admin.post(f'/admin/lots/{lot["id"]}/keys/{key_id}/revoke', data={'_csrf': token})
    assert upload(app.test_client(), lot['id'], key).status_code == 401


def test_rate_limit_returns_429_with_retry_after(make_app):
    app = make_app(StubDetector(), ADMIN_USERNAME=ADMIN, API_MIN_INTERVAL_SECONDS=3600)
    admin = sign_in(app.test_client(), ADMIN)
    lot = make_lot(app, admin)
    key = make_key(admin, lot['id'])
    client = app.test_client()
    assert upload(client, lot['id'], key).status_code == 201
    second = upload(client, lot['id'], key)
    assert second.status_code == 429 and int(second.headers['Retry-After']) >= 1
    assert len(app.extensions['pv_store'].lot_observations(lot['id'])) == 1


def test_bad_images_get_json_400_and_are_not_stored(app, admin):
    lot = make_lot(app, admin)
    key = make_key(admin, lot['id'])
    response = upload(app.test_client(), lot['id'], key, image=b'not an image')
    assert response.status_code == 400 and 'readable' in response.get_json()['error']['message']
    assert app.extensions['pv_store'].lot_observations(lot['id']) == []


def test_model_unavailable_returns_503(make_app):
    from parkvision.detector import ModelUnavailable
    app = make_app(StubDetector(error=ModelUnavailable('no weights')), ADMIN_USERNAME=ADMIN, API_MIN_INTERVAL_SECONDS=0)
    admin = sign_in(app.test_client(), ADMIN)
    lot = make_lot(app, admin)
    assert upload(app.test_client(), lot['id'], make_key(admin, lot['id'])).status_code == 503


def test_unknown_lot_is_a_json_404(app):
    response = app.test_client().get('/api/v1/lots/nope')
    assert response.status_code == 404 and response.get_json()['error']['message']


# ---- honest status ----

def test_lot_without_data_is_never_called_available(app, admin):
    make_lot(app, admin)
    lot = app.test_client().get('/api/v1/lots').get_json()['lots'][0]
    assert lot['status'] != 'available' and lot['vacant_spaces'] is None


def test_full_lot_is_reported_full(make_app):
    app = make_app(StubDetector(default_slots(vacant=0, occupied=10)), ADMIN_USERNAME=ADMIN, API_MIN_INTERVAL_SECONDS=0)
    admin = sign_in(app.test_client(), ADMIN)
    lot = make_lot(app, admin)
    upload(app.test_client(), lot['id'], make_key(admin, lot['id']))
    assert app.test_client().get(f'/api/v1/lots/{lot["id"]}').get_json()['status'] == 'full'


# ---- re-routing ----

def test_alternatives_exclude_the_full_lot_and_put_verified_first(make_app):
    full = make_app(StubDetector(default_slots(vacant=0, occupied=10)), ADMIN_USERNAME=ADMIN, API_MIN_INTERVAL_SECONDS=0)
    admin = sign_in(full.test_client(), ADMIN)
    a = make_lot(full, admin, name='A', latitude='17.4000', longitude='78.4000')
    near = make_lot(full, admin, name='Near unknown', latitude='17.4010', longitude='78.4010')
    store = full.extensions['pv_store']
    upload(full.test_client(), a['id'], make_key(admin, a['id']))  # A becomes full
    # a far lot with a fresh reliable "available" reading
    far = make_lot(full, admin, name='Far verified', latitude='17.5000', longitude='78.5000')
    from parkvision.util import now
    store.add_analysis({'id': 'far-obs', 'user_id': None, 'lot_id': far['id'], 'timestamp': now(), 'source': 'camera_api',
                        'total_spaces': 10, 'vacant_spaces': 5, 'occupied_spaces': 5, 'uncertain_spaces': 0,
                        'occupancy_percentage': 50.0})
    data = full.test_client().get(f'/api/v1/lots/{a["id"]}/alternatives').get_json()
    names = [x['name'] for x in data['alternatives']]
    assert names == ['Far verified', 'Near unknown'] and a['name'] not in names
    assert data['alternatives'][0]['verified_available'] and not data['alternatives'][1]['verified_available']
    assert all(x['eta_is_estimate'] and 'google.com/maps/dir' in x['directions_url'] for x in data['alternatives'])
    assert near['id']


@pytest.mark.parametrize('query', ['lat=95&lng=0', 'lat=abc&lng=1', 'lat=1', 'mode=flying', 'limit=x'])
def test_alternatives_validate_input(app, admin, query):
    lot = make_lot(app, admin)
    assert app.test_client().get(f'/api/v1/lots/{lot["id"]}/alternatives?{query}').status_code == 400


# ---- pages ----

def test_lot_pages_render_for_signed_in_users_and_redirect_otherwise(app, admin):
    lot = make_lot(app, admin)
    anon = app.test_client()
    assert anon.get('/lots').status_code == 302 and anon.get(f'/lots/{lot["id"]}').status_code == 302
    user = sign_in(app.test_client(), 'viewer')
    index = user.get('/lots')
    assert index.status_code == 200 and b'North Lot' in index.data and b'find-nearest' in index.data
    page = user.get(f'/lots/{lot["id"]}')
    assert page.status_code == 200 and b'lot_map.js' in page.data and b'get-directions' in page.data
    assert user.get('/lots/missing').status_code == 404 and user.get('/dashboard').status_code == 200


def test_maps_key_only_appears_when_configured(make_app):
    app = make_app(StubDetector(), ADMIN_USERNAME=ADMIN, GOOGLE_MAPS_BROWSER_KEY='browser-key-123')
    admin = sign_in(app.test_client(), ADMIN)
    lot = make_lot(app, admin)
    assert b'browser-key-123' in admin.get(f'/lots/{lot["id"]}').data


def test_lot_json_in_page_cannot_break_out_of_its_script_tag(app, admin):
    lot = make_lot(app, admin, name='</script><script>alert(1)</script>')
    body = admin.get(f'/lots/{lot["id"]}').data
    assert b'</script><script>alert(1)' not in body


def test_lot_images_are_only_served_to_admins(app, admin):
    lot = make_lot(app, admin)
    upload(app.test_client(), lot['id'], make_key(admin, lot['id']))
    image = app.extensions['pv_store'].lot_observations(lot['id'])[0]['annotated_image']
    assert admin.get(f'/media/result/{image}').status_code == 200
    assert sign_in(app.test_client(), 'viewer').get(f'/media/result/{image}').status_code == 404


def test_admin_can_record_an_observation_from_the_page(app, admin):
    import io
    lot = make_lot(app, admin)
    token = csrf_token(admin, f'/lots/{lot["id"]}')
    page = admin.post(f'/lots/{lot["id"]}/observe', data={'_csrf': token, 'image': (io.BytesIO(png_bytes()), 'a.png')},
                      content_type='multipart/form-data', follow_redirects=True)
    assert b'Observation recorded.' in page.data
    viewer = sign_in(app.test_client(), 'viewer')
    assert viewer.post(f'/lots/{lot["id"]}/observe', data={'_csrf': csrf_token(viewer, '/dashboard')}).status_code == 403


# ---- CSV ----

def test_csv_export_has_rows_and_neutralises_formulas(app, admin):
    lot = make_lot(app, admin, name='=HYPERLINK("x")')
    upload(app.test_client(), lot['id'], make_key(admin, lot['id']))
    response = admin.get(f'/lots/{lot["id"]}/export.csv')
    lines = response.get_data(as_text=True).strip().splitlines()
    assert response.mimetype == 'text/csv' and len(lines) == 2 and lines[0].startswith('timestamp_utc')
    assert '"\'=HYPERLINK' in lines[1] or "'=HYPERLINK" in lines[1]
    assert 'attachment' in response.headers['Content-Disposition']


# ---- health, errors, headers, CLI ----

def test_health_endpoints(app):
    client = app.test_client()
    assert client.get('/healthz').get_json()['status'] == 'ok'
    ready = client.get('/readyz')
    assert ready.status_code == 200 and ready.get_json()['checks']['database'] == 'ok'


def test_readyz_is_503_when_model_is_required_but_missing(make_app):
    class NotReady(StubDetector):
        ready = False
    app = make_app(NotReady())
    app.config['REQUIRE_MODEL'] = True
    assert app.test_client().get('/readyz').status_code == 503


def test_api_errors_are_json_and_html_errors_are_pages(app):
    client = app.test_client()
    assert client.get('/api/nothing').get_json()['error']['status'] == 404
    assert client.delete('/api/v1/lots').status_code == 405 and client.delete('/api/v1/lots').is_json
    assert b'<html' in client.get('/nope').data.lower()


def test_request_id_header_is_echoed_or_generated(app):
    client = app.test_client()
    assert client.get('/healthz', headers={'X-Request-ID': 'abc-123'}).headers['X-Request-ID'] == 'abc-123'
    assert len(client.get('/healthz', headers={'X-Request-ID': 'bad id!'}).headers['X-Request-ID']) == 16


def test_logout_requires_post_and_csrf(app):
    client = sign_in(app.test_client(), 'viewer')
    assert client.get('/logout').status_code == 405
    assert client.post('/logout').status_code == 400
    assert client.post('/logout', data={'_csrf': csrf_token(client, '/dashboard')}).status_code == 302
    assert client.get('/dashboard').status_code == 302


def test_seed_demo_creates_labelled_lots_with_history_and_is_idempotent(app):
    runner = app.test_cli_runner()
    assert 'Seeded 3' in runner.invoke(args=['seed-demo']).output
    assert 'nothing to do' in runner.invoke(args=['seed-demo']).output
    store = app.extensions['pv_store']
    assert all(l['name'].startswith('DEMO') for l in store.lots()) and len(store.lots()) == 3
    assert len(store.lot_observations(store.lots()[0]['id'])) > 100
    statuses = {l['status'] for l in app.test_client().get('/api/v1/lots').get_json()['lots']}
    assert statuses <= {'available', 'full'} and statuses


def test_create_user_cli(app):
    runner = app.test_cli_runner()
    result = runner.invoke(args=['create-user', 'cliuser', '--email', 'c@example.com', '--password', 'long-password-1'])
    assert result.exit_code == 0, result.output
    assert app.extensions['pv_store'].user_by_name('cliuser')
    assert runner.invoke(args=['create-user', 'cliuser', '--email', 'c@example.com', '--password', 'long-password-1']).exit_code != 0
