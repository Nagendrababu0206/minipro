/* Lot detail page: live status, turn-by-turn directions and automatic re-routing when the lot is full.
 * Works without Google Maps (falls back to Google/OpenStreetMap links) and without location permission. */
(function () {
  'use strict';
  var dataNode = document.getElementById('lot-data');
  if (!dataNode) return;
  var D = window.PVDirections, Maps = window.PVMaps;
  var cfg = JSON.parse(dataNode.textContent);
  var lot = cfg.lot, POLL_MS = 30000;
  var lotPoint = { lat: lot.latitude, lng: lot.longitude };
  var origin = null, map = null, mapsReady = false, lines = [], markers = [], polling = null;
  var mapInit = null, youMarker = null, alternativesRequest = 0;

  var $ = function (id) { return document.getElementById(id); };
  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === 'text') node.textContent = attrs[k]; else node.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { node.appendChild(c); });
    return node;
  }
  function say(text, state) { var n = $('route-status'); n.textContent = text; n.dataset.state = state || ''; }
  function mode() { return $('travel-mode').value; }

  function updateStatus(snapshot) {
    lot = Object.assign(lot, snapshot);
    var pill = $('lot-status-pill');
    pill.textContent = D.statusLabel(lot.status);
    pill.className = 'pill status-pill state-' + lot.status;
    var text = lot.status === 'available' || lot.status === 'full'
      ? (lot.vacant_spaces + ' vacant · ' + lot.occupied_spaces + ' occupied' +
        (lot.age_seconds != null ? ' · updated ' + Math.floor(lot.age_seconds / 60) + ' min ago' : ''))
      : (lot.reason || 'No live data.');
    $('lot-status-text').textContent = text;
    $('reroute-panel').hidden = !(lot.status === 'full');
    if (lot.status === 'full') loadAlternatives();
  }

  function keylessLinks() {
    var box = $('keyless-links');
    box.replaceChildren();
    box.appendChild(el('a', { href: D.googleDirectionsUrl(lotPoint, origin, mode()), target: '_blank',
      rel: 'noopener noreferrer', 'class': 'button secondary', text: 'Open in Google Maps ↗' }));
  }

  function clearRoute() {
    lines.forEach(function (l) { l.setMap(null); }); lines = [];
    $('route-summary').replaceChildren(); $('route-steps').replaceChildren();
  }

  function renderRoute(route, name) {
    var r = D.normalizeRoute(route);
    if (!r) throw new Error('Google Maps returned no route.');
    var parts = [name + ': ' + D.formatDistance(r.meters) + ' · about ' + D.formatDuration(r.minutes)];
    $('route-summary').textContent = parts[0];
    var list = $('route-steps'); list.replaceChildren();
    r.steps.forEach(function (s) {
      list.appendChild(el('li', { text: s.text + (s.meters != null ? ' (' + D.formatDistance(s.meters) + ')' : '') }));
    });
  }

  async function routeTo(dest, name) {
    keylessLinks();
    if (mapInit) await mapInit;  // a quick click must not race the map still loading
    if (!origin) { say('Share your location to get directions, or use the Google Maps link.', 'error'); return; }
    if (!mapsReady) {
      say('Live route drawing needs a Google Maps key. Use the link to open turn-by-turn directions.', 'error'); return;
    }
    say('Calculating route…', 'loading'); clearRoute();
    try {
      var lib = await google.maps.importLibrary('routes');
      var res = await lib.Route.computeRoutes({ origin: origin, destination: dest,
        travelMode: D.googleTravelMode(mode()), fields: ['path', 'distanceMeters', 'durationMillis', 'legs'] });
      var route = res.routes && res.routes[0];
      if (!route) throw new Error('Google Maps found no route for this mode.');
      lines = route.createPolylines();
      lines.forEach(function (p) { p.setOptions({ strokeColor: '#f28c28', strokeOpacity: 0.9, strokeWeight: 6 }); p.setMap(map); });
      renderRoute(route, name);
      say('Route from Google Maps. Check local signs and access restrictions.', 'success');
    } catch (e) {
      say((e && e.message) || 'Directions failed. Check Routes API access.', 'error');
    }
  }

  async function loadAlternatives() {
    var box = $('reroute-list');
    var ticket = ++alternativesRequest;  // only the newest request may draw
    box.replaceChildren(el('p', { 'class': 'muted', text: 'Finding the nearest places that can take cars…' }));
    var url = cfg.apiBase + '/lots/' + encodeURIComponent(lot.id) + '/alternatives?mode=' + encodeURIComponent(mode()) +
      (origin ? '&lat=' + origin.lat + '&lng=' + origin.lng : '');
    try {
      var res = await fetch(url, { headers: { Accept: 'application/json' } });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      var data = await res.json();
      if (ticket !== alternativesRequest) return;
      box.replaceChildren();
      if (!data.alternatives.length) {
        box.appendChild(el('p', { 'class': 'muted', text: 'No other monitored or approved parking is registered nearby.' }));
        return;
      }
      data.alternatives.forEach(function (a) {
        var verified = a.verified_available;
        var head = el('div', { 'class': 'alt-head' }, [
          el('b', { text: a.name }),
          el('span', { 'class': 'pill state-' + (verified ? 'available' : 'unknown'),
            text: verified ? 'Spaces available' : 'Unverified' })]);
        var meta = el('div', { 'class': 'muted tiny',
          text: D.formatDistance(a.distance_m) + ' ' + a.bearing + ' · about ' + D.formatDuration(a.eta_minutes) +
            ' (estimate)' + (verified ? ' · ' + a.vacant_spaces + ' vacant' : '') });
        var actions = el('div', { 'class': 'alt-actions' }, [
          el('a', { href: a.directions_url, target: '_blank', rel: 'noopener noreferrer', 'class': 'button secondary',
            text: 'Directions ↗' })]);
        if (mapsReady && origin) {
          var show = el('button', { type: 'button', 'class': 'button secondary', text: 'Show route here' });
          show.addEventListener('click', function () { routeTo({ lat: a.latitude, lng: a.longitude }, a.name); });
          actions.appendChild(show);
        }
        box.appendChild(el('article', { 'class': 'alt-card' }, [head, meta, actions]));
      });
    } catch (e) {
      if (ticket !== alternativesRequest) return;
      box.replaceChildren(el('p', { 'class': 'muted', text: 'Could not load alternatives. Try again in a moment.' }));
    }
  }

  async function poll() {
    try {
      var res = await fetch(cfg.apiBase + '/lots/' + encodeURIComponent(lot.id), { headers: { Accept: 'application/json' } });
      if (res.ok) updateStatus(await res.json());
    } catch (e) { /* keep showing the last known status */ }
  }

  function locate() {
    if (!navigator.geolocation) { say('Location is unavailable in this browser.', 'error'); return; }
    say('Waiting for location permission…', 'loading');
    navigator.geolocation.getCurrentPosition(function (p) {
      origin = { lat: p.coords.latitude, lng: p.coords.longitude };
      if (map && Maps) {
        if (youMarker) youMarker.setMap(null);  // one "you are here" marker, however often the button is pressed
        youMarker = new google.maps.Marker({ map: map, position: origin, title: 'You are here' });
      }
      routeTo(lotPoint, lot.name);
      if (lot.status === 'full') loadAlternatives();
    }, function (e) {
      say(e.code === 1 ? 'Location permission denied. The Google Maps link still works.' : 'Location unavailable.', 'error');
    }, { enableHighAccuracy: true, timeout: 12000, maximumAge: 60000 });
  }

  async function initMap() {
    if (!cfg.mapsKey) { $('lot-map').hidden = true; return; }
    // Google calls this when the key is rejected (wrong referrer, API not enabled, billing off).
    window.gm_authFailure = function () {
      mapsReady = false; $('lot-map').hidden = true;
      say('Google rejected the Maps key (check allowed referrers, enabled APIs and billing). Use the Google Maps link instead.', 'error');
    };
    try {
      await Maps.load(cfg.mapsKey);
      var lib = await google.maps.importLibrary('maps');
      await google.maps.importLibrary('marker');
      map = new lib.Map($('lot-map'), { center: lotPoint, zoom: 16, mapTypeControl: false, streetViewControl: false });
      markers.push(new google.maps.Marker({ map: map, position: lotPoint, title: lot.name,
        icon: { url: Maps.pin(Maps.colorFor(lot.status)), scaledSize: new google.maps.Size(30, 40) } }));
      mapsReady = true;
    } catch (e) {
      $('lot-map').hidden = true;
      say(e.message, 'error');
    }
  }

  $('get-directions').addEventListener('click', locate);
  $('travel-mode').addEventListener('change', function () {
    keylessLinks();
    if (origin) routeTo(lotPoint, lot.name);
    if (!$('reroute-panel').hidden) loadAlternatives();
  });
  $('find-alternatives').addEventListener('click', function () { $('reroute-panel').hidden = false; loadAlternatives(); });

  keylessLinks();
  updateStatus({});
  mapInit = initMap();
  polling = setInterval(poll, POLL_MS);
  window.addEventListener('pagehide', function () { clearInterval(polling); });
})();
