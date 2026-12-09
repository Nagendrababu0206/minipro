"""Shared test helpers: an app factory, a YOLO-free stub detector and sign-in utilities."""
import re

import cv2
import numpy as np
import pytest

from parkvision import create_app
from parkvision.occupancy import summarize

PASSWORD = 'long-password-1'


class StubDetector:
    """Stands in for ParkingDetector so tests never need YOLO or model weights."""
    ready = True
    status = 'Stub detector'

    def __init__(self, slots=None, error=None):
        self.slots = slots if slots is not None else default_slots()
        self.error = error

    def analyze(self, path, out_path):
        if self.error:
            raise self.error
        cv2.imwrite(str(out_path), cv2.imread(str(path)))
        return summarize(self.slots)


def default_slots(vacant=6, occupied=4):
    """Ten classified bays: enough to clear the 8-bay reliability minimum."""
    states = ['VACANT'] * vacant + ['OCCUPIED'] * occupied
    return [{'slot_id': f'P{i + 1:02d}', 'bbox': [i * 10, 0, i * 10 + 8, 20],
             'classification': state, 'confidence': round(.9 - i * .01, 2), 'recommended': state == 'VACANT'}
            for i, state in enumerate(states)]


def png_bytes(width=40, height=30):
    ok, encoded = cv2.imencode('.png', np.full((height, width, 3), 200, np.uint8))
    assert ok
    return encoded.tobytes()


def csrf_token(client, path):
    page = client.get(path)
    assert page.status_code == 200
    return re.search(rb'name="_csrf" value="([^"]+)"', page.data).group(1).decode()


def register(client, username='driver', password=PASSWORD):
    admin = client.application.config['ADMIN_USERNAME']
    if admin and username.casefold() == admin.casefold():  # reserved name: create it the way the CLI does
        from werkzeug.security import generate_password_hash
        from parkvision.util import now
        client.application.extensions['pv_store'].add_user({
            'id': 'admin-' + username, 'username': username, 'email': f'{username}@example.com',
            'password_hash': generate_password_hash(password), 'created_at': now()})
        return
    client.post('/register', data={'_csrf': csrf_token(client, '/register'), 'username': username,
                                   'email': f'{username}@example.com', 'password': password})


def login(client, username='driver', password=PASSWORD, path='/login'):
    return client.post(path, data={'_csrf': csrf_token(client, path), 'identity': username, 'password': password})


def sign_in(client, username='driver', password=PASSWORD):
    register(client, username, password)
    response = login(client, username, password)
    assert response.status_code == 302
    return client


@pytest.fixture
def make_app(tmp_path):
    def factory(detector=None, **config):
        settings = {'TESTING': True, 'SECRET_KEY': 'test-secret', 'DATA_DIR': tmp_path / 'data',
                    'UPLOAD_DIR': tmp_path / 'uploads', 'RESULT_DIR': tmp_path / 'results',
                    'WEIGHTS': str(tmp_path / 'missing.pt')}
        settings.update(config)
        return create_app(settings, detector=detector)
    return factory
