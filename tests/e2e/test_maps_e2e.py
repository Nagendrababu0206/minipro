"""Browser tests of the directions UI against a live server, with Google Maps replaced by a stub.

The stub mimics only the parts of the Maps JavaScript API that ParkVision calls (importLibrary, Map,
Marker, Size, Route.computeRoutes). It proves our code's behaviour; it cannot prove Google's service
accepts the request, which needs a real API key (see docs/DEPLOYMENT.md, "Verifying Google Maps").
Run:  python -m pytest tests/e2e -q      (skipped automatically when Playwright is not installed)
"""
import sys
import uuid
import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
sys.path.insert(0, str(Path(__file__).parents[1]))
from conftest import StubDetector, csrf_token  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from parkvision import create_app  # noqa: E402

GEO = {'latitude': 17.4000, 'longitude': 78.4000}
STUB_MAPS = """
(function () {
  window.__routeRequests = []; window.__markers = [];
  function Marker(o) { window.__markers.push(o); }
  Marker.prototype = { setIcon: function () {}, setMap: function () {}, addListener: function () {} };
  function GMap() {}
  GMap.prototype = { fitBounds: function () {}, panTo: function () {}, setCenter: function () {} };
  var routes = { Route: { computeRoutes: async function (req) {
    window.__routeRequests.push(req);
    return { routes: [{ distanceMeters: 3200, durationMillis: 540000,
      legs: [{ steps: [{ instructions: 'Head north on Main St', distanceMeters: 400 },
                       { instructions: 'Turn right onto Park Rd', distanceMeters: 2800 }] }],
      createPolylines: function () { return [{ setOptions: function () {}, setMap: function () {} }]; } }] };
  } } };
  window.google = { maps: { importLibrary: async function (n) {
    return n === 'maps' ? { Map: GMap } : n === 'routes' ? routes : {}; },
    Marker: Marker, Size: function () {} } };
})();
"""


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    root = tmp_path_factory.mktemp('e2e')
    app = create_app({'TESTING': True, 'SECRET_KEY': 'e2e-secret-' * 4, 'DATA_DIR': root / 'd', 'UPLOAD_DIR': root / 'u',
                      'RESULT_DIR': root / 'r', 'WEIGHTS': str(root / 'none.pt'), 'GOOGLE_MAPS_BROWSER_KEY': 'stub-key',
                      'API_MIN_INTERVAL_SECONDS': 0}, detector=StubDetector())
    app.testing = False  # behave like production for error pages
    # Seed demo lots, then force a deterministic mix: one clearly full, one clearly available.
    app.test_cli_runner().invoke(args=['seed-demo'])
    store = app.extensions['pv_store']
    from parkvision.util import now
    by_name = {lot['name']: lot for lot in store.lots()}
    for name, vacant in (('DEMO · Central Plaza Garage', 0), ('DEMO · Station Road Lot', 40), ('DEMO · Tech Park Parking', 90)):
        lot = by_name[name]
        total = lot['capacity']
        store.add_analysis({'id': 'force-' + lot['id'], 'user_id': None, 'lot_id': lot['id'], 'timestamp': now(),
                            'source': 'demo_seed', 'total_spaces': total, 'vacant_spaces': vacant,
                            'occupied_spaces': total - vacant, 'uncertain_spaces': 0,
                            'occupancy_percentage': round(100 * (total - vacant) / total, 1)}, keep=2000)
    httpd = make_server('127.0.0.1', 0, app, threaded=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield {'url': f'http://127.0.0.1:{httpd.server_port}', 'lots': by_name, 'app': app}
    httpd.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # no browser binary available
            pytest.skip(f'Chromium unavailable: {exc}')
        yield b
        b.close()


@pytest.fixture
def page(browser, server):
    context = browser.new_context(geolocation=GEO, permissions=['geolocation'], viewport={'width': 1200, 'height': 900})
    pg = context.new_page()
    pg.errors = []
    pg.on('pageerror', lambda e: pg.errors.append(str(e)))
    pg.on('console', lambda m: pg.errors.append(m.text) if m.type == 'error' and 'Failed to load resource' not in m.text else None)
    pg.route('**/*', lambda route: route.continue_() if route.request.url.startswith(server['url']) else (
        route.fulfill(status=200, content_type='application/javascript', body=STUB_MAPS)
        if 'maps.googleapis.com/maps/api/js' in route.request.url else route.abort()))
    # sign in through the real form (a fresh account per test: the server is shared by the module)
    name = 'e2e-' + uuid.uuid4().hex[:8]
    pg.goto(server['url'] + '/register')
    pg.fill('[name=username]', name)
    pg.fill('[name=email]', f'{name}@example.com')
    pg.fill('[name=password]', 'long-password-1')
    pg.click('form button.primary')
    pg.fill('[name=identity]', name)
    pg.fill('[name=password]', 'long-password-1')
    pg.click('form button.primary')
    pg.wait_for_url('**/dashboard')
    yield pg
    context.close()


def lot_url(server, name):
    return f"{server['url']}/lots/{server['lots'][name]['id']}"


def test_overview_finds_nearest_lot_with_confirmed_space(page, server):
    page.goto(server['url'] + '/lots')
    page.click('#find-nearest')
    page.wait_for_selector('#nearest-status[data-state=success]')
    text = page.inner_text('#nearest-status')
    assert 'confirmed space' in text and 'Tech Park' in text  # Central is full; Tech Park is nearer than Station Road from here
    href = page.get_attribute('#nearest-result a.button', 'href')
    assert href.startswith('https://www.google.com/maps/dir/?api=1') and 'origin=17.400000,78.400000' in href
    assert page.evaluate('window.__markers.length') == 3 and page.locator('.lot-card').count() == 3
    assert page.errors == []


def test_detail_shows_route_summary_steps_and_switches_mode(page, server):
    page.goto(lot_url(server, 'DEMO · Tech Park Parking'))
    page.select_option('#travel-mode', 'driving')
    page.click('#get-directions')
    page.wait_for_selector('#route-steps li')
    assert '3.2 km' in page.inner_text('#route-summary') and '9 min' in page.inner_text('#route-summary')
    assert page.locator('#route-steps li').all_inner_texts() == ['Head north on Main St (400 m)', 'Turn right onto Park Rd (2.8 km)']
    first = page.evaluate('window.__routeRequests[0]')
    assert first['travelMode'] == 'DRIVING' and first['origin'] == {'lat': GEO['latitude'], 'lng': GEO['longitude']}
    assert 'legs' in first['fields']
    page.select_option('#travel-mode', 'walking')
    page.wait_for_function('window.__routeRequests.length === 2')
    assert page.evaluate('window.__routeRequests[1].travelMode') == 'WALKING'
    assert page.get_attribute('#keyless-links a', 'href').count('travelmode=walking') == 1
    assert page.is_hidden('#reroute-panel') and page.errors == []


def test_full_lot_reroutes_to_verified_alternatives_first(page, server):
    page.goto(lot_url(server, 'DEMO · Central Plaza Garage'))
    page.wait_for_selector('#reroute-list .alt-card')
    names = page.locator('#reroute-list .alt-head b').all_inner_texts()
    assert names == ['DEMO · Station Road Lot', 'DEMO · Tech Park Parking']  # both verified, nearest first
    assert page.is_visible('#reroute-panel') and 'Full' in page.inner_text('#lot-status-pill')
    assert page.locator('#reroute-list a:has-text("Directions")').first.get_attribute('href').startswith('https://www.google.com/maps/dir/')
    page.click('#get-directions')
    page.wait_for_selector('#route-steps li')
    # Once the position is known the list is re-ranked from the driver's location, so pick the card by name.
    page.locator('#reroute-list .alt-card', has_text='Station Road').locator('button:has-text("Show route here")').click()
    page.wait_for_function('window.__routeRequests.length === 2')
    dest = page.evaluate('window.__routeRequests[1].destination')
    station = server['lots']['DEMO · Station Road Lot']
    assert dest == {'lat': station['latitude'], 'lng': station['longitude']}
    assert page.errors == []


def test_live_status_poll_flips_to_full_and_opens_the_reroute_panel(page, server):
    name = 'DEMO · Tech Park Parking'
    page.goto(lot_url(server, name))
    assert page.is_hidden('#reroute-panel')
    from parkvision.util import now
    lot = server['lots'][name]
    server['app'].extensions['pv_store'].add_analysis(
        {'id': 'now-full', 'user_id': None, 'lot_id': lot['id'], 'timestamp': now(), 'source': 'demo_seed',
         'total_spaces': 200, 'vacant_spaces': 0, 'occupied_spaces': 200, 'uncertain_spaces': 0, 'occupancy_percentage': 100.0})
    page.evaluate("""() => { const cfg = JSON.parse(document.getElementById('lot-data').textContent);
        return fetch(cfg.apiBase + '/lots/' + cfg.lot.id).then(r => r.json()); }""")
    page.reload()
    page.wait_for_selector('#reroute-list .alt-card')
    assert 'Full' in page.inner_text('#lot-status-pill')


def test_page_still_works_when_google_maps_fails_to_load(browser, server):
    context = browser.new_context(geolocation=GEO, permissions=['geolocation'])
    pg = context.new_page()
    pg.route('**/*', lambda route: route.continue_() if route.request.url.startswith(server['url']) else route.abort())
    pg.goto(server['url'] + '/register')
    pg.fill('[name=username]', 'offline-driver'); pg.fill('[name=email]', 'o@example.com'); pg.fill('[name=password]', 'long-password-1')
    pg.click('form button.primary')
    pg.fill('[name=identity]', 'offline-driver'); pg.fill('[name=password]', 'long-password-1')
    pg.click('form button.primary'); pg.wait_for_url('**/dashboard')
    pg.goto(lot_url(server, 'DEMO · Station Road Lot'))
    pg.wait_for_selector('#route-status[data-state=error]')
    assert 'Google Maps failed to load' in pg.inner_text('#route-status') and pg.is_hidden('#lot-map')
    assert pg.get_attribute('#keyless-links a', 'href').startswith('https://www.google.com/maps/dir/')
    pg.click('#get-directions')
    pg.wait_for_function("document.getElementById('route-status').textContent.includes('Use the link')")
    context.close()


def test_location_permission_denied_is_explained(browser, server):
    context = browser.new_context()  # no geolocation permission
    pg = context.new_page()
    pg.route('**/*', lambda route: route.continue_() if route.request.url.startswith(server['url']) else route.abort())
    pg.goto(server['url'] + '/register')
    pg.fill('[name=username]', 'denied-driver'); pg.fill('[name=email]', 'd@example.com'); pg.fill('[name=password]', 'long-password-1')
    pg.click('form button.primary')
    pg.fill('[name=identity]', 'denied-driver'); pg.fill('[name=password]', 'long-password-1')
    pg.click('form button.primary'); pg.wait_for_url('**/dashboard')
    pg.goto(server['url'] + '/lots')
    pg.click('#find-nearest')
    pg.wait_for_selector('#nearest-status[data-state=error]')
    assert 'permission denied' in pg.inner_text('#nearest-status').lower()
    context.close()
