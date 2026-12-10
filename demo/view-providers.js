/* Providers view: availability, quotas and request governance. */
(function () {
  "use strict";

  var UI = window.MarketUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;

  function create(host, shell) {
    function render() {
      return Promise.all([api("/api/providers"), shell.loadHealth()]).then(function (results) {
        var providers = results[0].providers || [];
        var cache = results[0].cache || {};
        var notes = results[0].notes || [];

        host.innerHTML =
          '<div class="stats">' +
            UI.statTile("Configured", String(providers.filter(function (p) { return p.available; }).length) + " / " + providers.length, "without a key where possible") +
            UI.statTile("Cache entries", String(cache.entries || cache.count || 0), UI.compact(cache.bytes || 0) + " stored") +
            UI.statTile("HTTP requests", String(cache.requests || 0), "observed this process") +
            UI.statTile("AI backend", results[1].ollama && results[1].ollama.available ? "Ollama" : "off", results[1].ollama && results[1].ollama.available ? (results[1].ollama.model || "no model pulled") : "facts still computed") +
          "</div>" +
          '<section class="panel"><div class="panel-head"><h2>Provider status</h2><span class="hint">limits enforced by the shared fetch layer</span></div>' +
            '<div class="panel-body"><div class="provider-grid">' +
              providers.map(function (p) {
                var quota = p.quota || {};
                var last = p.last_run;
                return '<div class="provider-card">' +
                  '<div class="provider-top"><div><div class="provider-name">' + esc(p.name) + '</div><div class="provider-cat">' + esc(p.category) + "</div></div>" +
                    '<span class="status-chip ' + (p.available ? "ok" : "degraded") + '">' + (p.available ? "available" : "off") + "</span></div>" +
                  (p.unavailable_reason ? '<p class="provider-reason">' + esc(p.unavailable_reason) + "</p>" : "") +
                  '<p class="provider-quota">window ' + esc(String(quota.window_used || 0)) + "/" + esc(String(quota.window_limit || "?")) + " per " + esc(String(quota.window_seconds || "?")) + "s" +
                    (quota.daily_budget ? " \u00b7 day " + esc(String(quota.daily_used || 0)) + "/" + esc(String(quota.daily_budget)) : "") + "</p>" +
                  (last ? '<p class="provider-reason">last run: ' + esc(last.operation) + " \u00b7 " + esc(last.status) + " \u00b7 " + esc(String(last.items || 0)) + " items \u00b7 " + esc(UI.timeAgo(last.started_at)) + "</p>" : '<p class="provider-reason">not run yet this session</p>') +
                  ((p.limits || []).length ? '<p class="provider-reason">' + esc(p.limits[0]) + "</p>" : "") +
                "</div>";
              }).join("") +
            "</div></div>" +
          "</section>" +
          '<section class="panel"><div class="panel-head"><h2>How requests are governed</h2></div><div class="panel-body">' +
            '<ul style="margin:0;padding-left:18px;color:var(--muted);font-size:12.5px;line-height:1.7">' +
              notes.map(function (n) { return "<li>" + esc(n) + "</li>"; }).join("") +
              "<li>Responses are cached in SQLite with ETag revalidation, so repeated scans do not re-download data.</li>" +
              "<li>A <code>429</code> is respected as a stop signal, never retried into the limit.</li>" +
            "</ul></div></section>" +
          '<div class="disclaimer-box"><span class="ico">' + UI.svgIcon("info") + "</span><span>CoinGecko, RSS and SEC EDGAR work without payment. Alpha Vantage, Reddit and Ollama are optional and clearly marked when absent.</span></div>";
      });
    }

    return { render: render };
  }

  window.ProvidersView = { create: create };
})();
