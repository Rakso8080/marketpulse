/* Sniper desk: public-flow research panel and its crawl action. */
(function () {
  "use strict";

  var api = window.MarketApi.request;
  var UI = window.SniperUI;
  var esc = UI.esc;
  var safeUrl = UI.safeUrl;
  var date = UI.date;

  var kindLabel = { holder_concentration: "Holder concentration", whale_flow: "Whale flow", unlock: "Unlock schedule", listing: "Listing / announcement", social: "Social chatter" };

  function create(panel, shell) {
    var research = null;

    function preload() {
      return api("/api/research/status?limit=100").then(function (data) { research = data; })
        .catch(function () { research = null; });
    }

    function render() {
      var data = research || {};
      var observations = data.observations || [];
      var run = data.run;
      var errors = (run && run.errors) || [];
      var head = '<div class="panel-head"><div><h2>Public-flow research</h2><p class="muted small">On-chain holder flow, published unlocks, exchange announcements and permitted social chatter. Research only: excluded from the promotion gate and never treated as trading evidence.</p></div>' +
        '<div class="actions"><button class="btn btn-accent" data-action="run-research">Run research</button></div></div>';
      var warning = '<div class="notice bad"><b>Not trading evidence.</b> No scan, risk check, broker call or promotion decision reads these observations. Treat every row as a lead to verify at its source.</div>';
      if (!run) {
        panel.innerHTML = head + warning + '<div class="empty"><strong>No research run yet.</strong><br>Run research to fetch public observations for the watchlist.</div>';
        return;
      }
      var sources = run.sources || [];
      var sourceRows = sources.map(function (item) {
        var status = item.status === "ok" ? "long" : "rejected";
        return "<tr><td><b>" + esc(item.source) + '</b></td><td><span class="pill ' + status + '">' + esc(item.status) + '</span></td><td class="mono">' + esc(item.observations || 0) + '</td><td class="muted small">' + esc(item.detail || "") +
          ((item.notes || []).length ? "<br>" + item.notes.map(esc).join("<br>") : "") + "</td></tr>";
      }).join("");
      var runLine = '<div class="card"><h3>Last run #' + esc(run.id) + '</h3><p class="muted small">' + esc(date(run.started_at)) + " → " + esc(run.finished_at ? date(run.finished_at) : "running") + " · " + esc(run.status) + "</p>" +
        (sourceRows ? '<table class="table" style="margin-top:12px"><thead><tr><th>Source</th><th>Status</th><th>New rows</th><th>Detail</th></tr></thead><tbody>' + sourceRows + "</tbody></table>" : '<p class="muted small">' + (run.status === "running" ? "Run in progress; source statuses appear when it finishes." : "This run predates per-source status reporting.") + "</p>") +
        (errors.length ? '<div class="notice"><b>Run error:</b><br>' + errors.map(function (error) { return esc(typeof error === "string" ? error : JSON.stringify(error)); }).join("<br>") + "</div>" : "") + "</div>";
      var cards = observations.map(function (o) {
        var url = safeUrl(o.source_url);
        return '<div class="card"><div class="signal-meta"><span class="pill">' + esc(kindLabel[o.kind] || o.kind) + '</span><span><b>' + esc(o.symbol || "market") + '</b></span><span class="muted">' + esc(date(o.observed_at)) + "</span></div>" +
          "<h3>" + esc(o.title || "Observation") + '</h3><p class="muted small">' + esc(o.summary || "") + "</p>" +
          (url ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + esc(o.source || url) + " ↗</a>" : '<span class="muted small">' + esc(o.source || "source unavailable") + "</span>") + "</div>";
      }).join("");
      panel.innerHTML = head + warning + runLine + (cards ? '<div class="signal-grid">' + cards + "</div>" : '<div class="empty">No observations stored. Check the source errors above.</div>');
    }

    function runResearch(target) {
      target.disabled = true;
      target.textContent = "Fetching…";
      api("/api/research/run", { method: "POST", body: "{}" }).then(function (data) {
        research = data;
        if (data.status === "busy") { shell.toast(data.message, true); render(); return; }
        var counts = (data.run && data.run.counts) || {};
        var added = 0;
        Object.keys(counts).forEach(function (kind) { added += counts[kind] || 0; });
        shell.toast("Research complete: " + added + " new observation(s).");
        render();
      }).catch(function (error) {
        shell.toast(error.message, true);
        target.disabled = false;
        target.textContent = "Run research";
      });
    }

    return {
      render: render,
      preload: preload,
      actions: { "run-research": runResearch },
    };
  }

  window.DeskResearch = { create: create };
})();
