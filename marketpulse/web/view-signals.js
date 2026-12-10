/* Signals view: scanner observations plus the measured signal journal. */
(function () {
  "use strict";

  var UI = window.MarketUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;

  function signed(entry, days) {
    var value = entry["fwd_" + days + "d_pct"];
    if (!UI.isNum(value)) return null;
    return entry.direction === "short" ? -value : value;
  }

  function returnCell(entry, days) {
    var value = signed(entry, days);
    if (value === null) {
      return '<td class="num muted" title="Not enough trading days">\u2014</td>';
    }
    var cls = entry.direction === "neutral" ? "muted" : UI.dirClass(value);
    return '<td class="num ' + cls + '">' + esc(UI.pct(value, 1)) + "</td>";
  }

  function directionLabel(entry) {
    if (entry.direction === "long") return '<span class="up journal-dir">long</span>';
    if (entry.direction === "short") return '<span class="down journal-dir">short</span>';
    return '<span class="muted journal-dir">obs</span>';
  }

  function journalSection(journal) {
    if (!journal || !journal.summary) return "";
    var summary = journal.summary;
    var horizons = journal.horizons || [];
    var entries = journal.entries || [];

    var tiles = horizons.map(function (horizon) {
      var value = horizon.measured ? UI.num(horizon.hit_rate, 1) + "%" : "\u2014";
      var sub = horizon.measured
        ? UI.pct(horizon.avg_return_pct, 2) + " avg \u00b7 " + horizon.measured + " measured"
        : "0 measured \u00b7 " + horizon.pending + " pending";
      return UI.statTile(horizon.days + "-day hit rate", value, sub);
    }).join("");

    var rows = entries.map(function (entry) {
      var when = UI.shortDate(entry.signal_at) +
        (entry.occurrences > 1 ? " \u00b7 " + entry.occurrences + " hits" : "");
      return '<tr>' +
        '<td class="strong">' + esc(entry.symbol) + '<div class="muted small" style="font-weight:400">' + esc(when) + "</div></td>" +
        "<td>" + esc(String(entry.rule).replace(/_/g, " ")) +
          '<div class="muted small">' + esc(entry.source === "sniper" ? "Sniper" : "Scanner") + "</div></td>" +
        "<td>" + directionLabel(entry) + "</td>" +
        '<td class="journal-regime">' + esc(entry.regime || "\u2014") + "</td>" +
        returnCell(entry, 5) + returnCell(entry, 20) + returnCell(entry, 60) +
        "</tr>";
    }).join("");

    var dataThrough = journal.data_through ? "Price data through " + UI.shortDate(journal.data_through) + " " : "";
    var measured = horizons.some(function (horizon) { return horizon.measured; });
    var pending = measured
      ? "A signal becomes measurable when 5, 20 or 60 trading days of price exist after it."
      : "No signal is measurable yet. A signal becomes measurable when 5 trading days of price exist after it.";

    return '<section class="panel journal-panel">' +
      '<div class="panel-head"><div><h2>Signal journal \u00b7 outcomes</h2>' +
        '<p class="muted small">' + esc(summary.scanner_rows || 0) + " scanner signals and " +
          esc(summary.sniper_rows || 0) + " Sniper signals became " + esc(summary.signals || 0) +
          " unique. The same setup on the same bar counts once.</p></div></div>" +
      '<div class="stats">' +
        UI.statTile("Unique signals", String(summary.signals || 0),
          (summary.directional || 0) + " directional \u00b7 " + (summary.neutral || 0) + " observations") +
        tiles +
      "</div>" +
      '<p class="muted small journal-note">' + esc(journal.note) + "</p>" +
      (rows
        ? '<div class="table-wrap"><table class="data"><thead><tr><th>Signal</th><th>Rule</th>' +
            '<th>Direction</th><th>Regime</th><th class="num">5 d</th><th class="num">20 d</th>' +
            '<th class="num">60 d</th></tr></thead><tbody>' + rows + "</tbody></table></div>"
        : '<div class="empty"><strong>No signals stored yet.</strong>Run a scan after price data has been collected.</div>') +
      '<p class="muted small journal-note">' + esc(dataThrough + pending) + "</p>" +
      (journal.skipped && journal.skipped.length
        ? '<p class="muted small journal-note">Skipped: ' + esc(journal.skipped.slice(0, 4).join(", ")) + "</p>"
        : "") +
      "</section>";
  }

  function create(host, shell) {
    var filter = "all";

    function render() {
      return Promise.all([
        api("/api/opportunities?limit=100"),
        api("/api/journal").catch(function () { return null; }),
      ]).then(function (results) {
        var data = results[0];
        var journal = results[1];
        var signals = UI.dedupeSignals(data.signals || []);
        var counts = { high: 0, medium: 0, low: 0 };
        signals.forEach(function (s) { if (counts[s.severity] !== undefined) counts[s.severity]++; });
        var filtered = filter === "all" ? signals : signals.filter(function (s) { return s.severity === filter; });

        host.innerHTML =
          journalSection(journal) +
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
