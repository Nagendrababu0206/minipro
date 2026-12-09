/* Loads the Google Maps JavaScript API once, on demand. Everything else in ParkVision works without it. */
(function () {
  'use strict';
  var pending = null;

  function load(key) {
    if (window.google && window.google.maps && window.google.maps.importLibrary) return Promise.resolve();
    if (!key) return Promise.reject(new Error('Google Maps is not configured.'));
    if (pending) return pending;
    pending = new Promise(function (resolve, reject) {
      var script = document.createElement('script');
      script.src = 'https://maps.googleapis.com/maps/api/js?key=' + encodeURIComponent(key) + '&v=weekly&loading=async';
      script.async = true;
      script.onload = function () {
        if (window.google && window.google.maps && window.google.maps.importLibrary) resolve();
        else { pending = null; reject(new Error('Google Maps did not initialize.')); }
      };
      script.onerror = function () {
        pending = null;
        reject(new Error('Google Maps failed to load. Check API access, billing and key restrictions.'));
      };
      document.head.appendChild(script);
    });
    return pending;
  }

  /* A coloured pin as an inline SVG, so no image files are needed. */
  function pin(color) {
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="30" height="40" viewBox="0 0 30 40">' +
      '<path d="M15 1C7.3 1 1 7.2 1 14.8 1 25 15 39 15 39s14-14 14-24.2C29 7.2 22.7 1 15 1z" fill="' + color +
      '" stroke="#171b22" stroke-width="2"/><text x="15" y="20" font-family="Arial" font-size="13" font-weight="700" ' +
      'text-anchor="middle" fill="#fff">P</text></svg>';
    return 'data:image/svg+xml;charset=UTF-8,' + encodeURIComponent(svg);
  }

  var COLORS = { available: '#2ead68', full: '#d94a4a', closed: '#d94a4a', unauthorized: '#78818d' };
  function colorFor(status) { return COLORS[status] || '#e4a12a'; }

  window.PVMaps = { load: load, pin: pin, colorFor: colorFor };
})();
