'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const D = require('../../parkvision/static/directions_core.js');

test('haversine matches a known distance and is symmetric', () => {
  const a = { lat: 17.385, lng: 78.4867 }, b = { lat: 17.4435, lng: 78.3772 };
  assert.ok(D.haversine(a, b) > 13200 && D.haversine(a, b) < 13450);
  assert.equal(D.haversine(a, b), D.haversine(b, a));
  assert.equal(D.haversine(a, a), 0);
});

test('compass and bearing', () => {
  assert.equal(D.compass(0), 'N'); assert.equal(D.compass(90), 'E'); assert.equal(D.compass(359.9), 'N');
  assert.ok(Math.abs(D.bearing({ lat: 0, lng: 0 }, { lat: 0, lng: 1 }) - 90) < 1e-6);
});

test('formatting', () => {
  assert.equal(D.formatDistance(450), '450 m'); assert.equal(D.formatDistance(1500), '1.5 km');
  assert.equal(D.formatDistance(25000), '25 km'); assert.equal(D.formatDistance(NaN), '—');
  assert.equal(D.formatDuration(0.2), '1 min'); assert.equal(D.formatDuration(75), '1 h 15 min');
  assert.equal(D.formatDuration(120), '2 h'); assert.equal(D.formatDuration(-1), '—');
});

test('google directions url', () => {
  const url = D.googleDirectionsUrl({ lat: 1.5, lng: 2.5 }, { lat: 3, lng: 4 }, 'walking');
  assert.equal(url, 'https://www.google.com/maps/dir/?api=1&destination=1.500000,2.500000&travelmode=walking&origin=3.000000,4.000000');
  assert.ok(!D.googleDirectionsUrl({ lat: 1, lng: 2 }, null, 'driving').includes('origin'));
  assert.ok(D.googleDirectionsUrl({ lat: 1, lng: 2 }, null, 'rocket').includes('travelmode=driving'));
});

test('normalizeRoute accepts every duration shape and skips empty steps', () => {
  const steps = [{ instructions: ' Turn left ', distanceMeters: 120 }, { instructions: '' }, {},
    { navigationInstruction: { instructions: 'Arrive' } }];
  const base = { distanceMeters: 3000, legs: [{ steps: steps }] };
  const a = D.normalizeRoute(Object.assign({ durationMillis: 600000 }, base));
  assert.equal(a.minutes, 10); assert.equal(a.meters, 3000);
  assert.deepEqual(a.steps.map(s => s.text), ['Turn left', 'Arrive']); assert.equal(a.steps[0].meters, 120);
  assert.equal(D.normalizeRoute({ duration: '300s' }).minutes, 5);
  assert.equal(D.normalizeRoute({ duration: { seconds: 90 } }).minutes, 2);
  assert.equal(D.normalizeRoute({}).minutes, null);
  assert.deepEqual(D.normalizeRoute({ legs: null }).steps, []);
  assert.equal(D.normalizeRoute(null), null);
});

test('nearestWithVacancy prefers verified lots, then nearest, and ignores full/closed lots', () => {
  const origin = { lat: 17.4, lng: 78.4 };
  const lots = [
    { id: 'full', latitude: 17.4001, longitude: 78.4001, status: 'full', reliable: true },
    { id: 'unknown-near', latitude: 17.401, longitude: 78.401, status: 'unavailable', reliable: false },
    { id: 'verified-far', latitude: 17.45, longitude: 78.45, status: 'available', reliable: true },
    { id: 'verified-mid', latitude: 17.42, longitude: 78.42, status: 'available', reliable: true },
    { id: 'bad-coords', latitude: null, longitude: 1, status: 'available', reliable: true }];
  assert.equal(D.nearestWithVacancy(origin, lots).lot.id, 'verified-mid');
  assert.equal(D.nearestWithVacancy(origin, lots.slice(0, 2)).lot.id, 'unknown-near');
  assert.equal(D.nearestWithVacancy(origin, lots.slice(0, 1)), null);
  assert.equal(D.nearestWithVacancy(origin, []), null);
});

test('status labels and point validation', () => {
  assert.equal(D.statusLabel('full'), 'Full'); assert.equal(D.statusLabel('???'), 'Unknown');
  assert.ok(D.isPoint({ lat: 1, lng: 2 })); assert.ok(!D.isPoint({ lat: 91, lng: 0 })); assert.ok(!D.isPoint(null));
});
