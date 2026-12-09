"""Geographic helpers that need no external service.

Distances are great-circle ("as the crow flies") figures. Travel times derived
from them are rough *estimates* and are always labelled as such in the UI; the
Google Routes API provides real road-network times when a key is configured.
"""
import math
from urllib.parse import urlencode

EARTH_RADIUS_M = 6_371_000
ROAD_DETOUR_FACTOR = 1.3   # typical ratio of road distance to straight-line distance in a city
SPEED_KMH = {'driving': 30.0, 'walking': 4.8, 'bicycling': 15.0, 'transit': 22.0}
TRAVEL_MODES = tuple(SPEED_KMH)
COMPASS = ('N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW')


def valid_point(lat, lng):
    """True when both values are finite numbers inside the WGS-84 ranges."""
    if isinstance(lat, bool) or isinstance(lng, bool):  # True would silently become 1.0
        return False
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return False
    return math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180


def haversine_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dlmb = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def bearing_degrees(lat1, lng1, lat2, lng2):
    """Initial compass bearing from point 1 to point 2, in degrees [0, 360)."""
    p1, p2, dlmb = math.radians(lat1), math.radians(lat2), math.radians(lng2 - lng1)
    y = math.sin(dlmb) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dlmb)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def compass_point(degrees):
    """Eight-point compass name for a bearing, e.g. 45 -> 'NE'."""
    return COMPASS[int((degrees % 360) / 45 + .5) % 8]


def estimate_minutes(distance_m, mode='driving'):
    """Rough travel time: detoured distance at an average urban speed (at least 1 minute)."""
    speed = SPEED_KMH.get(mode, SPEED_KMH['driving'])
    return max(1, round(distance_m * ROAD_DETOUR_FACTOR / 1000 / speed * 60))


def _mode(mode):
    return mode if mode in TRAVEL_MODES else 'driving'


def google_directions_url(destination, origin=None, mode='driving'):
    """Google Maps URL that opens turn-by-turn directions. Works without any API key.

    ``destination``/``origin`` are ``(lat, lng)`` tuples. Without an origin Google
    uses the device's current location.
    """
    params = {'api': 1, 'destination': f'{destination[0]:.6f},{destination[1]:.6f}', 'travelmode': _mode(mode)}
    if origin:
        params['origin'] = f'{origin[0]:.6f},{origin[1]:.6f}'
    return 'https://www.google.com/maps/dir/?' + urlencode(params, safe=',')


OSM_ENGINES = {'driving': 'fossgis_osrm_car', 'walking': 'fossgis_osrm_foot', 'bicycling': 'fossgis_osrm_bike'}


def osm_directions_url(destination, origin, mode='driving'):
    """OpenStreetMap routing link (keyless alternative). Needs an origin; transit is unsupported."""
    engine = OSM_ENGINES.get(_mode(mode))
    if not origin or not engine:
        return None
    route = f'{origin[0]:.6f},{origin[1]:.6f};{destination[0]:.6f},{destination[1]:.6f}'
    return 'https://www.openstreetmap.org/directions?' + urlencode({'engine': engine, 'route': route}, safe=',;')
