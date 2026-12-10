/* Sniper desk: backtest lab, walk-forward results, run history and equity chart. */
(function () {
  "use strict";

  var api = window.MarketApi.request;
  var UI = window.SniperUI;
  var esc = UI.esc;
  var num = UI.num;
  var money = UI.money;
  var pct = UI.pct;
  var cls = UI.cls;
  var date = UI.date;
  var epochDate = UI.epochDate;

  function equityChart(points) {
    if (!points.length) return '<div class="muted small">No equity curve.</div>';
    var width = 640, height = 150, pad = 8;
    var values = points.map(function (p) { return Number(p.equity); });
    var min = Math.min.apply(null, values), max = Math.max.apply(null, values);
    var span = max - min || 1;
    var step = points.length > 1 ? (width - pad * 2) / (points.length - 1) : 0;
    var path = values.map(function (v, i) {
      return (i ? "L" : "M") + (pad + i * step).toFixed(1) + "," + (height - pad - ((v - min) / span) * (height - pad * 2)).toFixed(1);
    }).join(" ");
    return '<svg viewBox="0 0 ' + width + " " + height + '" preserveAspectRatio="none" role="img" aria-label="Equity curve"><path d="' + path + '" fill="none" stroke="#0b0b0c" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>';
  }

  // A run's return only means something with the cash, costs and sizing it was measured at.
  function runAssumptions(run) {
    var params = run.params || {};
    var risk = params.risk || {};
    if (params.initial_cash === undefined) return "";
    var sizing = params.sizing === "risk"
      ? "sized by " + esc(num(risk.risk_percent, 2)) + "% risk, no order cap (live cap " + esc(money(risk.max_order_usd)) + ")"
      : "max order " + esc(money(risk.max_order_usd)) + " at " + esc(num(risk.risk_percent, 2)) + "% risk";
    return '<p class="muted small">' + esc(money(params.initial_cash)) + " cash · " + esc(num(params.fee_bps, 0)) + " bps fee · " + esc(num(params.slippage_bps, 0)) + " bps slippage · " + sizing + "</p>";
  }

  function backtestResult(run, status) {
    if (run.status === "failed") return '<div class="notice bad">Backtest failed: ' + esc(run.error || "unknown error") + "</div>";
    var m = run.metrics || {};
    var g = run.gate || {};
    var folds = g.fold_results || [];
    var scope = g.method === "walk_forward" ? "OOS" : "Run";
    var metrics = [
      [scope + " trades", m.trades || 0], ["Folds", folds.length || m.folds || 0], [scope + " return", pct(m.total_return_pct)],
      [scope + " CAGR", pct(m.cagr_pct)], [scope + " max DD", num(m.max_drawdown_pct, 2) + "%"], [scope + " Sharpe", num(m.sharpe, 2)],
      [scope + " profit factor", num(m.profit_factor, 2)], [scope + " win rate", num(m.win_rate_pct, 1) + "%"],
      [scope + " concentration", m.concentration == null ? "—" : num(m.concentration * 100, 1) + "%"], [scope + " avg trade return", pct(m.expectancy_pct)],
    ].map(function (row) { return '<div class="metric"><div class="k">' + esc(row[0]) + '</div><div class="v">' + esc(row[1]) + "</div></div>"; }).join("");
    var checks = (g.checks || []).map(function (c) {
      var label = g.method !== "walk_forward" && c.name === "oos_expectancy" ? "oos_expectancy (account)" : c.name;
      return '<div class="check"><span class="' + (c.passed ? "ok" : "no") + '">' + (c.passed ? "✓" : "×") + "</span><span>" + esc(label + ": " + (c.detail || "")) + "</span></div>";
    }).join("");
    var failed = (g.checks || []).filter(function (c) { return !c.passed; });
    var current = status && status.gate && status.gate.backtest && status.gate.backtest.run_id === run.id;
    var verdictNote = !g.passed && failed.length
      ? "It made " + pct(m.expectancy_pct) + " per trade across " + (m.trades || 0) + " out-of-sample trades, but the gate still fails it: " + failed.map(function (c) { return c.detail || c.name; }).join("; ") + "." +
        (current ? " This is the run the live gate is reading, which is why the strip above says NOT PASSED." : "")
      : "";
    var trades = (run.trades || []).slice(-12).reverse().map(function (t) {
      return "<tr><td>" + esc(t.symbol) + '</td><td class="mono">' + esc(t.fold || "—") + '</td><td class="mono">' + esc(epochDate(t.entry_ts)) + '</td><td class="mono">' + esc(num(t.entry, 4)) + '</td><td class="mono">' + esc(num(t.exit, 4)) + '</td><td class="mono ' + cls(t.pnl) + '">' + esc(money(t.pnl)) + '</td><td class="mono">' + esc(num(t.pnl_pct, 2)) + "%</td><td>" + esc(t.reason || "") + "</td></tr>";
    }).join("");
    var foldRows = folds.map(function (f) {
      var fm = f.metrics || {};
      var selection = f.selection || null;
      var pick = null;
      if (selection && selection.candidates) {
        pick = selection.candidates.filter(function (c) { return c.rule === f.selected_rule; })[0] || null;
      }
      var why = selection
        ? (selection.qualified
          ? "in-sample: " + (pick ? pick.trades + " trades, " + pct(pick.expectancy_pct) : "chosen")
          : (selection.reason || "no rule qualified; control used"))
        : "fixed rule";
      var regime = f.regime || {};
      return "<tr><td>#" + esc(f.fold) + '</td><td class="muted">' + esc(epochDate(f.test_start_ts)) + " → " + esc(epochDate(f.test_end_ts)) + '</td><td><b>' + esc(f.selected_rule || "composite") + '</b><div class="muted small">' + esc(why) + '</div></td><td class="mono">' + esc(regime.label || "—") + '</td><td class="mono">' + esc(fm.trades || 0) + '</td><td class="mono ' + cls(fm.total_return_pct) + '">' + esc(pct(fm.total_return_pct)) + '</td><td class="mono ' + cls(fm.expectancy_pct) + '">' + esc(pct(fm.expectancy_pct)) + '</td><td class="mono">' + esc(num(fm.max_drawdown_pct, 2) + "%") + "</td></tr>";
    }).join("");
    var foldTable = folds.length ? '<h3 style="margin-top:14px">Walk-forward folds</h3><p class="muted small">Each fold measures the rules on its expanding in-sample history, then trades the pick with fresh cash out of sample. Nothing later than the fold end is visible. The regime column is the shared BTC-or-SOL filter resolved at the fold end.</p><div class="table-wrap"><table class="table"><thead><tr><th>Fold</th><th>Out-of-sample window</th><th>Rule selected in-sample</th><th>Regime at fold end</th><th>Trades</th><th>Return</th><th>Avg trade %</th><th>Max DD</th></tr></thead><tbody>' + foldRows + "</tbody></table></div>" : "";
    var gateName = g.method === "walk_forward" ? "Walk-forward" : "Holdout";
    return '<div class="gate ' + (g.passed ? "pass" : "fail") + '"><div class="gate-head"><h3>' + gateName + " verdict: " + (g.passed ? "PASS" : "NOT PASSED") + '</h3><span class="pill ' + (g.passed ? "long" : "rejected") + '">' + esc(g.passed ? "stored pass" : "stored fail") + '</span></div><div class="check-list">' + checks + "</div>" +
      (verdictNote ? '<p class="desk-note">' + esc(verdictNote) + "</p>" : "") +
      '<p class="muted small">Stored result of run #' + esc(run.id) + ". The live gate reads the newest completed run for the configured strategy, ignores evidence older than 30 days, and also requires 20 closed paper trades with positive net expectancy.</p></div>" +
      '<div class="metric-grid" style="margin-top:12px">' + metrics + "</div>" + foldTable +
      '<div class="chart-wrap" style="margin-top:12px">' + equityChart(run.equity || []) + "</div>" +
      (trades ? '<h3 style="margin-top:14px">Out-of-sample trades</h3><div class="table-wrap"><table class="table"><thead><tr><th>Asset</th><th>Fold</th><th>Entry</th><th>In</th><th>Out</th><th>P&L</th><th>%</th><th>Exit</th></tr></thead><tbody>' + trades + "</tbody></table></div>" : "");
  }

  function create(panel, shell) {
    var backtests = [];
    var run = null;

    function preload() {
      return api("/api/trading/backtests").then(function (data) {
        backtests = data.backtests || [];
        if (!run && backtests.length && backtests[0].status === "completed") {
          return api("/api/trading/backtests/" + backtests[0].id).then(function (selected) { run = selected; })
            .catch(function () {});
        }
      });
    }

    function openRun(id) {
      return api("/api/trading/backtests/" + id).then(function (selected) {
        run = selected;
        shell.render();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function render(status) {
      var universe = status.universe || [];
      var storedBars = universe.reduce(function (sum, item) { return sum + (item.bars || 0); }, 0);
      var options = universe.map(function (item) {
        return '<label class="check"><input type="checkbox" value="' + esc(item.symbol) + '"' + (item.bars ? " checked" : "") + "> " + esc(item.symbol) + ' <span class="muted small">' + esc(item.bars) + " bars</span></label>";
      }).join("");
      var strategies = status.strategies || [];
      var active = status.strategy || "search";
      var strategyOptions = strategies.map(function (rule) {
        return '<option value="' + esc(rule.id) + '"' + (rule.id === active ? " selected" : "") + ">" + esc(rule.label) + "</option>";
      }).join("");
      var form = '<div class="card"><h2>Run a backtest</h2><p class="muted small">Rolling walk-forward: five sequential out-of-sample folds. Each fold measures every candidate rule on its own in-sample window, picks the winner there, and only then trades it out of sample. Signals fill at the next daily open, with stop-first handling and 10 bps + 50 bps costs.</p>' +
        '<div class="field"><label>Universe</label><div class="check-list">' + options + "</div>" +
        (storedBars ? "" : '<p class="notice">No daily bars stored yet. Press <b>Backfill 2,000 days</b> below to fetch free public history, then run the backtest.</p>') + "</div>" +
        '<div class="field"><label>Strategy</label><select id="bt-strategy">' + strategyOptions + '</select><p class="muted small">Rule search never reads out-of-sample data to choose; with no positive in-sample rule a fold falls back to the composite control and says so.</p></div>' +
        '<div class="form-grid"><div class="field"><label>Initial cash</label><input id="bt-cash" type="number" value="10000" min="100" step="100"></div>' +
        '<div class="field"><label>Fee bps</label><input id="bt-fee" type="number" value="10" min="0" step="1"></div>' +
        '<div class="field"><label>Slippage bps</label><input id="bt-slip" type="number" value="50" min="0" step="5"></div></div>' +
        '<div class="actions"><button class="btn btn-accent" data-action="run-backtest">Run backtest</button><button class="btn" data-action="backfill">Backfill 2,000 days</button></div>' +
        '<div id="bt-status" class="muted small"></div></div>';
      var results = '<div class="card">' + (run
        ? '<div class="panel-head"><div><h2>Results · run #' + esc(run.id) + '</h2><p class="muted small">' + esc(date(run.created_at)) + " · strategy " + esc(run.strategy || "—") + " · stored result, not the live gate</p>" + runAssumptions(run) + "</div></div>" + backtestResult(run, status)
        : '<h2>Results</h2><div class="empty"><strong>No run selected.</strong><br>Run a backtest above, or open a stored run from Recent runs below.</div>') + "</div>";
      var history = backtests.length ? '<div class="card"><h3>Recent runs</h3><div class="table-wrap"><table class="table"><thead><tr><th>#</th><th>When</th><th>Trades</th><th>Return</th><th>Max DD</th><th>Stored verdict</th></tr></thead><tbody>' +
        backtests.map(function (r) {
          var m = r.metrics || {};
          var g = r.gate || {};
          var open = run && run.id === r.id;
          return "<tr" + (open ? ' class="selected"' : "") + "><td><button class=\"btn btn-sm\" data-action=\"open-run\" data-id=\"" + esc(r.id) + '">#' + esc(r.id) + "</button>" + (open ? '<div class="muted small">viewing</div>' : "") + '</td><td>' + esc(date(r.created_at)) + '</td><td class="mono">' + esc(m.trades || 0) + '</td><td class="mono ' + cls(m.total_return_pct) + '">' + esc(pct(m.total_return_pct)) + '</td><td class="mono">' + esc(num(m.max_drawdown_pct, 2) + "%") + '</td><td>' + (g.passed ? '<span class="pill long">pass</span>' : '<span class="pill rejected">fail</span>') + "</td></tr>";
        }).join("") + "</tbody></table></div></div>" : '<div class="card"><h3>Recent runs</h3><div class="empty">No stored runs yet. Your first completed backtest will appear here with its stored verdict.</div></div>';
      panel.innerHTML = '<div class="panel-head"><div><h2>Backtest lab</h2><p class="muted small">The gate is deliberately strict: aggregate out-of-sample trades across rolling folds, positive expectancy after costs, and a drawdown cap.</p></div></div><div class="backtest-layout">' + form + results + "</div>" + history;
    }

    function runBacktest() {
      var symbols = Array.prototype.slice.call(panel.querySelectorAll('input[type="checkbox"]:checked')).map(function (c) { return c.value; });
      if (!symbols.length) { shell.toast("Pick at least one asset.", true); return; }
      var body = {
        symbols: symbols,
        strategy: document.getElementById("bt-strategy").value,
        initial_cash: Number(document.getElementById("bt-cash").value || 10000),
        fee_bps: Number(document.getElementById("bt-fee").value || 10),
        slippage_bps: Number(document.getElementById("bt-slip").value || 50),
      };
      var status = document.getElementById("bt-status");
      if (status) status.textContent = "Running over stored daily bars…";
      api("/api/trading/backtests", { method: "POST", body: JSON.stringify(body) }).then(function (result) {
        run = result;
        shell.toast("Backtest #" + result.id + " complete.");
        return shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); if (status) status.textContent = ""; });
    }

    return {
      render: render,
      preload: preload,
      actions: { "run-backtest": runBacktest, "open-run": function (target) { openRun(target.getAttribute("data-id")); } },
    };
  }

  window.DeskBacktest = { create: create };
})();
