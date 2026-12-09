import json
import sqlite3
import threading

import pytest

from parkvision.legacy import import_legacy_json
from parkvision.storage import DuplicateUserError, SqliteStore
from parkvision.util import now


@pytest.fixture
def store(tmp_path):
    return SqliteStore(tmp_path / 'db' / 'p.sqlite3')


def user(name='alice', email=None):
    return {'id': name + '-id', 'username': name, 'email': email or f'{name}@example.com',
            'password_hash': 'h', 'created_at': now()}


def lot(ident='l1', name='Lot'):
    return {'id': ident, 'name': name, 'address': 'a', 'latitude': 1.0, 'longitude': 2.0, 'capacity': 10,
            'timezone': 'UTC', 'notes': '', 'created_at': now(), 'updated_at': now()}


def test_users_are_case_insensitively_unique(store):
    store.add_user(user('Alice'))
    with pytest.raises(DuplicateUserError):
        store.add_user(user('alice', 'other@example.com'))
    with pytest.raises(DuplicateUserError):
        store.add_user({**user('bob'), 'email': 'ALICE@example.com'})
    assert store.user_by_name('ALICE')['username'] == 'Alice' and store.user_count() == 1


def test_concurrent_registrations_create_exactly_one_user(store):
    results = []

    def attempt(i):
        try:
            store.add_user({**user('same'), 'id': f'id{i}'})
            results.append('ok')
        except DuplicateUserError:
            results.append('dup')
    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count('ok') == 1 and results.count('dup') == 7


def test_retention_is_per_owner_and_returns_trimmed_rows(store):
    store.add_user(user('me'))
    store.add_user(user('other'))
    store.add_analysis({'id': 'o1', 'user_id': 'other-id', 'timestamp': now()})
    for i in range(3):
        removed = store.add_analysis({'id': f'm{i}', 'user_id': 'me-id', 'timestamp': now()}, keep=2)
    assert [r['id'] for r in removed] == ['m0']
    assert [r['id'] for r in store.analyses('me-id')] == ['m2', 'm1'] and len(store.analyses('other-id')) == 1


def test_slots_are_stored_separately_and_only_returned_when_full(store):
    store.add_user(user())
    store.add_analysis({'id': 'a', 'user_id': 'alice-id', 'timestamp': now(), 'detected_slots': [{'slot_id': 'P1'}]})
    assert 'detected_slots' not in store.analyses('alice-id')[0]
    assert store.analysis_for_user('a', 'alice-id')['detected_slots'][0]['slot_id'] == 'P1'
    assert store.analysis_for_user('a', 'someone-else') is None


def test_lot_crud_and_cascade(store):
    store.save_lot(lot())
    store.add_api_key({'id': 'k', 'lot_id': 'l1', 'label': 'cam', 'key_hash': 'abc', 'created_at': now()})
    store.add_analysis({'id': 'o', 'user_id': None, 'lot_id': 'l1', 'timestamp': now(), 'annotated_image': 'o.jpg'})
    updated = store.save_lot({**lot(), 'name': 'Renamed', 'created_at': 'ignored'})
    assert updated['name'] == 'Renamed' and updated['created_at'] != 'ignored'
    removed = store.delete_lot('l1')
    assert [r['id'] for r in removed] == ['o'] and store.lots() == [] and store.api_key_by_hash('abc') is None
    assert store.delete_lot('l1') is None


def test_latest_observation_per_lot(store):
    store.save_lot(lot('a', 'A'))
    store.save_lot(lot('b', 'B'))
    for i, ident in enumerate(['a', 'a', 'b', 'a']):
        store.add_analysis({'id': f'o{i}', 'user_id': None, 'lot_id': ident, 'timestamp': now()})
    latest = store.latest_lot_observations()
    assert latest['a']['id'] == 'o3' and latest['b']['id'] == 'o2'


def test_lot_retention_does_not_touch_other_lots(store):
    store.save_lot(lot('a', 'A'))
    store.save_lot(lot('b', 'B'))
    store.add_analysis({'id': 'b0', 'user_id': None, 'lot_id': 'b', 'timestamp': now()}, keep=1)
    for i in range(3):
        store.add_analysis({'id': f'a{i}', 'user_id': None, 'lot_id': 'a', 'timestamp': now()}, keep=1)
    assert len(store.lot_observations('a')) == 1 and len(store.lot_observations('b')) == 1


