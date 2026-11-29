import sys
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from alternatives import parse_timestamp
from detector import ModelUnavailable, ParkingDetector
from occupancy import summarize
from storage import JsonStore


# ---- JsonStore: never silently destroy a damaged file ----

def test_write_after_corruption_keeps_a_backup_instead_of_wiping_data(tmp_path):
    store = JsonStore(tmp_path)
    (tmp_path / 'users.json').write_text('[{"username": "alice"')  # truncated JSON
    assert store.users() == []  # reads still look empty...
    assert (tmp_path / 'users.json').read_text() == '[{"username": "alice"'  # ...and do not touch the file

    store.add_user({'username': 'bob'})
    assert [u['username'] for u in store.users()] == ['bob']
    (backup,) = tmp_path.glob('users.json.corrupt-*')
    assert backup.read_text() == '[{"username": "alice"'  # the original bytes are recoverable


def test_non_list_json_is_also_quarantined(tmp_path):
    store = JsonStore(tmp_path)
    (tmp_path / 'analyses.json').write_text('{"not": "a list"}')
    store.add_analysis({'id': 'a', 'user_id': 'u'})
    assert len(list(tmp_path.glob('analyses.json.corrupt-*'))) == 1


def test_healthy_file_is_never_quarantined(tmp_path):
    store = JsonStore(tmp_path)
    store.add_user({'username': 'a'})
    store.add_user({'username': 'b'})
    assert len(store.users()) == 2 and list(tmp_path.glob('*.corrupt-*')) == []


def test_retention_returns_only_the_owners_oldest_rows(tmp_path):
    store = JsonStore(tmp_path)
    store.add_analysis({'id': 'other', 'user_id': 'o'})
    for i in range(3):
        removed = store.add_analysis({'id': f'm{i}', 'user_id': 'me'}, keep=2)
    assert [r['id'] for r in removed] == ['m0']
    assert [r['id'] for r in store.analyses('me')] == ['m2', 'm1'] and len(store.analyses('o')) == 1


# ---- summarize ----

def test_summarize_ranks_vacant_by_confidence_and_keeps_ties_in_order():
    slots = [{'slot_id': 'P01', 'classification': 'VACANT', 'confidence': .5},
             {'slot_id': 'P02', 'classification': 'VACANT', 'confidence': .9},
             {'slot_id': 'P03', 'classification': 'VACANT', 'confidence': .5},
             {'slot_id': 'P04', 'classification': 'OCCUPIED', 'confidence': .99}]
    assert [r['slot_id'] for r in summarize(slots)['recommendations']] == ['P02', 'P01', 'P03']


def test_summarize_tolerates_missing_confidence_and_unknown_states():
    result = summarize([{'slot_id': 'P01', 'classification': 'MYSTERY'}, {'slot_id': 'P02', 'classification': 'VACANT'}])
    assert (result['uncertain_spaces'], result['vacant_spaces'], result['average_confidence']) == (1, 1, 0.0)
    assert result['vacancy_percentage'] == 100.0 and result['occupancy_percentage'] == 0.0


def test_parse_timestamp_handles_z_naive_and_garbage():
    assert parse_timestamp('2026-10-11T12:00:00Z').utcoffset().total_seconds() == 0
    assert parse_timestamp('2026-10-11T12:00:00').tzinfo is not None
    assert parse_timestamp('nope') is None and parse_timestamp(None) is None


# ---- ParkingDetector with a fake ultralytics module (no real model needed) ----

def make_box(class_id, confidence, coords):
    return SimpleNamespace(cls=SimpleNamespace(item=lambda: class_id), conf=SimpleNamespace(item=lambda: confidence),
                           xyxy=[SimpleNamespace(tolist=lambda: list(coords))])


def install_fake_yolo(monkeypatch, names, boxes=(), fail=None):
    class FakeYOLO:
        def __init__(self, path):
            if fail:
                raise fail
            self.names = names

        def predict(self, **kwargs):
            return [SimpleNamespace(boxes=list(boxes))]

    monkeypatch.setitem(sys.modules, 'ultralytics', SimpleNamespace(YOLO=FakeYOLO))


@pytest.fixture
def weights(tmp_path):
    path = tmp_path / 'best.pt'
    path.write_bytes(b'not a real checkpoint')
    return path


def test_detector_without_weights_is_not_ready_and_refuses_to_analyze(tmp_path):
    detector = ParkingDetector(tmp_path / 'missing.pt')
    assert not detector.ready and 'not found' in detector.status
    with pytest.raises(ModelUnavailable):
        detector.analyze(tmp_path / 'a.png', tmp_path / 'out.jpg')


def test_detector_accepts_vacant_occupied_checkpoint(monkeypatch, weights):
    install_fake_yolo(monkeypatch, {0: 'Vacant', 1: 'Occupied'})
    detector = ParkingDetector(weights)
    assert detector.ready and 'Loaded custom weights' in detector.status


def test_detector_rejects_generic_coco_weights(monkeypatch, weights):
    install_fake_yolo(monkeypatch, {0: 'person', 2: 'car'})
    detector = ParkingDetector(weights)
    assert not detector.ready and 'generic COCO' in detector.status


def test_detector_reports_load_failure_without_crashing(monkeypatch, weights):
    install_fake_yolo(monkeypatch, {}, fail=RuntimeError('corrupt checkpoint'))
    detector = ParkingDetector(weights)
    assert not detector.ready and 'Could not load checkpoint (RuntimeError)' in detector.status


def test_detector_dedupes_boxes_classifies_and_annotates(monkeypatch, weights, tmp_path):
    boxes = [make_box(0, .91, [10, 10, 60, 60]),      # vacant
             make_box(1, .80, [11, 11, 61, 61]),      # same bay, competing class -> dropped (IoU > .75)
             make_box(1, .70, [100, 10, 150, 60]),    # occupied
             make_box(2, .60, [10, 100, 60, 150])]    # class outside vacant/occupied -> UNCERTAIN
    install_fake_yolo(monkeypatch, {0: 'vacant', 1: 'occupied', 2: 'mystery'}, boxes)
    detector = ParkingDetector(weights)
    source, annotated = tmp_path / 'in.png', tmp_path / 'sub' / 'out.jpg'
    cv2.imwrite(str(source), np.full((200, 200, 3), 255, np.uint8))

    result = detector.analyze(source, annotated)

    assert [s['slot_id'] for s in result['detected_slots']] == ['P01', 'P02', 'P03']
    assert (result['vacant_spaces'], result['occupied_spaces'], result['uncertain_spaces']) == (1, 1, 1)
    assert result['occupancy_percentage'] == 50.0  # the uncertain bay is excluded
    assert [r['slot_id'] for r in result['recommendations']] == ['P01']
    drawn = cv2.imread(str(annotated))
    assert drawn is not None and drawn.shape == (200, 200, 3) and not (drawn == 255).all()  # boxes were painted


def test_detector_raises_value_error_for_unreadable_image(monkeypatch, weights, tmp_path):
    install_fake_yolo(monkeypatch, {0: 'vacant', 1: 'occupied'})
    bad = tmp_path / 'bad.png'
    bad.write_bytes(b'garbage')
    with pytest.raises(ValueError, match='not a readable image'):
        ParkingDetector(weights).analyze(bad, tmp_path / 'out.jpg')
