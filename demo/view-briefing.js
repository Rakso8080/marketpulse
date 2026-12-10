/* Briefing view: dated automation reports, schedule and archive. */
(function () {
  "use strict";

  var UI = window.MarketUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;
  var num = UI.num;
  var timeAgo = UI.timeAgo;
  var timeUntil = UI.timeUntil;
  var dateTime = UI.dateTime;
  var safeUrl = UI.safeUrl;
  var sourceLabel = UI.sourceLabel;
  var svgIcon = UI.svgIcon;
  var placeholder = UI.placeholder;
  var statTile = UI.statTile;
  var statusChip = UI.statusChip;

  function briefingSourcesHtml(sources) {
    if (!sources || !sources.length) return '<p class="muted small">Ingen kilder ble åpnet for denne briefingen.</p>';
    return '<div class="brief-sources">' + sources.map(function (source) {
      var url = safeUrl(source.url);
      var host = source.domain || sourceLabel(url) || "kilde";
      var label = source.title || host;
      var link = url
        ? '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + esc(label) + "</a>"
        : '<span>' + esc(label) + "</span>";
      return '<div class="brief-source"><span class="bs-host">' + esc(host) + "</span>" + link +
        '<span class="bs-time">' + esc(timeAgo(source.fetched_at || source.published_at)) + "</span></div>";
    }).join("") + "</div>";
  }

  function renderBriefing(host, id) {
    return Promise.all([
      api("/api/automation"),
      id ? api("/api/briefings/" + encodeURIComponent(id)) : Promise.resolve(null),
    ]).then(function (results) {
      var status = results[0] || {};
      var archived = results[1] ? results[1].briefing : null;
      var chosen = archived || status.latest_briefing;
      var briefings = status.briefings || [];
      var enabled = !!status.enabled;
      var interval = Number(status.interval_minutes) || 1440;
      var days = Math.max(1, Math.round(interval / 1440));
      var report = (chosen && chosen.report) || {};
      var summary = (chosen && chosen.summary) || [];
      var sources = (chosen && chosen.sources) || [];
      var gaps = report.gaps || [];
      var claims = report.claims || {};
      var outcomes = ((chosen && chosen.sync) || {}).outcomes || [];
      var syncOk = outcomes.filter(function (o) { return o.status === "ok"; }).length;
      var lastLabels = { completed: "ferdig", degraded: "delvis", failed: "feilet", skipped: "hoppet over", disabled: "av" };
      var cadence = days === 1 ? "Hver dag" : days === 7 ? "Ukentlig" : "Hver " + days + ". dag";

      var preset = [[1440, "Hver dag"], [2880, "Hver 2. dag"], [10080, "Ukentlig"]];
      var known = preset.some(function (item) { return item[0] === interval; });
      if (!known) preset.push([interval, cadence]);
      var intervalOptions = preset.map(function (item) {
        return '<option value="' + item[0] + '"' + (item[0] === interval ? " selected" : "") + ">" + esc(item[1]) + "</option>";
      }).join("");

      var currentHtml;
      if (!chosen) {
        currentHtml = '<section class="panel"><div class="panel-head"><h2>Briefing</h2></div><div class="panel-body">' +
          placeholder(
            "Ingen briefing laget ennå",
            "Briefingen samler watchlisten, kjører prissync og et research-oppdrag, og lagrer en datert rapport her.",
            '<button class="btn btn-accent" data-action="automation-run">Lag briefing nå</button>'
          ) + "</div></section>";
      } else {
        var claimLine = claims.checked
          ? "Påstander: " + (claims.corroborated || 0) + " bekreftet · " + (claims.contradicted || 0) + " motsagt · " +
            (claims.unverifiable || 0) + " uverifisert"
          : "";
        currentHtml =
          '<section class="panel"><div class="panel-head"><div><h2>Briefing — ' + esc(chosen.briefing_date) + "</h2>" +
            '<span class="hint">' + esc(chosen.title || "") + "</span></div>" +
            (chosen.mission_id ? '<a class="panel-link" href="#/mission/' + encodeURIComponent(chosen.mission_id) + '">Oppdrag #' + esc(chosen.mission_id) + " \u2192</a>" : "") +
          '</div><div class="panel-body">' +
            '<div class="brief-overview-top">' + statusChip(chosen.status) +
              '<span class="muted small">' + esc(dateTime(chosen.generated_at || chosen.started_at)) + "</span>" +
              '<span class="muted small">' + esc(chosen.scope === "watchlist" ? "watchlist" : "sporede aktiva") +
                ((chosen.symbols || []).length ? " · " + esc(chosen.symbols.join(" · ")) : "") + "</span>" +
              (report.stance ? '<span class="verdict ' + (report.stance === "constructive" ? "bullish" : report.stance === "cautious" ? "bearish" : "mixed") + '">' + esc(MissionView.stanceLabel(report.stance)) + "</span>" : "") +
            "</div>" +
            (summary.length ? '<ul class="report-summary" style="margin-top:12px">' + summary.map(function (line) { return "<li>" + esc(line) + "</li>"; }).join("") + "</ul>" : "") +
            '<div class="brief-overview-top" style="gap:14px">' +
              '<span class="muted small">' + esc(String(report.findings == null ? 0 : report.findings)) + " funn</span>" +
              '<span class="muted small">' + esc(String(sources.length)) + " kilder</span>" +
              (outcomes.length ? '<span class="muted small">sync ' + syncOk + "/" + outcomes.length + " OK</span>" : "") +
              (claimLine ? '<span class="muted small">' + esc(claimLine) + "</span>" : "") +
            "</div>" +
            (chosen.error ? '<div class="gaps" style="margin-top:12px"><h3>Feil under kjøringen</h3><p class="small">' + esc(chosen.error) + "</p></div>" : "") +
            (gaps.length ? '<div class="gaps" style="margin-top:12px"><h3>Mangler og forbehold</h3><ul>' + gaps.map(function (gap) { return "<li>" + esc(gap) + "</li>"; }).join("") + "</ul></div>" : "") +
            '<h3 class="brief-subhead">Kilder</h3>' + briefingSourcesHtml(sources) +
          "</div></section>";
      }

      var scheduleHtml =
        '<section class="panel"><div class="panel-head"><h2>Planlegging</h2><span class="hint">lokal tidtaker</span></div><div class="panel-body">' +
          '<div class="spider-facts">' +
            '<div><span>Status</span><strong>' + (enabled ? "på" : "av") + "</strong></div>" +
            '<div><span>Kadens</span><strong>' + esc(cadence) + "</strong></div>" +
            '<div><span>Neste kjøring</span><strong>' + esc(dateTime(status.next_run_at)) + "</strong></div>" +
            '<div><span>Siste kjøring</span><strong>' + esc(lastLabels[status.last_result] || status.last_result || "aldri") +
              (status.last_run_at ? " · " + esc(timeAgo(status.last_run_at)) : "") + "</strong></div>" +
          "</div>" +
          '<label class="field" style="margin-top:12px;max-width:220px"><span>Kadens</span><select id="automation-interval">' + intervalOptions + "</select></label>" +
          '<div class="form-actions" style="border:0;padding-top:10px;justify-content:flex-start">' +
            '<button class="btn" data-action="automation-save">Lagre kadens</button>' +
            '<button class="btn ' + (enabled ? "" : "btn-accent") + '" data-action="automation-toggle" data-enabled="' + (enabled ? "1" : "0") + '">' + (enabled ? "Slå av" : "Slå på") + "</button>" +
            '<button class="btn" data-action="automation-run">Kjør nå</button>' +
          "</div>" +
          '<p class="muted small" style="margin-top:10px">' + esc(status.last_message || "Slått på kjører tidtakeren prissync og et briefing-oppdrag over watchlisten, og lagrer en datert rapport.") + "</p>" +
          '<p class="muted small">Tidtakeren lever bare i denne lokale serverprosessen; ingen eksterne tjenester brukes.</p>' +
        "</div></section>";

      var archiveRows = briefings.map(function (row) {
        return '<a class="mission-row" href="#/briefing/' + encodeURIComponent(row.id) + '">' +
          '<div class="mr-top">' + statusChip(row.status) + '<span class="mr-kind">' + esc(row.briefing_date) + "</span>" +
            '<span class="mr-time">' + esc(timeAgo(row.generated_at || row.started_at)) + "</span></div>" +
          '<div class="mr-goal">' + esc(row.title || "Briefing") + "</div>" +
          '<div class="mr-meta"><span>' + esc(String((row.sources || []).length)) + " kilder</span>" +
            ((row.symbols || []).length ? "<span>" + esc(row.symbols.join(" · ")) + "</span>" : "") + "</div></a>";
      }).join("");
      if (!archiveRows) archiveRows = '<p class="muted small" style="padding:8px 10px">Ingen lagrede briefinger.</p>';

      host.innerHTML =
        '<div class="stats">' +
          statTile("Automatikk", enabled ? "På" : "Av", cadence.toLowerCase()) +
          statTile("Neste kjøring", timeUntil(status.next_run_at), dateTime(status.next_run_at)) +
          statTile("Siste kjøring", lastLabels[status.last_result] || "aldri", status.last_run_at ? timeAgo(status.last_run_at) : "ingen ennå") +
          statTile("Lagrede briefinger", String(status.briefing_count || briefings.length), chosen ? "siste " + chosen.briefing_date : "ingen") +
        "</div>" +
        '<div class="layout">' +
          '<div class="col">' + currentHtml + "</div>" +
          '<div class="col">' + scheduleHtml +
            '<section class="panel"><div class="panel-head"><h2>Arkiv</h2><span class="hint">' + ((status.briefing_count || briefings.length) === 1 ? "1 dag" : (status.briefing_count || briefings.length) + " dager") + "</span></div>" +
              '<div class="panel-body tight mission-list">' + archiveRows + "</div></section>" +
          "</div>" +
        "</div>" +
        '<div class="disclaimer-box"><span class="ico">' + svgIcon("info") + "</span><span>Briefingen er research, ikke investeringsråd. Fakta kommer fra kilder med URL og tidsstempel; AI-tolkning vises separat i oppdraget.</span></div>";
    });
  }


  function create(host, shell) {
    // The scheduler claims the dated briefing before it does network work, so a
    // short poll is what shows the user the run it just started.
    function pollBriefing(attempt) {
      if (!shell.active("briefing")) return;
      if (attempt === 0) shell.sub("Briefing kj\u00f8rer \u2014 henter kilder\u2026");
      api("/api/automation").then(function (status) {
        var latest = status.latest_briefing;
        var finished = latest && latest.briefing_date === UI.todayIso() && latest.status !== "running";
        if (finished || attempt >= 120) {
          shell.render();
          if (finished) UI.toast("ok", "Briefing klar", latest.status + " \u00b7 " + (latest.sources || []).length + " kilder");
          else UI.toast("err", "Briefing kj\u00f8rer fortsatt", "Se p\u00e5 Briefing om litt.");
          return;
        }
        setTimeout(function () { pollBriefing(attempt + 1); }, 3000);
      }).catch(function () {
        if (attempt < 120) setTimeout(function () { pollBriefing(attempt + 1); }, 5000);
      });
    }

    function saveInterval(btn) {
      var select = document.getElementById("automation-interval");
      var minutes = select ? Number(select.value) : 1440;
      UI.setBusy(btn, true, "Lagrer\u2026");
      api("/api/automation", {
        method: "POST",
        body: JSON.stringify({ interval_minutes: minutes }),
      }).then(function (status) {
        var days = Math.max(1, Math.round((status.interval_minutes || minutes) / 1440));
        UI.toast("ok", "Kadens lagret", days === 1 ? "Briefing hver dag." : "Briefing hver " + days + ". dag.");
        shell.render();
      }).catch(function (err) {
        UI.toast("err", "Kunne ikke lagre kadensen", err.message);
        UI.setBusy(btn, false);
      });
    }

    function toggleAutomation(btn) {
      var wasEnabled = btn.getAttribute("data-enabled") === "1";
      UI.setBusy(btn, true, wasEnabled ? "Sl\u00e5r av\u2026" : "Sl\u00e5r p\u00e5\u2026");
      api("/api/automation", {
        method: "POST",
        body: JSON.stringify({ enabled: !wasEnabled }),
      }).then(function () {
        UI.toast("ok", wasEnabled ? "Automatikk av" : "Automatikk p\u00e5",
          wasEnabled ? "Ingen flere planlagte kj\u00f8ringer." : "F\u00f8rste briefing starter n\u00e5, lokalt.");
        shell.render();
        if (!wasEnabled) pollBriefing(0);
      }).catch(function (err) {
        UI.toast("err", "Kunne ikke endre automatikken", err.message);
        UI.setBusy(btn, false);
      });
    }

    function render(id) {
      return renderBriefing(host, id).then(function () {
        Array.prototype.forEach.call(host.querySelectorAll("[data-action]"), function (btn) {
          var action = btn.getAttribute("data-action");
          if (action === "automation-save") btn.addEventListener("click", function () { saveInterval(btn); });
          else if (action === "automation-toggle") btn.addEventListener("click", function () { toggleAutomation(btn); });
        });
      });
    }

    return { render: render };
  }

  window.BriefingView = { create: create };
})();
