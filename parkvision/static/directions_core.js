/* Pure helpers for distances, directions links and route data. No DOM and no Google Maps code,
 * so it runs in the browser and under `node --test` (see tests/js/directions_core.test.js). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.PVDirections = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var EARTH_RADIUS_M = 6371000;
  var COMPASS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
  var MODES = ['driving', 'walking', 'bicycling', 'transit'];
  var GOOGLE_MODE = { driving: 'DRIVING', walking: 'WALKING', bicycling: 'BICYCLING', transit: 'TRANSIT' };

  function toRad(deg) { return deg * Math.PI / 180; }

  function isPoint(p) {
    return !!p && Number.isFinite(p.lat) && Number.isFinite(p.lng) &&
      Math.abs(p.lat) <= 90 && Math.abs(p.lng) <= 180;
  }

  function haversine(a, b) {
    var dLat = toRad(b.lat - a.lat), dLng = toRad(b.lng - a.lng);
    var h = Math.pow(Math.sin(dLat / 2), 2) +
      Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.pow(Math.sin(dLng / 2), 2);
    return 2 * EARTH_RADIUS_M * Math.asin(Math.min(1, Math.sqrt(h)));
  }

  function bearing(a, b) {
    var p1 = toRad(a.lat), p2 = toRad(b.lat), dl = toRad(b.lng - a.lng);
    var y = Math.sin(dl) * Math.cos(p2);
    var x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
    return (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
  }

  function compass(degrees) {
    return COMPASS[Math.floor(((degrees % 360) / 45) + 0.5) % 8];
  }

  function formatDistance(meters) {
    if (!Number.isFinite(meters) || meters < 0) return '—';
    if (meters < 1000) return Math.round(meters) + ' m';
    return (meters / 1000).toFixed(meters < 10000 ? 1 : 0) + ' km';
  }

  function formatDuration(minutes) {
    if (!Number.isFinite(minutes) || minutes < 0) return '—';
    var m = Math.max(1, Math.round(minutes));
    if (m < 60) return m + ' min';
    var h = Math.floor(m / 60), rest = m % 60;
    return h + ' h' + (rest ? ' ' + rest + ' min' : '');
  }

  function googleDirectionsUrl(destination, origin, mode) {
    var params = ['api=1', 'destination=' + destination.lat.toFixed(6) + ',' + destination.lng.toFixed(6),
      'travelmode=' + (MODES.indexOf(mode) >= 0 ? mode : 'driving')];
    if (isPoint(origin)) params.push('origin=' + origin.lat.toFixed(6) + ',' + origin.lng.toFixed(6));
    return 'https://www.google.com/maps/dir/?' + params.join('&');
  }

  function googleTravelMode(mode) { return GOOGLE_MODE[mode] || 'DRIVING'; }

  /* The Routes library returns durations as milliseconds (JS API) or "123s" strings (REST); steps
   * may or may not carry text. Accept every shape and return one predictable structure. */
  function toMinutes(route) {
    var ms = route.durationMillis;
    if (!Number.isFinite(ms) && typeof route.duration === 'string') ms = parseFloat(route.duration) * 1000;
    if (!Number.isFinite(ms) && route.duration && Number.isFinite(route.duration.seconds)) ms = route.duration.seconds * 1000;
    return Number.isFinite(ms) ? Math.max(1, Math.round(ms / 60000)) : null;
  }

  function normalizeRoute(route) {
    if (!route || typeof route !== 'object') return null;
    var meters = Number.isFinite(route.distanceMeters) ? route.distanceMeters : null;
    var steps = [];
    var legs = Array.isArray(route.legs) ? route.legs : [];
    legs.forEach(function (leg) {
      (Array.isArray(leg && leg.steps) ? leg.steps : []).forEach(function (step) {
        var text = step && (step.instructions || (step.navigationInstruction && step.navigationInstruction.instructions));
        if (typeof text !== 'string' || !text.trim()) return;
        steps.push({ text: text.trim(), meters: Number.isFinite(step.distanceMeters) ? step.distanceMeters : null });
      });
    });
    return { meters: meters, minutes: toMinutes(route), steps: steps };
  }

  /* Closest lot that is verifiably available; falls back to the closest lot of unknown status. */
  function nearestWithVacancy(origin, lots) {
    var usable = (lots || []).filter(function (l) {
      return isPoint({ lat: l.latitude, lng: l.longitude }) && ['full', 'closed', 'unauthorized'].indexOf(l.status) < 0;
    }).map(function (l) {
      return { lot: l, meters: haversine(origin, { lat: l.latitude, lng: l.longitude }),
        verified: l.status === 'available' && !!l.reliable };
    });
    usable.sort(function (a, b) { return (b.verified - a.verified) || (a.meters - b.meters); });
    return usable[0] || null;
  }

  var LABELS = { available: 'Spaces available', full: 'Full', stale: 'Out of date', unavailable: 'No live data',
    unknown: 'Unverified', closed: 'Closed', unauthorized: 'Not approved' };
  function statusLabel(status) { return LABELS[status] || 'Unknown'; }

  return { isPoint: isPoint, haversine: haversine, bearing: bearing, compass: compass,
    formatDistance: formatDistance, formatDuration: formatDuration, googleDirectionsUrl: googleDirectionsUrl,
    googleTravelMode: googleTravelMode, normalizeRoute: normalizeRoute, nearestWithVacancy: nearestWithVacancy,
    statusLabel: statusLabel, MODES: MODES };
});
