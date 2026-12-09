import struct
import zlib

import pytest

from parkvision.geo import (bearing_degrees, compass_point, estimate_minutes, google_directions_url, haversine_m,
                            osm_directions_url, valid_point)
from parkvision.imaging import MAX_IMAGE_PIXELS, check_image_file, image_dimensions
from parkvision.nearby import lot_snapshot, overflow_snapshot, rank_alternatives
from parkvision.patterns import best_and_busiest, hour_label, hourly_profile, sparkline_points
from parkvision.util import now


# ---- geo ----

def test_haversine_known_distance_and_symmetry():
    d = haversine_m(17.385, 78.4867, 17.4435, 78.3772)
    assert 13_200 < d < 13_450 and d == pytest.approx(haversine_m(17.4435, 78.3772, 17.385, 78.4867))
    assert haversine_m(1, 1, 1, 1) == 0


@pytest.mark.parametrize('bad', [(91, 0), (0, 181), (float('nan'), 0), (None, 0), ('x', 0), (True, 1), (0, float('inf'))])
def test_valid_point_rejects_bad_values(bad):
    assert not valid_point(*bad)


def test_valid_point_accepts_numeric_strings():
    assert valid_point('17.4', '78.4') and valid_point(-90, 180)


def test_bearing_and_compass():
    assert bearing_degrees(0, 0, 1, 0) == pytest.approx(0) and bearing_degrees(0, 0, 0, 1) == pytest.approx(90)
    assert [compass_point(d) for d in (0, 44, 90, 180, 270, 359.9)] == ['N', 'NE', 'E', 'S', 'W', 'N']


def test_estimates_scale_with_mode_and_never_return_zero():
    assert estimate_minutes(10_000, 'walking') > estimate_minutes(10_000, 'bicycling') > estimate_minutes(10_000, 'driving')
    assert estimate_minutes(0, 'driving') >= 1 and estimate_minutes(1000, 'unknown-mode') == estimate_minutes(1000, 'driving')


def test_directions_urls_are_well_formed():
    url = google_directions_url((1.5, 2.5), (3, 4), 'walking')
    assert url.startswith('https://www.google.com/maps/dir/?api=1') and 'travelmode=walking' in url and 'origin=3.000000,4.000000' in url
    assert 'origin' not in google_directions_url((1.5, 2.5), None, 'driving')
    assert 'travelmode=driving' in google_directions_url((1.5, 2.5), None, 'junk')
    assert osm_directions_url((1.5, 2.5), (3, 4), 'walking').startswith('https://www.openstreetmap.org/directions')


# ---- nearby ----

def cand(ref, name, lat, lng, status='available', reliable=True):
    return {'ref': ref, 'name': name, 'latitude': lat, 'longitude': lng, 'status': status, 'reliable': reliable}


def test_ranking_prefers_verified_then_nearest_and_drops_unusable():
    origin = (17.4, 78.4)
    ranked = rank_alternatives(origin, [
        cand('lot:full', 'Full', 17.4001, 78.4001, 'full'),
        cand('lot:closed', 'Closed', 17.4001, 78.4002, 'closed'),
        cand('lot:unk', 'Unknown near', 17.401, 78.401, 'unavailable', False),
        cand('lot:far', 'Verified far', 17.45, 78.45),
        cand('lot:mid', 'Verified mid', 17.42, 78.42),
        cand('lot:self', 'Self', 17.4, 78.4)], exclude_ref='lot:self')
    assert [r['name'] for r in ranked] == ['Verified mid', 'Verified far', 'Unknown near']
    assert ranked[0]['verified_available'] and not ranked[2]['verified_available']
    assert all(r['eta_is_estimate'] for r in ranked)


def test_ranking_skips_places_without_coordinates_and_honours_limit():
    items = [cand('a', 'A', None, None), cand('b', 'B', 17.41, 78.41), cand('c', 'C', 17.42, 78.42)]
    assert [r['name'] for r in rank_alternatives((17.4, 78.4), items, limit=1)] == ['B']
    assert rank_alternatives((17.4, 78.4), items, limit=0) == []


