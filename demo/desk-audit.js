/* Sniper desk: the stored audit trail. Read-only; refresh is a shell action. */
(function () {
  "use strict";

  var UI = window.SniperUI;
  var esc = UI.esc;
  var date = UI.date;

  function create(panel) {
    function render(status) {
      var events = status.events || [];
      panel.innerHTML = '<div class="panel-head"><div><h2>Audit log</h2><p class="muted small">Every scan, rejection, risk event, order and safety action is recorded locally.</p></div><button class="btn" data-action="refresh">Refresh</button></div>' +
        (events.length ? '<table class="table"><thead><tr><th>When</th><th>Mode</th><th>Level</th><th>Kind</th><th>Message</th></tr></thead><tbody>' +
          events.map(function (e) { return '<tr><td class="muted">' + esc(date(e.created_at)) + "</td><td>" + esc(e.mode || "—") + '</td><td class="' + (e.level === "error" ? "down" : e.level === "warning" ? "warn" : "") + '">' + esc(e.level) + "</td><td>" + esc(e.kind) + "</td><td>" + esc(e.message) + "</td></tr>"; }).join("") + "</tbody></table>" : '<div class="empty">No events yet.</div>');
    }

    return { render: render };
  }

  window.DeskAudit = { create: create };
})();
