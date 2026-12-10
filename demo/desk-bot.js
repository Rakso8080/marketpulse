/* Sniper desk: bot mode, caps, promotion evidence and wallet actions. */
(function () {
  "use strict";

  var api = window.MarketApi.request;
  var UI = window.SniperUI;
  var esc = UI.esc;
  var num = UI.num;
  var money = UI.money;
  var pct = UI.pct;
  var cls = UI.cls;
  var ago = UI.ago;
  var date = UI.date;

  function deploymentLine(status, caps) {
    var equity = (status.paper && status.paper.equity) || 0;
    if (!equity || !caps.risk_percent) return "";
    var risk = equity * caps.risk_percent / 100;
    return '<p class="muted small">Sizing: paper entries use the ' + esc(num(caps.risk_percent, 2)) + "% risk budget (" + esc(money(risk)) + " at the current equity) with no order cap; live entries are hard-capped at " + esc(money(caps.max_order_usd)) + ".</p>";
  }

  function field(label, id, value, type, step) {
    return '<div class="field"><label>' + esc(label) + '</label><input id="' + id + '" type="' + (type || "text") + '"' + (step ? ' step="' + step + '"' : "") + ' value="' + esc(value === undefined || value === null ? "" : value) + '"></div>';
  }

  function create(panel, shell) {
    var wallet = null;

    function preload() {
      return api("/api/trading/wallet").then(function (data) { wallet = data; });
    }

    function render(status) {
      var s = status;
      var caps = s.caps || {};
      var readiness = s.readiness || [];
      var gate = s.gate || {};
      var bt = gate.backtest || {};
      var evidence = gate.paper || {};
      var bot = wallet && wallet.bot;
      var phantom = wallet && wallet.phantom;
      var modeOptions = ["research", "paper", "live"].map(function (m) { return '<option value="' + m + '"' + (s.mode === m ? " selected" : "") + ">" + m + "</option>"; }).join("");
      var strategyOptions = (s.strategies || []).map(function (rule) { return '<option value="' + esc(rule.id) + '"' + (s.strategy === rule.id ? " selected" : "") + ">" + esc(rule.label) + "</option>"; }).join("");
      var killHtml = s.kill_reason ? '<div class="notice bad"><b>Kill switch engaged:</b> ' + esc(s.kill_reason) + "</div>" : "";
      var readinessHtml = readiness.length ? '<div class="notice bad"><b>Live is blocked:</b><br>' + readiness.map(esc).join("<br>") + "</div>" : '<div class="notice ok">Live preconditions are met. Arming still requires the typed confirmation.</div>';
      var counted = Number(evidence.trades || 0);
      var need = Number(evidence.min_trades || 20);
      var rule = evidence.rule || s.strategy || "the configured rule";
      var liveSymbols = (evidence.live_symbols || []).join(", ");
      var closedPaper = (s.signals || []).filter(function (sig) { return sig.status === "closed"; })
        .sort(function (a, b) { return String(b.created_at || "").localeCompare(String(a.created_at || "")); });
      var evidenceNote;
      if (counted > 0) {
        evidenceNote = counted + " of " + need + " counted, at " + pct(evidence.expectancy_pct) + " average expectancy. The gate needs " + need + " closed " + rule + " trades on " + liveSymbols + ".";
      } else if (closedPaper.length) {
        var last = closedPaper[0];
        var names = closedPaper.map(function (sig) { return sig.symbol; }).join(" and ");
        var rules = closedPaper.map(function (sig) { return sig.strategy; }).filter(function (value, index, list) { return list.indexOf(value) === index; }).join(" and ");
        var sizes = closedPaper.map(function (sig) { return sig.size_usd; });
        var sameSize = sizes.every(function (value) { return value === sizes[0]; });
        var atCap = sameSize && sizes[0] === caps.max_order_usd;
        evidenceNote = "None of the " + closedPaper.length + " stored closed paper signals counts yet: " + names + " were recorded " + date(last.created_at) + " (" + ago(last.created_at) + ") under " + rules +
          (sameSize ? ", " + (closedPaper.length > 1 ? "both" : "each") + " at " + money(sizes[0]) + (atCap ? " — sized by the order cap, not today's risk budget" : "") : "") +
          ". The gate counts closed " + rule + " trades on " + liveSymbols + "; " + need + " are required.";
      } else {
        evidenceNote = "No paper trade has closed yet. The gate needs " + need + " closed " + rule + " trades on " + liveSymbols + " with average expectancy above " + num(evidence.min_expectancy_pct, 2) + "%.";
      }
      var evidenceHtml = '<div class="card"><h3>Promotion evidence</h3>' +
        '<div class="wallet-line"><span class="muted">Configured strategy</span><span>' + esc(s.strategy || "—") + "</span></div>" +
        '<div class="wallet-line"><span class="muted">Backtest</span><span>' + (bt.run_id ? "#" + esc(bt.run_id) + " · " + (bt.passed ? "passed" : "failed") : "none") + "</span></div>" +
        '<div class="wallet-line"><span class="muted">Regime at last fold</span><span>' + esc(bt.regime && bt.regime.last ? bt.regime.last.label : "—") + "</span></div>" +
        '<div class="wallet-line"><span class="muted">Paper trades</span><span>' + esc(counted) + " / " + esc(need) + "</span></div>" +
        '<div class="wallet-line"><span class="muted">Paper expectancy</span><span class="' + cls(evidence.expectancy_pct) + '">' + esc(evidence.trades ? pct(evidence.expectancy_pct) : "—") + "</span></div>" +
        '<div class="wallet-line"><span class="muted">Evidence basis</span><span>' + esc(evidence.basis || "—") + "</span></div>" +
        '<div class="wallet-line"><span class="muted">Last counted close</span><span>' + (evidence.last_closed_at ? esc(date(evidence.last_closed_at)) : "none yet") + "</span></div>" +
        '<p class="desk-note">' + esc(evidenceNote) + "</p>" +
        '<p class="muted small">The gate reads the newest backtest for the configured strategy; change the strategy here to adopt a rule search. It is checked again for every arm, scan, execution and guard. Evidence older than 30 days is ignored.</p></div>';
      var walletHtml = '<div class="card"><h3>Dedicated bot wallet</h3>' +
        (bot ? '<div class="wallet-line"><span class="muted">Address</span><span class="addr">' + esc(bot.address) + '</span></div><div class="wallet-line"><button class="btn btn-sm" data-action="copy-address" data-address="' + esc(bot.address) + '">Copy</button><button class="btn btn-sm" data-action="load-balances">Load balances</button></div><div id="balances" class="muted small"></div>' :
          '<p class="muted small">Create a separate hot wallet for the bot. Phantom stays read-only; the bot never asks for your seed phrase.</p><button class="btn btn-accent" data-action="create-wallet">Create bot wallet</button>') +
        "</div>" +
        '<div class="card"><h3>Phantom (read-only)</h3>' + (phantom ? '<div class="wallet-line"><span class="muted">Watching</span><span class="addr">' + esc(phantom.address) + "</span></div>" : '<p class="muted small">Connect Phantom to display the address only. No signature and no key material is requested.</p><button class="btn" data-action="connect-phantom">Connect Phantom</button>') + "</div>";
      panel.innerHTML = '<div class="panel-head"><div><h2>Bot &amp; wallet</h2><p class="muted small">Caps are enforced before every order. Live starts disarmed after restart; open positions are guard-only until you re-arm.</p></div></div>' +
        killHtml +
        readinessHtml +
        '<div class="backtest-layout"><div class="card"><h3>Mode and caps</h3><div class="form-grid">' +
        '<div class="field"><label>Mode</label><select id="cfg-mode">' + modeOptions + "</select></div>" +
        '<div class="field"><label>Strategy</label><select id="cfg-strategy">' + strategyOptions + "</select></div>" +
        field("Risk % / trade", "cfg-risk", caps.risk_percent, "number", "0.1") +
        field("Daily loss %", "cfg-daily", caps.daily_loss_percent, "number", "0.1") +
        field("Max positions", "cfg-maxpos", caps.max_positions, "number", "1") +
        field("Max asset %", "cfg-asset", caps.max_asset_percent, "number", "1") +
        field("Max invested %", "cfg-invested", caps.max_invested_percent, "number", "1") +
        field("Live order cap USD", "cfg-order", caps.max_order_usd, "number", "1") +
        field("Slippage bps", "cfg-slip", caps.slippage_bps, "number", "1") +
        field("Scan time UTC", "cfg-time", s.scan_time_utc || "00:10", "text") +
        "</div>" + deploymentLine(s, caps) + '<div class="actions"><button class="btn btn-accent" data-action="save-bot">Save caps</button>' +
        (s.armed ? '<button class="btn" data-action="disarm">Disarm live</button>' : readiness.length ? '<button class="btn" disabled title="Resolve the blockers above first">Live blocked</button>' : '<button class="btn btn-danger" data-action="arm">Arm live</button>') +
        '<button class="btn btn-danger" data-action="pause">Pause</button><button class="btn btn-danger" data-action="panic">Panic close</button></div>' +
        '<p class="muted small">A sleeping Mac cannot enforce a stop. Keep the app running while live positions are open.</p></div>' +
        '<div style="display:flex;flex-direction:column;gap:14px">' + evidenceHtml + walletHtml + "</div></div>";
    }

    function saveBot() {
      var body = {
        mode: document.getElementById("cfg-mode").value,
        strategy: document.getElementById("cfg-strategy").value,
        risk_percent: Number(document.getElementById("cfg-risk").value),
        daily_loss_percent: Number(document.getElementById("cfg-daily").value),
        max_positions: Number(document.getElementById("cfg-maxpos").value),
        max_asset_percent: Number(document.getElementById("cfg-asset").value),
        max_invested_percent: Number(document.getElementById("cfg-invested").value),
        max_order_usd: Number(document.getElementById("cfg-order").value),
        slippage_bps: Number(document.getElementById("cfg-slip").value),
        scan_time_utc: document.getElementById("cfg-time").value,
      };
      api("/api/trading/bot", { method: "POST", body: JSON.stringify(body) }).then(function () {
        shell.toast("Caps saved.");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function arm() {
      var phrase = window.prompt("This places real orders with real money.\nType ARM LIVE to continue:");
      if (phrase !== "ARM LIVE") return;
      api("/api/trading/bot", { method: "POST", body: JSON.stringify({ action: "arm", confirm: phrase }) }).then(function () {
        shell.toast("Live armed. Caps are active.");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function disarm() {
      api("/api/trading/bot", { method: "POST", body: JSON.stringify({ action: "disarm" }) }).then(function () {
        shell.toast("Live disarmed.");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function pause() {
      api("/api/trading/bot", { method: "POST", body: JSON.stringify({ action: "kill", close_positions: false }) }).then(function () {
        shell.toast("Paused. No new entries.");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function panic() {
      if (!window.confirm("Market-close every open position? This can realise losses immediately.")) return;
      api("/api/trading/bot", { method: "POST", body: JSON.stringify({ action: "kill", close_positions: true }) }).then(function (data) {
        shell.toast("Panic close submitted for " + (data.closed || []).length + " position(s).");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function createWallet() {
      api("/api/trading/wallet", { method: "POST", body: "{}" }).then(function (data) {
        shell.toast("Bot wallet " + (data.created ? "created" : "already exists") + ": " + data.address);
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function connectPhantom() {
      var provider = (window.phantom && window.phantom.solana) || window.solana;
      if (!provider || !provider.connect) {
        shell.toast("Phantom is not installed in this browser. Install the extension and reload.", true);
        return;
      }
      provider.connect().then(function (response) {
        var address = response.publicKey ? response.publicKey.toString() : (provider.publicKey ? provider.publicKey.toString() : "");
        if (!address) throw new Error("Phantom did not return an address.");
        return api("/api/trading/wallet/phantom", { method: "POST", body: JSON.stringify({ address: address }) });
      }).then(function () {
        shell.toast("Phantom linked read-only.");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message || "Phantom connection failed.", true); });
    }

    function copyAddress(target) {
      var address = target.getAttribute("data-address") || "";
      if (navigator.clipboard) navigator.clipboard.writeText(address).then(function () { shell.toast("Address copied."); }).catch(function () { shell.toast(address); });
    }

    function loadBalances() {
      api("/api/trading/wallet?balances=1").then(function (data) {
        var b = data.bot && data.bot.balances;
        var el = document.getElementById("balances");
        if (el) el.textContent = b ? ("SOL " + num(b.sol, 4) + " · USDC " + num(b.usdc, 2) + " · " + b.rpc + " RPC") : "No balance data.";
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    return {
      render: render,
      preload: preload,
      actions: {
        "save-bot": saveBot,
        arm: arm,
        disarm: disarm,
        pause: pause,
        panic: panic,
        "create-wallet": createWallet,
        "connect-phantom": connectPhantom,
        "copy-address": copyAddress,
        "load-balances": loadBalances,
      },
    };
  }

  window.DeskBot = { create: create };
})();
