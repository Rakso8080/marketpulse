/* Read-only demo transport: answers /api/* from fixtures.json. */
(function () {
  "use strict";

  var realFetch = window.fetch.bind(window);
  var fixturesPromise = realFetch(new URL("fixtures.json", window.location.href).toString())
    .then(function (response) { return response.json(); })
    .catch(function (error) {
      console.error("Demo fixtures could not load", error);
      return {};
    });

  function json(body, status) {
    return new Response(JSON.stringify(body), {
      status: status || 200,
      headers: { "Content-Type": "application/json; charset=utf-8" },
    });
  }

  function keyFor(url) {
    var params = [];
    url.searchParams.forEach(function (value, key) { params.push([key, value]); });
    params.sort(function (a, b) {
      if (a[0] !== b[0]) return a[0] < b[0] ? -1 : 1;
      return a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0;
    });
    var query = params.map(function (pair) {
      return encodeURIComponent(pair[0]) + "=" + encodeURIComponent(pair[1]);
    }).join("&");
    return url.pathname + (query ? "?" + query : "");
  }

  window.fetch = function (input, init) {
    var raw = typeof input === "string" ? input : (input && input.url) || "";
    var url = new URL(raw, window.location.href);
    if (url.pathname.indexOf("/api/") !== 0) return realFetch(input, init);

    var method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
    if (method !== "GET") {
      return Promise.resolve(json({
        error: { message: "This is a read-only demo. Run MarketPulse locally to use this action." },
      }, 403));
    }

    return fixturesPromise.then(function (fixtures) {
      var key = keyFor(url);
      if (Object.prototype.hasOwnProperty.call(fixtures, key)) return json(fixtures[key]);
      var candidates = Object.keys(fixtures).filter(function (candidate) {
        return candidate === url.pathname || candidate.indexOf(url.pathname + "?") === 0;
      });
      if (candidates.length) return json(fixtures[candidates[0]]);
      console.warn("[demo] no fixture for " + key);
      return json({});
    });
  };
})();