def test_api_key_claim_is_atomic_and_respects_revocation(store):
    store.save_lot(lot())
    store.add_api_key({'id': 'k', 'lot_id': 'l1', 'label': 'c', 'key_hash': 'h', 'created_at': now()})
    assert store.claim_api_key('k', '2026-01-01T00:00:10+00:00', '2026-01-01T00:00:05+00:00')
    assert not store.claim_api_key('k', '2026-01-01T00:00:12+00:00', '2026-01-01T00:00:07+00:00')  # too soon
    assert store.claim_api_key('k', '2026-01-01T00:00:20+00:00', '2026-01-01T00:00:15+00:00')
    assert store.revoke_api_key('k', 'l1') and not store.claim_api_key('k', '2027-01-01T00:00:00+00:00', '2026-12-31T00:00:00+00:00')
    assert not store.revoke_api_key('k', 'wrong-lot')


def test_schema_version_and_ping(store):
    store.ping()
    with sqlite3.connect(store.path) as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] >= 1
    SqliteStore(store.path)  # reopening an up-to-date database is a no-op


def test_media_visibility_hides_lot_images_from_non_admins(store):
    store.save_lot(lot())
    store.add_user(user())
    store.add_analysis({'id': 'mine', 'user_id': 'alice-id', 'timestamp': now(), 'annotated_image': 'mine.jpg'})
    store.add_analysis({'id': 'cam', 'user_id': None, 'lot_id': 'l1', 'timestamp': now(), 'annotated_image': 'cam.jpg'})
    assert store.media_visible('mine.jpg', 'alice-id') and not store.media_visible('mine.jpg', 'bob-id')
    assert not store.media_visible('cam.jpg', 'alice-id') and store.media_visible('cam.jpg', 'alice-id', include_lots=True)


def test_overflow_roundtrip(store):
    store.save_overflow_facility({'id': 'f', 'name': 'F'})
    store.save_overflow_facility({'id': 'f', 'name': 'F2'})
    assert store.overflow_facilities() == [{'id': 'f', 'name': 'F2'}]
    assert store.delete_overflow_facility('f') and not store.delete_overflow_facility('f')


# ---- legacy JSON import ----

def write_legacy(folder, users=None, analyses=None, facilities=None):
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in (('users.json', users), ('analyses.json', analyses), ('overflow_facilities.json', facilities)):
        if rows is not None:
            (folder / name).write_text(json.dumps(rows))


def test_legacy_import_moves_data_once_and_keeps_files(store, tmp_path):
    legacy = tmp_path / 'legacy'
    write_legacy(legacy, users=[user('old')], analyses=[
        {'id': 'n', 'user_id': 'old-id', 'timestamp': now()}, {'id': 'o', 'user_id': 'old-id', 'timestamp': now()}],
        facilities=[{'id': 'f', 'name': 'F'}])
    assert import_legacy_json(store, legacy) == {'users': 1, 'analyses': 2, 'overflow_facilities': 1}
    assert [a['id'] for a in store.analyses('old-id')] == ['n', 'o']  # newest-first order preserved
    assert (legacy / 'users.json.imported').exists() and not (legacy / 'users.json').exists()
    assert import_legacy_json(store, legacy) == {'users': 0, 'analyses': 0, 'overflow_facilities': 0}


def test_legacy_import_skips_damaged_files_without_touching_them(store, tmp_path):
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    (legacy / 'users.json').write_text('[{"username": "alice"')
    assert import_legacy_json(store, legacy)['users'] == 0
    assert (legacy / 'users.json').read_text() == '[{"username": "alice"'


def test_legacy_import_does_nothing_when_database_already_has_users(store, tmp_path):
    store.add_user(user('existing'))
    write_legacy(tmp_path / 'l', users=[user('old')])
    assert import_legacy_json(store, tmp_path / 'l')['users'] == 0 and (tmp_path / 'l' / 'users.json').exists()
