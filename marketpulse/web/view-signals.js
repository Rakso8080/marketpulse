/* Signals view: filterable scanner observations over stored data. */
(function () {
  "use strict";

  var UI = window.MarketUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;

  function create(host, shell) {
    var filter = "all";

    function render() {
      return api("/api/opportunities?limit=100").then(function (data) {
        var signals = UI.dedupeSignals(data.signals || []);
        var counts = { high: 0, medium: 0, low: 0 };
        signals.forEach(function (s) { if (counts[s.severity] !== undefined) counts[s.severity]++; });
        var filtered = filter === "all" ? signals : signals.filter(function (s) { return s.severity === filter; });

        host.innerHTML =
          '<div class="stats">' +
            UI.statTile("Signals (7d)", String(signals.length), "since " + new Date(data.since).toLocaleDateString("en-US", { month: "short", day: "numeric" })) +
            UI.statTile("High severity", String(counts.high), "largest moves first") +
            UI.statTile("Medium", String(counts.medium), "watch these") +
            UI.statTile("Low", String(counts.low), "informational") +
          "</div>" +
          '<section class="panel"><div class="panel-head"><h2>Opportunities</h2>' +
            '<div class="chips">' + ["all", "high", "medium", "low"].map(function (v) {
              return '<button class="chip ' + (filter === v ? "active" : "") + '" data-filter="' + v + '">' + v + "</button>";
            }).join("") + "</div></div>" +
            (filtered.length
              ? '<div class="table-wrap"><table class="data"><thead><tr><th>Asset</th><th>Signal</th><th>Severity</th><th class="num">Score</th><th>When</th></tr></thead><tbody>' +
                filtered.map(function (s) {
                  return '<tr class="clickable" data-symbol="' + esc(s.symbol) + '">' +
                    '<td class="strong">' + esc(s.symbol) + '<div class="muted small" style="font-weight:400">' + esc(s.name) + "</div></td>" +
                    "<td>" + esc(s.headline) + '<div class="muted small">' + esc(String(s.signal_type).replace(/_/g, " ")) + "</div></td>" +
                    '<td><span class="sev ' + esc(s.severity) + '">' + esc(s.severity) + "</span></td>" +
                    '<td class="num">' + esc(UI.num(s.score, 1)) + "</td>" +
                    '<td class="muted nowrap">' + esc(UI.timeAgo(s.created_at)) + "</td></tr>";
                }).join("") + "</tbody></table></div>"
              : UI.placeholder("No " + (filter === "all" ? "" : filter + " ") + "signals", "Run a scan after syncing price history.", '<button class="btn" data-action="scan">Run scan</button>')) +
          "</section>" +
          '<div class="disclaimer-box"><span class="ico">' + UI.svgIcon("info") + "</span><span>Signals are deterministic rule matches over stored data, not recommendations or predictions. Thresholds are configurable through <code>POST /api/scan</code>.</span></div>";

        Array.prototype.forEach.call(host.querySelectorAll("[data-filter]"), function (btn) {
          btn.addEventListener("click", function () {
            filter = btn.getAttribute("data-filter");
            render();
          });
        });
        Array.prototype.forEach.call(host.querySelectorAll("tr[data-symbol]"), function (row) {
          row.addEventListener("click", function () { shell.go("#/asset/" + encodeURIComponent(row.getAttribute("data-symbol"))); });
        });
      });
    }

    return { render: render };
  }

  window.SignalsView = { create: create };
})();
