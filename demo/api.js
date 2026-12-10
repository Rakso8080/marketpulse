/* JSON transport shared by the dashboard views. */
(function () {
  "use strict";

  function request(path, options) {
    var opts = Object.assign({ method: "GET" }, options || {});
    var headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (opts.body) headers["Content-Type"] = "application/json";
    opts.headers = headers;
    return fetch(path, opts).then(function (res) {
      return res.text().then(function (text) {
        var payload = null;
        try { payload = text ? JSON.parse(text) : null; } catch (e) { payload = null; }
        if (!res.ok) {
          var msg = payload && payload.error ? payload.error.message : "HTTP " + res.status;
          var err = new Error(msg);
          err.status = res.status;
          err.payload = payload;
          throw err;
        }
        return payload;
      });
    });
  }

  window.MarketApi = { request: request };
})();
