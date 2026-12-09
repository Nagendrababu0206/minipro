"""The upload -> detect -> store -> view path, which had no coverage before."""
import io
import json

import pytest

from parkvision.detector import InvalidImageError
from conftest import StubDetector, png_bytes, sign_in, csrf_token


def upload(client, data=None, name='lot.png'):
    token = csrf_token(client, '/analyze')
    return client.post('/analyze', data={'_csrf': token, 'image': (io.BytesIO(data if data is not None else png_bytes()), name)},
                       content_type='multipart/form-data')


def test_upload_is_analysed_stored_and_viewable(make_app, tmp_path):
    app = make_app(detector=StubDetector())
    client = sign_in(app.test_client())
    response = upload(client)
    assert response.status_code == 302 and '/analysis/' in response.headers['Location']

    page = client.get(response.headers['Location'])
    assert page.status_code == 200 and b'Parking analysis result' in page.data
    (record,) = app.extensions['pv_store'].analyses(_user_id(client))
    assert (record['total_spaces'], record['vacant_spaces'], record['occupied_spaces']) == (10, 6, 4)
    assert record['occupancy_percentage'] == 40.0
    assert (tmp_path / 'uploads' / record['original_image']).is_file()
    assert (tmp_path / 'results' / record['annotated_image']).is_file()


def _user_id(client):
    with client.session_transaction() as sess:
        return sess['user_id']


def test_images_are_private_to_their_owner(make_app):
    app = make_app(detector=StubDetector())
    owner = sign_in(app.test_client(), 'owner')
    upload(owner)
    record = app.extensions['pv_store'].analyses(_user_id(owner))[0]
    original = f"/media/original/{record['original_image']}"
    assert owner.get(original).status_code == 200

    intruder = sign_in(app.test_client(), 'intruder')
    assert intruder.get(original).status_code == 404
    assert intruder.get(f"/analysis/{record['id']}").status_code == 404
    assert make_app(detector=StubDetector()).test_client().get(original).status_code == 302  # signed out


@pytest.mark.parametrize('error, expected', [
    (RuntimeError('boom'), b'Image analysis failed'),
    (InvalidImageError('The uploaded file is not a readable image.'), b'not a readable image'),
    (ValueError('/secret/path/best.pt exploded'), b'Image analysis failed'),
])
def test_failed_analysis_reports_error_and_leaves_no_files(make_app, tmp_path, error, expected):
    client = sign_in(make_app(detector=StubDetector(error=error)).test_client())
    response = upload(client)
    assert response.status_code == 302
    assert expected in client.get(response.headers['Location']).data
    assert list((tmp_path / 'uploads').iterdir()) == []
    assert list((tmp_path / 'results').iterdir()) == []


def test_upload_rejects_unsupported_extension(make_app):
    client = sign_in(make_app(detector=StubDetector()).test_client())
    response = upload(client, name='lot.gif')
    assert b'Upload a JPG or PNG image' in client.get(response.headers['Location']).data


def test_png_disguised_as_jpg_is_rejected(make_app):
    client = sign_in(make_app(detector=StubDetector()).test_client())
    response = upload(client, name='lot.jpg')  # PNG bytes, .jpg name: magic bytes disagree
    assert b'not a readable JPG or PNG image' in client.get(response.headers['Location']).data


def seed_observations(app, client, values):
    for i, value in enumerate(values):
        app.extensions['pv_store'].add_analysis({'id': f'o{i}', 'user_id': _user_id(client), 'occupancy_percentage': value,
                                                 'timestamp': f'2026-01-0{i + 1}T00:00:00+00:00'})


def test_analytics_handles_timezone_aware_past_and_garbage_dates(make_app):
    app = make_app()
    client = sign_in(app.test_client())
    seed_observations(app, client, [10, 20, 30, 40, 50])
    aware = client.get('/analytics?future=2100-01-01T00:00:00%2B00:00')  # used to raise TypeError -> HTTP 500
    assert aware.status_code == 200 and b'Moving-average estimate' in aware.data and b'30.0%' in aware.data
    past = client.get('/analytics?future=2000-01-01T00:00')
    assert past.status_code == 200 and b'Choose a time in the future.' in past.data
    assert client.get('/analytics?future=not-a-date').status_code == 200


def test_analytics_explains_missing_history(make_app):
    app = make_app()
    client = sign_in(app.test_client())
    seed_observations(app, client, [10, 20, 30])
    assert b'Insufficient history' in client.get('/analytics?future=2100-01-01T00:00').data


# ---- Admin overflow form ----

def facility_form(**overrides):
    form = {'name': 'Authorized lot', 'address': '1 Main St', 'latitude': '12.5', 'longitude': '77.5',
            'capacity': '20', 'vacant_spaces': '4', 'operating_status': 'open', 'approved': 'on'}
    form.update(overrides)
    return form


def post_facility(client, **overrides):
    token = csrf_token(client, '/admin/overflow')
    return client.post('/admin/overflow', data={'_csrf': token, **facility_form(**overrides)}, follow_redirects=True)


@pytest.mark.parametrize('overrides', [
    {'price_value': 'nan'}, {'price_value': 'inf'}, {'price_value': '-1'},
    {'latitude': 'nan'}, {'latitude': '91'}, {'longitude': '181'},
    {'capacity': '5', 'vacant_spaces': '6'}, {'capacity': '0'}, {'name': 'x' * 121}, {'name': '   '},
])
def test_admin_form_rejects_invalid_values_and_saves_nothing(make_app, overrides):
    app = make_app(ADMIN_USERNAME='admin')
    client = sign_in(app.test_client(), 'admin')
    response = post_facility(client, **overrides)
    assert b'Enter a name, address, valid coordinates' in response.data
    assert app.extensions['pv_store'].overflow_facilities() == []


def test_admin_form_saves_valid_facility(make_app):
    app = make_app(ADMIN_USERNAME='admin')
    client = sign_in(app.test_client(), 'admin')
    assert b'Overflow facility saved.' in post_facility(client, price_value='12.5').data
    saved = app.extensions['pv_store'].overflow_facilities()[0]
    assert saved['price_value'] == 12.5 and saved['occupancy_updated_at'] and saved['updated_by'] == 'admin'


def test_admin_form_rejects_future_occupancy_timestamp(make_app):
    client = sign_in(make_app(ADMIN_USERNAME='admin').test_client(), 'admin')
    assert b'not in the future' in post_facility(client, occupancy_updated_at='2999-01-01T00:00:00+00:00').data
