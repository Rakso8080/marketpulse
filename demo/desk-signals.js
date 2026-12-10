/* Sniper desk: signal board, last-scan decisions and signal actions. */
(function () {
  "use strict";

  var api = window.MarketApi.request;
  var UI = window.SniperUI;
  var esc = UI.esc;
  var num = UI.num;
  var money = UI.money;
  var safeUrl = UI.safeUrl;
  var pct = UI.pct;
  var date = UI.date;
  var epochDate = UI.epochDate;

  function level(k, v, digits) {
    return '<div class="level"><div class="k">' + esc(k) + '</div><div class="v">' + esc(num(v, digits || 2)) + "</div></div>";
  }

  function fmtFact(f) {
    var v = f.value;
    if (v && typeof v === "object") return JSON.stringify(v);
    return String(v) + (f.unit ? " " + f.unit : "");
  }

  function signalCard(sig, mode) {
    var rejected = sig.status === "rejected";
    var facts = (sig.facts || []).slice(0, 6);
    var evidence = (sig.evidence || []).slice(0, 4);
    var checks = (sig.risk && sig.risk.checks) || [];
    return '<article class="signal-card ' + (rejected ? "rejected" : "") + '">' +
      '<div class="signal-top"><div><div class="signal-sym">' + esc(sig.symbol) + '</div><div class="signal-strategy">' + esc(sig.strategy) + " · " + esc(sig.status) + '</div></div>' +
      '<div class="signal-price">' + esc(num(sig.entry, sig.entry < 1 ? 5 : 2)) + '<small>entry reference</small></div></div>' +
      '<div class="signal-levels">' +
      level("Entry", sig.entry, sig.entry < 1 ? 5 : 2) +
      level("Stop", sig.stop, sig.stop < 1 ? 5 : 2) +
      level("Target", sig.target, sig.target < 1 ? 5 : 2) +
      "</div>" +
      '<div class="signal-meta"><span class="pill ' + (rejected ? "rejected" : "long") + '">' + (rejected ? "rejected" : "long candidate") + "</span>" +
      '<span>R:R <b>' + esc(num(sig.rr, 2)) + "</b></span><span>size <b>" + esc(money(sig.size_usd)) + "</b></span>" +
      '<span>confidence <b>' + esc(num((sig.confidence || 0) * 100, 0)) + "%</b></span></div>" +
      (sig.reason ? '<div class="notice">' + esc(sig.reason) + "</div>" : "") +
      '<div class="signal-facts">' + facts.map(function (f) {
        return '<div class="fact-row"><span>' + esc(f.label || f.key) + '</span><span>' + esc(fmtFact(f)) + "</span></div>";
      }).join("") + "</div>" +
      (checks.length ? '<details><summary class="muted small">Risk checks (' + checks.filter(function (c) { return c.passed; }).length + "/" + checks.length + " passed)</summary><div class=\"check-list\">" +
        checks.map(function (c) { return '<div class="check"><span class="' + (c.passed ? "ok" : "no") + '">' + (c.passed ? "✓" : "×") + "</span><span>" + esc(c.name + ": " + c.message) + "</span></div>"; }).join("") +
        "</div></details>" : "") +
      (evidence.length ? '<div class="evidence">' + evidence.map(function (e) {
        var url = safeUrl(e.url);
        return url ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + esc(e.description || e.source || url) + "</a>" : '<span class="muted">' + esc(e.description || e.source || "evidence") + "</span>";
      }).join("") + "</div>" : "") +
      '<div class="card-actions"><button class="btn btn-sm" data-action="explain" data-id="' + esc(sig.id) + '">Explain</button>' +
      (!rejected && sig.status === "new" ? '<button class="btn btn-sm btn-accent" data-action="execute" data-id="' + esc(sig.id) + '">' + (mode === "live" ? "Send live" : "Paper buy") + "</button>" : "") +
      "</div></article>";
  }

  function regimeVeto(regime, ruleMeta) {
    return !!(regime && regime.risk_off && ruleMeta && /risk-off/i.test(ruleMeta.detail || ""));
  }

  function scanWhy(result, ruleMeta) {
    var reason = result.reason || "";
    var regime = result.regime || {};
    if (!reason) return "—";
    if (!regimeVeto(regime, ruleMeta) || !/^no qualified setup for rule /.test(reason)) return reason;
    if (!regime.available) return "Regime unavailable; rule failed closed";
    var figures = [];
    if (typeof regime.change_20d_pct === "number") figures.push("20d " + pct(regime.change_20d_pct, 1));
    if (regime.trend === "down") figures.push("close < SMA20 < SMA50");
    return "Vetoed: " + (regime.source || "regime") + (figures.length ? " " + figures.join(", ") : " risk-off");
  }

  function lastScanCard(scan, status) {
    if (!scan) return '<div class="card"><h3>Last scan</h3><div class="empty">No scan stored yet. Run one to see every symbol decision.</div></div>';
    var results = scan.results || [];
    var regime = scan.regime || {};
    var ruleMeta = (status.strategies || []).filter(function (item) { return item.id === scan.rule; })[0];
    var scanned = Date.parse(scan.scanned_at || "");
    var lag = isFinite(scanned) && regime.as_of
      ? Math.floor(scanned / 86400000) - Math.floor(Number(regime.as_of) / 86400)
      : 0;
    var note;
    if (!scan.signal_count) {
      note = "The desk stood down: " + results.length + " assets were read and none produced a " + (scan.rule || "qualified") + " setup.";
      if (regime.label) note += " Regime: " + regime.label + (regime.risk_off ? " (risk-off)" : "") + ".";
      if (regimeVeto(regime, ruleMeta)) note += " The " + scan.rule + " rule is blocked in that regime.";
      note += " A no-trade is the rule working, not a failed scan.";
    } else {
      note = scan.signal_count + " signal(s) stored this scan under " + (scan.rule || "the rule") + ".";
      if (regime.label) note += " Regime: " + regime.label + ".";
    }
    if (regime.label) {
      if (regime.available) {
        note += " The regime series is " + (regime.source || "unknown") + " with " + (regime.bars || 0) + " bars, as of " + epochDate(regime.as_of) + (lag >= 1 ? " — " + lag + " day" + (lag === 1 ? "" : "s") + " older than this scan" : "") + ".";
      } else {
        note += " No regime series had the minimum bars; the rule failed closed.";
      }
    }
    var rows = results.map(function (o) {
      var outcome = o.execution === "blocked" ? "blocked" : (o.outcome || "skipped");
      var pill = outcome === "signal" ? "long" : outcome === "rejected" || outcome === "blocked" ? "rejected" : "";
      var regime = o.regime && o.regime.label ? o.regime.label : "—";
      var why = scanWhy(o, ruleMeta);
      if (o.execution === "blocked" && o.preflight) {
        why = "Preflight blocked: " + (o.preflight.reason || "failed");
      } else if (o.preflight) {
        why = (o.preflight.passed ? "Preflight passed. " : "Preflight not ready: " + (o.preflight.reason || "failed") + ". ") + why;
      }
      return "<tr><td><b>" + esc(o.symbol) + '</b></td><td class="mono" data-label="Bars">' + esc(o.bars || 0) + '</td><td class="mono" data-label="Regime">' + esc(regime) + '</td><td data-label="Outcome"><span class="pill ' + pill + '">' + esc(outcome) + '</span></td><td class="muted small scan-why" data-label="Why">' + esc(why) + "</td></tr>";
    }).join("");
    return '<div class="card"><div class="panel-head"><div><h3>Last scan</h3><p class="muted small">' + esc(date(scan.scanned_at)) + " · " + esc(scan.mode) + " · rule " + esc(scan.rule || "—") + " · " + esc(scan.signal_count || 0) + " signal(s). " + esc(scan.message || "Every symbol decision is shown, including stand-downs.") + "</p></div></div>" +
      '<p class="desk-note">' + esc(note) + " A signal is not an order: automatic entries must also pass the pre-trade test." + "</p>" +
      (rows ? '<table class="table scan-table"><thead><tr><th>Asset</th><th>Bars</th><th>Regime</th><th>Outcome</th><th>Why</th></tr></thead><tbody>' + rows + "</tbody></table>" : '<div class="empty">This scan stored no per-symbol rows (for example, it was refused before the universe was read).</div>') + "</div>";
  }

  function create(panel, shell) {
    function render(status) {
      var signals = status.signals || [];
      var head = '<div class="panel-head"><div><h2>Signal board</h2><p class="muted small">Daily-bar setups after the UTC close. A rejected signal is kept so you can see why the desk did nothing.</p></div>' +
        '<div class="actions"><button class="btn btn-accent" data-action="scan">Run scan</button><button class="btn" data-action="backfill">Backfill history</button></div></div>';
      var scan = lastScanCard(status.last_scan, status);
      if (!signals.length) {
        panel.innerHTML = head + scan + '<div class="empty"><strong>No signals stored yet.</strong><br>Run a scan. The strategy only emits a setup when its deterministic rules fire; no setup is a valid result.</div>';
        return;
      }
      panel.innerHTML = head + scan + '<div class="signal-grid">' + signals.map(function (sig) { return signalCard(sig, status.mode); }).join("") + "</div>";
    }

    function scan(target) {
      target.disabled = true;
      api("/api/trading/scan", { method: "POST", body: JSON.stringify({ execute_paper: false }) }).then(function (data) {
        if (data.quotes && data.quotes.error) {
          shell.toast("Quote refresh failed: " + data.quotes.error, true);
        } else if ((data.signals || []).length) {
          shell.toast("Scan complete: " + data.signals.length + " signal(s).");
        } else {
          var skipped = data.skipped || [];
          var recorded = skipped.filter(function (item) { return /already recorded/.test(item.reason); }).length;
          var detail = recorded ? " (" + recorded + " already recorded for this bar)" : (skipped.length ? " (" + skipped[0].reason + ")" : "");
          shell.toast("Scan complete: no new setups" + detail + ".");
        }
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); target.disabled = false; });
    }

    function execute(target) {
      api("/api/trading/execute/" + target.getAttribute("data-id"), { method: "POST", body: "{}" }).then(function (data) {
        shell.toast("Order recorded: " + (data.signature || data.position_id || "paper fill"));
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function explain(target) {
      shell.showModal('<h3>Reading the signal</h3><p class="muted small">Loading verified facts…</p>');
      api("/api/trading/signals/" + target.getAttribute("data-id") + "/explain", { method: "POST", body: "{}" }).then(function (data) {
        var facts = (data.verified_facts || []).map(function (f) { return "<div>" + esc(f) + "</div>"; }).join("");
        var evidence = (data.evidence || []).map(function (e) {
          var url = safeUrl(e.url);
          return url ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + esc(e.description || e.source || url) + "</a>" : esc(e.description || e.source || "evidence");
        }).join("<br>");
        shell.showModal('<h3>' + esc(data.symbol) + " · " + esc(data.strategy) + "</h3>" +
          '<div class="facts-block"><b>Verified facts</b>' + (facts || '<span class="muted">No facts stored.</span>') + "</div>" +
          (data.interpretation ? '<div class="ai-block"><b>AI interpretation · not a fact</b>\n' + esc(data.interpretation) + "</div>" : '<div class="notice">' + esc(data.ai_note || "AI interpretation is not available; only verified facts are shown.") + "</div>") +
          (evidence ? '<div class="facts-block"><b>Evidence</b>' + evidence + "</div>" : "") +
          '<div class="notice">Entry, stop and target are deterministic rules. The AI cannot change them.</div>' +
          '<div class="actions"><button class="btn" data-action="close-modal">Close</button></div>');
      }).catch(function (error) {
        shell.showModal('<h3>Could not explain</h3><div class="notice bad">' + esc(error.message) + '</div><div class="actions"><button class="btn" data-action="close-modal">Close</button></div>');
      });
    }

    return {
      render: render,
      actions: { scan: scan, execute: execute, explain: explain },
    };
  }

  window.DeskSignals = { create: create };
})();
