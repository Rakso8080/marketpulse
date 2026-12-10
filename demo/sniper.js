/* MarketPulse Sniper desk shell: desk status, tab routing, kill switch and modal. */
(function () {
  "use strict";

  var UI = window.SniperUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;
  var money = UI.money;
  var pct = UI.pct;
  var cls = UI.cls;
  var ago = UI.ago;
  var until = UI.until;
  var toast = UI.toast;

  var panel = document.getElementById("panel");
  var strip = document.getElementById("desk-strip");
  var modal = document.getElementById("modal");
  var modalCard = document.getElementById("modal-card");
  var modeBadge = document.getElementById("mode-badge");
  var healthDot = document.getElementById("health-dot");
  var healthText = document.getElementById("health-text");
  var killBtn = document.getElementById("kill-btn");
  var safetyNotice = document.getElementById("safety-notice");

  var state = {
    tab: "signals",
    status: null,
    rendered: null,
    server: {},
  };

  function stat(k, v, sub, klass) {
    return '<div class="stat"><div class="k">' + esc(k) + '</div><div class="v ' + esc(klass || "") + '">' + esc(v) + '</div><div class="s">' + esc(sub || "") + "</div></div>";
  }

  var shell = {
    status: function () { return state.status; },
    reload: load,
    render: render,
    toast: toast,
    showModal: showModal,
  };

  var views = {
    signals: DeskSignals.create(panel, shell),
    positions: DeskPositions.create(panel, shell),
    backtest: DeskBacktest.create(panel, shell),
    research: DeskResearch.create(panel, shell),
    bot: DeskBot.create(panel, shell),
    audit: DeskAudit.create(panel),
  };

  function load() {
    return Promise.all([
      api("/api/trading/status"),
      views.backtest.preload(),
      views.bot.preload(),
      views.research.preload(),
    ]).then(function (values) {
      state.status = values[0];
      render();
    }).catch(function (error) {
      toast(error.message, true);
      healthDot.className = "dot bad";
      healthText.textContent = "desk unavailable";
    });
  }

  function render() {
    if (!state.status) return;
    var s = state.status;
    modeBadge.textContent = s.mode + (s.armed ? " · armed" : s.kill_reason ? " · killed" : "");
    modeBadge.className = "mode-badge " + s.mode + (s.kill_reason ? " killed" : "");
    killBtn.textContent = s.kill_reason ? "Clear kill switch" : "Kill switch";
    killBtn.className = "btn " + (s.kill_reason ? "" : "btn-danger");
    safetyNotice.hidden = !s.kill_reason;
    safetyNotice.textContent = s.kill_reason
      ? "Kill switch engaged: " + s.kill_reason + " — live trading is disarmed. Clear it explicitly to restore the path."
      : "";
    healthDot.className = "dot " + (s.enabled ? "ok" : "warn");
    healthText.textContent = s.enabled ? "local desk online" : "trading disabled";
    renderStrip(s);
    paintPanel(s);
  }

  // ------------------------------------------------------------- panel life
  // The 30 s poll repaints the active panel from stored data. Fields the reader
  // has edited are carried across that repaint, and untouched fields take the
  // new values, so a refresh never destroys a draft or hides changed data.
  function panelFields() {
    var values = {};
    Array.prototype.forEach.call(panel.querySelectorAll("input[id], select[id], textarea[id]"), function (el) {
      values[el.id] = el.type === "checkbox" ? el.checked : el.value;
    });
    Array.prototype.forEach.call(panel.querySelectorAll("input[type=checkbox]:not([id])"), function (el) {
      values["checkbox:" + el.value] = el.checked;
    });
    return values;
  }

  function paintPanel(s) {
    var samePanel = state.rendered === state.tab;
    var typed = samePanel ? panelFields() : {};
    var details = panel.querySelectorAll("details");
    var open = [];
    Array.prototype.forEach.call(details, function (el, index) {
      if (el.open) open.push(index);
    });
    var active = document.activeElement;
    var focus = samePanel && active && active.id && panel.contains(active) ? active.id : null;

    views[state.tab].render(s);
    var painted = panelFields();
    // A field the reader changed keeps its value; every other field takes the
    // freshly painted one, so a poll still reflects changed stored data.
    Array.prototype.forEach.call(panel.querySelectorAll("input[id], select[id], textarea[id]"), function (el) {
      if (!(el.id in typed) || typed[el.id] === state.server[el.id]) return;
      if (el.type === "checkbox") el.checked = typed[el.id];
      else el.value = typed[el.id];
    });
    Array.prototype.forEach.call(panel.querySelectorAll("input[type=checkbox]:not([id])"), function (el) {
      var key = "checkbox:" + el.value;
      if (key in typed && typed[key] !== state.server[key]) el.checked = typed[key];
    });
    if (samePanel && panel.querySelectorAll("details").length === details.length) {
      Array.prototype.forEach.call(panel.querySelectorAll("details"), function (el, index) {
        el.open = open.indexOf(index) !== -1;
      });
    }
    if (focus) {
      var target = document.getElementById(focus);
      if (target && panel.contains(target)) target.focus();
    }
    state.server = painted;
    state.rendered = state.tab;
  }

  function renderStrip(s) {
    var p = s.paper || {};
    var gate = s.gate || {};
    strip.innerHTML = [
      stat("Mode", s.mode, s.armed ? "armed — real orders" : s.kill_reason ? "kill switch engaged" : "not armed", s.armed || s.kill_reason ? "warn" : ""),
      stat("Paper equity", money(p.equity), "cash " + money(p.cash), ""),
      stat("Paper P&L", pct(p.day_pnl), "today · realized " + money(p.realized_pnl), cls(p.day_pnl)),
      stat("Live gate", gate.passed ? "PASS" : "NOT PASSED", gate.passed ? "eligible to arm" : (gate.reason || "run a backtest"), gate.passed ? "up" : "warn"),
      stat("Next scan", until(s.next_scan_at), "last " + ago(s.last_scan_at), ""),
    ].join("");
  }

  function showModal(html) {
    modalCard.innerHTML = html;
    modal.classList.remove("hidden");
  }

  function backfill(target) {
    target.disabled = true;
    api("/api/trading/backfill", { method: "POST", body: "{}" }).then(function (data) {
      toast("History backfilled: " + (data.written || 0) + " bars.");
      load();
    }).catch(function (error) { toast(error.message, true); target.disabled = false; });
  }

  // ---------------------------------------------------------------- events
  document.querySelector(".tabbar").addEventListener("click", function (event) {
    var tab = event.target.closest("[data-tab]");
    if (!tab) return;
    state.tab = tab.getAttribute("data-tab");
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (el) { el.classList.toggle("active", el === tab); });
    render();
  });

  // A panel is { render(status), preload?(), actions? }; actions get the clicked button.
  panel.addEventListener("click", function (event) {
    var target = event.target.closest("[data-action]");
    if (!target) return;
    var action = target.getAttribute("data-action");
    if (action === "backfill") { backfill(target); return; }
    if (action === "refresh") { load(); return; }
    var view = views[state.tab];
    var handler = view.actions && view.actions[action];
    if (handler) handler(target);
  });

  modal.addEventListener("click", function (event) {
    if (event.target === modal) modal.classList.add("hidden");
    var target = event.target.closest("[data-action]");
    if (target && target.getAttribute("data-action") === "close-modal") modal.classList.add("hidden");
  });

  document.getElementById("refresh-btn").addEventListener("click", load);
  killBtn.addEventListener("click", function () {
    var killing = !(state.status && state.status.kill_reason);
    var question = killing
      ? "Engage the kill switch? This disarms live trading immediately."
      : "Clear the operator kill switch? Live stays disarmed until you explicitly arm it.";
    if (!window.confirm(question)) return;
    var body = killing ? { action: "kill", close_positions: false } : { action: "clear_kill" };
    api("/api/trading/bot", { method: "POST", body: JSON.stringify(body) }).then(function () {
      toast(killing ? "Kill switch engaged. Live disarmed." : "Kill switch cleared. Live is still disarmed.");
      load();
    }).catch(function (error) { toast(error.message, true); });
  });

  load();
  setInterval(load, 30000);
})();
