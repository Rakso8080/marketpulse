/* Mission transport and polling. Owns the request paths and the poll timer. */
(function () {
  "use strict";

  function create(request, pollMs) {
    var timer = null;
    var watchedId = null;

    function load(id) {
      return request("/api/missions/" + encodeURIComponent(id)).then(function (data) {
        return data.mission;
      });
    }

    function launch(payload) {
      return request("/api/missions", { method: "POST", body: JSON.stringify(payload) });
    }

    function plan(payload) {
      return request("/api/missions/plan", { method: "POST", body: JSON.stringify(payload) });
    }

    function cancel(id) {
      return request("/api/missions/" + encodeURIComponent(id) + "/cancel", {
        method: "POST",
        body: "{}",
      });
    }

    function remove(id) {
      return request("/api/missions/" + encodeURIComponent(id), { method: "DELETE" });
    }

    function stop() {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      watchedId = null;
    }

    function watch(id, tick) {
      var key = String(id);
      if (timer && watchedId === key) return;
      stop();
      watchedId = key;
      timer = setTimeout(function () {
        timer = null;
        if (watchedId === key) tick();
      }, pollMs);
    }

    return {
      load: load,
      launch: launch,
      plan: plan,
      cancel: cancel,
      remove: remove,
      watch: watch,
      stop: stop,
    };
  }

  window.MissionClient = { create: create };
})();
