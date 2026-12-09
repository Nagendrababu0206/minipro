/* Lots overview: map of every monitored lot, "nearest lot with space" and live status refresh. */
(function () {
  'use strict';
  var dataNode = document.getElementById('lots-data');
  if (!dataNode) return;
  var D = window.PVDirections, Maps = window.PVMaps;
  var cfg = JSON.parse(dataNode.textContent);
  var lots = cfg.lots, POLL_MS = 30000;
  var map = null, markers = {}, origin = null;
  var $ = function (id) { return document.getElementById(id); };

  function say(text, state) { var n = $('nearest-status'); n.textContent = text; n.dataset.state = state || ''; }

  function refreshCard(lot) {
    var card = document.querySelector('[data-lot-id="' + lot.id + '"]');
    if (!card) return;
    var pill = card.querySelector('.status-pill');
    pill.textContent = D.statusLabel(lot.status);
    pill.className = 'pill status-pill state-' + lot.status;
    var vacancy = card.querySelector('.lot-vacancy');
    vacancy.textContent = (lot.status === 'available' || lot.status === 'full')
      ? lot.vacant_spaces + ' vacant of ' + (lot.vacant_spaces + lot.occupied_spaces) : 'No live count';
    if (markers[lot.id] && window.google) {
      markers[lot.id].setIcon({ url: Maps.pin(Maps.colorFor(lot.status)), scaledSize: new google.maps.Size(30, 40) });
    }
  }

  async function poll() {
    try {
      var res = await fetch(cfg.apiBase + '/lots', { headers: { Accept: 'application/json' } });
      if (!res.ok) return;
      lots = (await res.json()).lots;
      lots.forEach(refreshCard);
    } catch (e) { /* keep the last known state */ }
  }

  function nearest() {
    if (!navigator.geolocation) { say('Location is unavailable in this browser.', 'error'); return; }
    say('Waiting for location permission…', 'loading');
    navigator.geolocation.getCurrentPosition(function (p) {
      origin = { lat: p.coords.latitude, lng: p.coords.longitude };
      var best = D.nearestWithVacancy(origin, lots);
      var box = $('nearest-result'); box.replaceChildren();
      if (!best) { say('No lot with space (or unknown status) found.', 'error'); return; }
      var lot = best.lot;
      var link = document.createElement('a');
      link.href = D.googleDirectionsUrl({ lat: lot.latitude, lng: lot.longitude }, origin, 'driving');
      link.target = '_blank'; link.rel = 'noopener noreferrer'; link.className = 'button primary';
      link.textContent = 'Directions to ' + lot.name + ' ↗';
      var detail = document.createElement('a');
      detail.href = cfg.detailBase + encodeURIComponent(lot.id); detail.textContent = 'Lot details';
      box.append(link, ' ', detail);
      say((best.verified ? 'Nearest lot with confirmed space: ' : 'Nearest lot (availability unverified): ') +
        lot.name + ' · ' + D.formatDistance(best.meters) + ' ' + D.compass(D.bearing(origin, { lat: lot.latitude, lng: lot.longitude })) +
        ' straight-line.', 'success');
      if (map) map.panTo({ lat: lot.latitude, lng: lot.longitude });
    }, function (e) {
      say(e.code === 1 ? 'Location permission denied.' : 'Location unavailable.', 'error');
    }, { enableHighAccuracy: true, timeout: 12000, maximumAge: 60000 });
  }

  async function initMap() {
    var node = $('lots-map');
    if (!cfg.mapsKey || !lots.length) { node.hidden = true; return; }
    window.gm_authFailure = function () {
      node.hidden = true; say('Google rejected the Maps key. Directions links still work.', 'error');
    };
    try {
      await Maps.load(cfg.mapsKey);
      var lib = await google.maps.importLibrary('maps');
      await google.maps.importLibrary('marker');
      map = new lib.Map(node, { center: { lat: lots[0].latitude, lng: lots[0].longitude }, zoom: 13,
        mapTypeControl: false, streetViewControl: false });
      var bounds = { north: -90, south: 90, east: -180, west: 180 };
      lots.forEach(function (lot) {
        var m = new google.maps.Marker({ map: map, position: { lat: lot.latitude, lng: lot.longitude }, title: lot.name,
          icon: { url: Maps.pin(Maps.colorFor(lot.status)), scaledSize: new google.maps.Size(30, 40) } });
        m.addListener('click', function () { window.location.href = cfg.detailBase + encodeURIComponent(lot.id); });
        markers[lot.id] = m;
        bounds.north = Math.max(bounds.north, lot.latitude); bounds.south = Math.min(bounds.south, lot.latitude);
        bounds.east = Math.max(bounds.east, lot.longitude); bounds.west = Math.min(bounds.west, lot.longitude);
      });
      if (lots.length > 1) map.fitBounds(bounds, 48);
    } catch (e) { node.hidden = true; say(e.message, 'error'); }
  }

  $('find-nearest').addEventListener('click', nearest);
  initMap();
  setInterval(poll, POLL_MS);
})();
