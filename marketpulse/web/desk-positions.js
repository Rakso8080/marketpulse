/* Sniper desk: paper positions and their guard/close actions. */
(function () {
  "use strict";

  var api = window.MarketApi.request;
  var UI = window.SniperUI;
  var esc = UI.esc;
  var num = UI.num;
  var money = UI.money;
  var cls = UI.cls;
  var ago = UI.ago;

  function create(panel, shell) {
    function render(status) {
      var positions = (status.paper && status.paper.positions) || [];
      var head = '<div class="panel-head"><div><h2>Paper positions</h2><p class="muted small">Filled with 10 bps fees and 50 bps slippage. Stops and targets are checked by the guard.</p></div>' +
        '<div class="actions"><button class="btn btn-accent" data-action="guard">Run guard</button><button class="btn" data-action="reset-paper">Reset paper</button></div></div>';
      if (!positions.length) {
        panel.innerHTML = head + '<div class="empty">No open paper positions. The desk only opens one when a signal is approved and executed.</div>';
        return;
      }
      panel.innerHTML = head + '<table class="table"><thead><tr><th>Asset</th><th>Entry</th><th>Price</th><th>Qty</th><th>Value</th><th>Unrealized</th><th>Stop / target</th><th></th></tr></thead><tbody>' +
        positions.map(function (p) {
          return "<tr><td><b>" + esc(p.symbol) + '</b><div class="muted small">' + esc(ago(p.opened_at)) + "</div></td><td class=\"mono\">" + esc(num(p.avg_entry, 5)) + '</td><td class="mono">' + esc(num(p.price, 5)) + '</td><td class="mono">' + esc(num(p.quantity, 4)) + '</td><td class="mono">' + esc(money(p.value)) + '</td><td class="mono ' + cls(p.unrealized_pnl) + '">' + esc(money(p.unrealized_pnl)) + '</td><td class="mono">' + esc(num(p.stop, 4)) + " / " + esc(num(p.target, 4)) + '</td><td><button class="btn btn-sm" data-action="close-position" data-id="' + esc(p.id) + '">Close</button></td></tr>';
        }).join("") + "</tbody></table>";
    }

    function guard() {
      api("/api/trading/guard", { method: "POST", body: "{}" }).then(function (data) {
        shell.toast((data.closed || []).length ? "Guard closed " + data.closed.length + " position(s)." : "Guard checked; no exits.");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function resetPaper() {
      if (!window.confirm("Reset the paper portfolio to $10,000? This removes paper positions and fills.")) return;
      api("/api/trading/paper/reset", { method: "POST", body: "{}" }).then(function () {
        shell.toast("Paper portfolio reset.");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    function closePosition(target) {
      if (!window.confirm("Close this position at the latest stored quote?")) return;
      api("/api/trading/positions/" + target.getAttribute("data-id") + "/close", { method: "POST", body: "{}" }).then(function () {
        shell.toast("Position closed.");
        shell.reload();
      }).catch(function (error) { shell.toast(error.message, true); });
    }

    return {
      render: render,
      actions: { guard: guard, "reset-paper": resetPaper, "close-position": closePosition },
    };
  }

  window.DeskPositions = { create: create };
})();