def test_snapshots_expose_honest_status():
    lot = {'id': 'l', 'name': 'L', 'address': 'a', 'latitude': 1, 'longitude': 2, 'capacity': 10, 'timezone': 'UTC'}
    assert lot_snapshot(lot, None, 900)['status'] == 'unavailable'
    fresh = {'timestamp': now(), 'total_spaces': 10, 'vacant_spaces': 0, 'occupied_spaces': 10, 'uncertain_spaces': 0}
    assert lot_snapshot(lot, fresh, 900)['status'] == 'full'
    old = {**fresh, 'timestamp': '2020-01-01T00:00:00+00:00', 'vacant_spaces': 5, 'occupied_spaces': 5}
    assert lot_snapshot(lot, old, 900)['status'] == 'stale'
    weak = {**fresh, 'total_spaces': 3, 'vacant_spaces': 3, 'occupied_spaces': 0}
    assert lot_snapshot(lot, weak, 900)['status'] == 'unavailable'
    facility = {'id': 'f', 'name': 'F', 'latitude': 1, 'longitude': 2, 'approved': True, 'vacant_spaces': 3,
                'occupancy_updated_at': now()}
    assert overflow_snapshot(facility, 900)['status'] == 'available'


# ---- patterns ----

def obs(day, hour, pct):
    return {'timestamp': f'2026-01-{day:02d}T{hour:02d}:00:00+00:00', 'occupancy_percentage': pct}


def test_best_and_busiest_need_minimum_samples_and_missing_values_are_ignored():
    data = [obs(d, 6, 20) for d in (1, 2, 3)] + [obs(d, 12, 80) for d in (1, 2, 3)] + [obs(1, 9, 50), obs(2, 9, None)]
    profile = hourly_profile(data, 'UTC')
    assert len(profile) == 24 and profile[6]['average'] == 20 and profile[9]['samples'] == 1
    quiet, busy = best_and_busiest(profile)
    assert (quiet['hour'], busy['hour']) == (6, 12)  # hour 9 has one sample: too few to recommend


def test_hourly_profile_converts_to_the_lot_timezone():
    data = [obs(d, 6, 20) for d in (1, 2, 3)]
    assert hourly_profile(data, 'Asia/Kolkata')[11]['average'] == 20  # 06:00 UTC is 11:30 in India


def test_profile_handles_empty_bad_timestamps_and_bad_timezone():
    assert best_and_busiest(hourly_profile([], 'UTC')) == (None, None)
    assert all(p['average'] is None for p in hourly_profile([{'timestamp': 'garbage', 'occupancy_percentage': 5}], 'UTC'))
    assert len(hourly_profile([obs(1, 1, 1)], 'Not/AZone')) == 24


def test_labels_and_sparkline():
    assert hour_label(0) == '00:00' and hour_label(13) == '13:00'
    points = sparkline_points([0, 50, 100], 100, 50).split()
    assert len(points) == 3 and points[0].endswith(',47.0') and points[2].endswith(',3.0')


# ---- imaging ----

def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))


def fake_png(width, height):
    """A header-only PNG that *claims* huge dimensions: it must be rejected without decoding."""
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IEND', b''))


def test_declared_dimensions_are_read_from_the_header(tmp_path):
    path = tmp_path / 'a.png'
    path.write_bytes(fake_png(6000, 5000))
    assert image_dimensions(path, '.png') == (6000, 5000)
    with pytest.raises(ValueError, match='25-megapixel'):
        check_image_file(path, '.png')
    assert 6000 * 5000 > MAX_IMAGE_PIXELS


def test_wrong_signature_or_suffix_is_rejected(tmp_path):
    path = tmp_path / 'a.jpg'
    path.write_bytes(fake_png(10, 10))
    assert image_dimensions(path, '.jpg') is None
    with pytest.raises(ValueError, match='readable'):
        check_image_file(path, '.jpg')
    text = tmp_path / 'b.png'
    text.write_bytes(b'hello')
    with pytest.raises(ValueError):
        check_image_file(text, '.png')


def test_truncated_png_header_is_rejected(tmp_path):
    path = tmp_path / 'c.png'
    path.write_bytes(b'\x89PNG\r\n\x1a\n\x00\x00')
    with pytest.raises(ValueError):
        check_image_file(path, '.png')
