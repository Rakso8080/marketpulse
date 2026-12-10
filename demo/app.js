/* MarketPulse dashboard: routing, shell data, actions and the spider hub. */
(function () {
  "use strict";

  var UI = window.MarketUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;
  var isNum = UI.isNum;
  var dirClass = UI.dirClass;
  var arrow = UI.arrow;
  var pct = UI.pct;
  var timeAgo = UI.timeAgo;
  var shortDate = UI.shortDate;
  var safeUrl = UI.safeUrl;
  var placeholder = UI.placeholder;
  var statusChip = UI.statusChip;
  var setBusy = UI.setBusy;
  var toast = UI.toast;

  var view = document.getElementById("view");
  var pageTitle = document.getElementById("page-title");
  var pageSub = document.getElementById("page-sub");

  var state = {
    assets: [],
    route: { view: "overview" },
  };

  function parseRoute() {
    var hash = window.location.hash.replace(/^#\/?/, "");
    var parts = hash.split("/").filter(Boolean).map(function (p) { return decodeURIComponent(p); });
    if (parts[0] === "asset" && parts[1]) return { view: "asset", symbol: parts[1].toUpperCase() };
    if (parts[0] === "mission" && parts[1]) return { view: "mission", id: parts[1] };
    if (parts[0] === "briefing") return { view: "briefing", id: parts[1] || null };
    if (parts[0] === "spider" || parts[0] === "signals" || parts[0] === "news" || parts[0] === "providers") {
      return { view: parts[0] };
    }
    return { view: "overview" };
  }

  function setActiveNav(name) {
    Array.prototype.forEach.call(document.querySelectorAll("[data-nav]"), function (el) {
      var active = el.getAttribute("data-nav") === name;
      el.classList.toggle("active", active);
      if (active) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    });
  }

  function go(hash) {
    if (window.location.hash === hash) render();
    else window.location.hash = hash;
  }

  function loadAssets() {
    return api("/api/assets?limit=200").then(function (data) {
      state.assets = data.assets || [];
      var list = document.getElementById("asset-list");
      list.innerHTML = state.assets
        .map(function (a) { return '<option value="' + esc(a.symbol) + '">' + esc(a.name) + " \u00b7 " + esc(a.kind) + "</option>"; })
        .join("");
      return state.assets;
    });
  }

  function loadHealth() {
    return api("/api/health").then(function (health) {
      var dot = document.getElementById("health-dot");
      var text = document.getElementById("health-text");
      var providers = health.providers || [];
      var on = providers.filter(function (p) { return p.available; }).length;
      var db = health.database || {};
      var bad = !db.ok || health.status !== "ok";
      dot.className = "dot " + (bad ? "bad" : on === 0 ? "warn" : "ok");
      text.textContent = "DB " + (db.ok ? "ok" : "error") + " \u00b7 " + on + "/" + providers.length + " providers";
      text.title = providers.map(function (p) {
        return p.slug + ": " + (p.available ? "available" : (p.reason || "unavailable"));
      }).join("\n");
      return health;
    }).catch(function (err) {
      document.getElementById("health-dot").className = "dot bad";
      document.getElementById("health-text").textContent = "API unreachable";
      throw err;
    });
  }

  function loadWatchlist() {
    return api("/api/watchlist").then(function (data) {
      var host = document.getElementById("watchlist");
      var items = data.items || [];
      if (!items.length) {
        host.innerHTML = '<p class="muted small" style="padding:2px 8px">No assets yet. Open one and use Add to watchlist.</p>';
        return;
      }
      host.innerHTML = items.map(function (item) {
        return (
          '<a class="watch-item" href="#/asset/' + encodeURIComponent(item.symbol) + '">' +
            '<span><span class="wsym">' + esc(item.symbol) +
              '<span class="kind-tag">' + esc(item.kind) + "</span></span>" +
              '<span class="wname">' + esc(item.name) + "</span></span>" +
            '<span class="wchg ' + dirClass(item.quote && item.quote.change_pct) + '">' +
              (item.quote && isNum(item.quote.change_pct) ? arrow(item.quote.change_pct) + " " + pct(item.quote.change_pct) : "\u2014") +
            "</span></a>"
        );
      }).join("");
    }).catch(function () {
      document.getElementById("watchlist").innerHTML = '<p class="muted small">Unavailable</p>';
    });
  }


  // What a view may ask the shell for: navigation, a re-render, a sync, chrome.
  var shell = {
    go: go,
    render: render,
    sync: runSync,
    active: function (name) { return state.route.view === name; },
    sub: function (text) { pageSub.textContent = text; },
    loadAssets: loadAssets,
    loadHealth: loadHealth,
    loadWatchlist: loadWatchlist,
  };

  var views = {
    overview: OverviewView.create(view, shell),
    asset: AssetView.create(view, shell),
    signals: SignalsView.create(view, shell),
    news: NewsView.create(view),
    providers: ProvidersView.create(view, shell),
    briefing: BriefingView.create(view, shell),
  };

  function runSync(btn) {
    setBusy(btn, true, "Syncing\u2026");
    return api("/api/sync", {
      method: "POST",
      body: JSON.stringify({ include_history: false, crypto: true, news: true, equities: true, reddit: true }),
    }).then(function (summary) {
      var outcomes = summary.outcomes || [];
      var ok = outcomes.filter(function (o) { return o.status === "ok"; });
      var skipped = outcomes.filter(function (o) { return o.status !== "ok"; });
      toast("ok", "Sync complete", ok.length + " task(s) succeeded" + (skipped.length ? ", " + skipped.length + " skipped or unavailable." : "."));
      return Promise.all([loadAssets(), loadWatchlist(), loadHealth()]);
    }).catch(function (err) {
      toast("err", "Sync failed", err.message);
    }).then(function () {
      setBusy(btn, false);
      render();
    });
  }

  function runScan(btn) {
    setBusy(btn, true, "Scanning\u2026");
    return api("/api/scan", { method: "POST", body: JSON.stringify({ limit: 500 }) }).then(function (report) {
      toast("ok", "Scan complete", (report.signals_found || 0) + " signal(s) across " + (report.assets_scanned || 0) + " assets.");
      render();
    }).catch(function (err) {
      toast("err", "Scan failed", err.message);
      setBusy(btn, false);
    });
  }

  function runAutomation(btn) {
    setBusy(btn, true, "Kj\u00f8rer\u2026");
    return api("/api/automation/run", { method: "POST", body: "{}" }).then(function (result) {
      toast(result.status === "failed" ? "err" : "ok", "Briefing " + (result.status || "ukjent"), result.message || "");
      render();
    }).catch(function (err) {
      toast("err", "Briefing feilet", err.message);
      setBusy(btn, false);
    });
  }

  function missionFormPayload(form) {
    var fd = new FormData(form);
    var symbols = String(fd.get("symbols") || "").split(/[,\s]+/).filter(Boolean);
    return {
      goal: String(fd.get("goal") || "").trim(),
      kind: String(fd.get("kind") || "early_entry"),
      symbols: symbols,
      mode: fd.get("headless") ? "headless" : "headed",
      allow_web: !!fd.get("allow_web"),
      include_ai: !!fd.get("include_ai"),
      budget: {
        max_pages: Number(fd.get("max_pages") || 12),
        max_minutes: Number(fd.get("max_minutes") || 10),
      },
    };
  }

  function planPreviewHtml(plan, browser) {
    var steps = (plan.steps || []).map(function (step, index) {
      return `<li><span class="plan-num">${index + 1}</span><div><strong>${esc(step.action)}</strong> ${step.target ? `<span class="mono">${esc(step.target)}</span>` : ""}<p>${esc(step.reason)}</p></div></li>`;
    }).join("");
    var warnings = (plan.warnings || []).map(function (w) { return `<li>${esc(w)}</li>`; }).join("");
    var browserWarning = browser && !browser.available
      ? `<div class="disclaimer-box"><span class="ico">\u26A0</span><span>Chrome-driveren er ikke klar: ${esc((browser.problems || []).join("; "))}. Oppdraget kan fortsatt kj\u00f8re med HTTP-kopier, men uten synlig nettleser.</span></div>`
      : "";
    return `<div class="panel plan-panel">
      <div class="panel-head"><h2>Plan</h2><span class="hint">${(plan.steps || []).length} steg \u00b7 ${esc(plan.kind)}</span></div>
      <div class="panel-body">${browserWarning}${warnings ? `<ul class="plan-warnings">${warnings}</ul>` : ""}
        <ol class="plan-steps">${steps}</ol>
        <p class="muted small">Planen er handlinger mot godkjente kilder \u2014 ikke modell-oppfunne URL-er.</p>
      </div>
    </div>`;
  }

  function renderSpider() {
    return Promise.all([
      api("/api/spider/status"),
      api("/api/missions?limit=30"),
      api("/api/spider/playbooks"),
    ]).then(function (results) {
      var status = results[0] || {};
      var missionRows = results[1].missions || [];
      var playbooks = results[2].playbooks || [];
      var browser = status.browser || {};
      var options = playbooks.map(function (p) {
        return `<option value="${esc(p.kind)}"${p.kind === "early_entry" ? " selected" : ""}>${esc(p.label)}</option>`;
      }).join("");
      var list = missionRows.length ? missionRows.map(function (m) {
        return `<a class="mission-row" href="#/mission/${encodeURIComponent(m.id)}">
          <div class="mr-top">${statusChip(m.status)}<span class="mr-kind">${esc(MissionView.missionLabel(m.kind))}</span><span class="mr-time">${esc(timeAgo(m.created_at))}</span></div>
          <div class="mr-goal">${esc(m.goal)}</div>
          <div class="mr-meta"><span>${(m.symbols || []).map(esc).join(" \u00b7 ")}</span><span>${m.findings || 0} funn</span>${m.stance ? `<span>styrke: ${esc(MissionView.stanceLabel(m.stance))}</span>` : ""}</div>
        </a>`;
      }).join("") : `<div class="empty"><strong>Ingen oppdrag enn\u00e5</strong>Send edderkoppen ut for \u00e5 samle bevis, eller velg en mal.</div>`;

      var browserCard = browser.available
        ? `<div class="spider-status ok"><span class="dot ok"></span><div><strong>Chrome klar</strong><p>${esc(browser.chrome || "")}</p><p class="mono small">${esc(browser.profile || "")}</p></div></div>`
        : `<div class="spider-status bad"><span class="dot bad"></span><div><strong>Chrome-driver mangler</strong><p>${esc((browser.problems || []).join("; ") || "ukjent feil")}</p><p class="mono small">${esc(browser.hint || "")}</p></div></div>`;

      view.innerHTML = `<div class="spider-intro">
        <div><h2>Send edderkoppen ut</h2><p class="muted">Et eget Chrome-vindu kravler gjennom godkjente kilder, lagrer hvert bevis med URL, sitat og tidsstempel, og leverer en rapport der fakta og AI-tolkning er atskilt.</p></div>
        <div class="spider-policy"><span>robots.txt</span><span>ingen innlogging</span><span>ingen betalingsmur</span><span>ingen handel</span></div>
      </div>
      <div class="layout spider-layout">
        <div class="col">
          <div class="panel"><div class="panel-head"><h2>Nytt oppdrag</h2><span class="hint">Chrome + lokal modell</span></div>
            <div class="panel-body">
              <form id="mission-form" class="mission-form">
                <label class="field"><span>Hva skal edderkoppen finne ut?</span>
                  <textarea name="goal" rows="3" maxlength="1000" required placeholder="F.eks. Er NVDA et tidlig entry f\u00f8r neste earnings? Se etter katalysatorer, tall og tegn p\u00e5 at markedet ikke har priset det inn."></textarea></label>
                <div class="form-row">
                  <label class="field"><span>Type</span><select name="kind">${options}</select></label>
                  <label class="field"><span>Tickere (valgfritt)</span><input name="symbols" placeholder="NVDA, AMD" autocomplete="off"></label>
                </div>
                <details class="advanced"><summary>Avansert</summary>
                  <div class="form-row">
                    <label class="field"><span>Max sider</span><input type="number" name="max_pages" min="1" max="60" value="12"></label>
                    <label class="field"><span>Max minutter</span><input type="number" name="max_minutes" min="1" max="30" value="10"></label>
                  </div>
                  <label class="check"><input type="checkbox" name="allow_web"> Tillat kilder utenfor allowlisten (kr\u00e6ver Exa-n\u00f8kkel for s\u00f8k)</label>
                  <label class="check"><input type="checkbox" name="headless"> Headless (skjul Chrome-vinduet)</label>
                  <label class="check"><input type="checkbox" name="include_ai" checked> La den lokale modellen skrive tolkning (adskilt fra fakta)</label>
                </details>
                <div class="form-actions">
                  <button class="btn" type="button" data-action="plan-preview">Forh\u00e5ndsvis plan</button>
                  <button class="btn btn-accent" type="submit">Send edderkoppen ut</button>
                </div>
              </form>
              <div id="plan-preview"></div>
            </div>
          </div>
          <div class="panel"><div class="panel-head"><h2>Oppdrag</h2><span class="hint">${missionRows.length} totalt</span></div><div class="panel-body tight mission-list">${list}</div></div>
        </div>
        <div class="col">
          <div class="panel"><div class="panel-head"><h2>Status</h2><span class="hint">lokalt</span></div>
            <div class="panel-body spider-side">
              ${browserCard}
              <div class="spider-status"><span class="dot ${status.model ? "ok" : "warn"}"></span><div><strong>Lokal modell</strong><p class="mono small">${esc(status.model || "ikke lastet")}</p><p class="muted small">Tolkning er alltid merket og aldri en kilde.</p></div></div>
              <div class="spider-facts">
                <div><span>Allowlist</span><strong>${(status.allowed_domains || []).length} domener</strong></div>
                <div><span>Max sider</span><strong>${esc((status.limits || {}).max_pages || "\u2014")}</strong></div>
                <div><span>Max tid</span><strong>${esc((status.limits || {}).max_minutes || "\u2014")} min</strong></div>
                <div><span>\u00c5pne kilder</span><strong>${status.open_web ? "ja" : "nei"}</strong></div>
              </div>
              <div class="policy-list"><span>Ingen handel</span><span>Ingen innlogging</span><span>Ingen betalingsmur</span><span>robots.txt sjekkes</span><span>Prompt-injeksjon flagges</span></div>
            </div>
          </div>
          <div class="panel"><div class="panel-head"><h2>Slik jobber den</h2></div>
            <div class="panel-body spider-how"><ol>
              <li><strong>Plan</strong> \u2014 faste handlinger mot SEC, RSS, lagrede priser og valgfrie s\u00f8k.</li>
              <li><strong>Kravl</strong> \u2014 Chrome henter siden, robots og allowlist sjekkes f\u00f8rst.</li>
              <li><strong>Bevis</strong> \u2014 hvert funn f\u00e5r URL, sitat, tid og konfidens.</li>
              <li><strong>Kryssjekk</strong> \u2014 uavhengige kilder styrker; motstridende tall flagges.</li>
              <li><strong>Rapport</strong> \u2014 fakta og AI-tolkning holdes i separate blokker.</li>
            </ol></div>
          </div>
        </div>
      </div>`;
    });
  }

  var missions = MissionClient.create(api, 1500);
  var missionPage = MissionView.create(view, {
    esc: esc,
    safeUrl: safeUrl,
    statusChip: statusChip,
    timeAgo: timeAgo,
    shortDate: shortDate,
  });

  function renderMission(id) {
    return missions.load(id).then(function (mission) {
      if (state.route.view !== "mission" || String(state.route.id) !== String(id)) return null;
      missionPage.render(mission);
      pageTitle.textContent = "Oppdrag #" + mission.id;
      pageSub.textContent = mission.goal.length > 90 ? mission.goal.slice(0, 90) + "\u2026" : mission.goal;
      document.title = "Mission #" + mission.id + " \u00b7 MarketPulse";
      if (MissionView.isActive(mission)) {
        missions.watch(id, function () {
          renderMission(id).catch(function (err) {
            if (state.route.view === "mission" && String(state.route.id) === String(id)) {
              toast("err", "Kunne ikke oppdatere", err.message || "Prøv igjen om litt.");
            }
          });
        });
      } else {
        missions.stop();
      }
      return mission;
    });
  }

  function loadPlanPreview(btn) {
    var form = document.getElementById("mission-form");
    if (!form) return;
    var payload = missionFormPayload(form);
    if (payload.goal.length < 4) { toast("err", "Mangler m\u00e5l", "Skriv hva edderkoppen skal finne ut."); return; }
    setBusy(btn, true, "Planlegger\u2026");
    missions.plan(payload).then(function (data) {
      var host = document.getElementById("plan-preview");
      if (host) host.innerHTML = planPreviewHtml(data.plan, data.browser);
      setBusy(btn, false);
    }).catch(function (err) {
      toast("err", "Kunne ikke lage plan", err.message);
      setBusy(btn, false);
    });
  }

  function launchMission(form) {
    var payload = missionFormPayload(form);
    if (payload.goal.length < 4) { toast("err", "Mangler m\u00e5l", "Skriv hva edderkoppen skal finne ut."); return; }
    var btn = form.querySelector("button[type=submit]");
    setBusy(btn, true, "Sender\u2026");
    missions.launch(payload).then(function (data) {
      toast("ok", "Edderkoppen er sendt ut", "Oppdrag #" + data.mission.id + " \u2014 Chrome-vinduet \u00e5pnes n\u00e5.");
      go("#/mission/" + data.mission.id);
    }).catch(function (err) {
      toast("err", "Kunne ikke starte oppdraget", err.message);
      setBusy(btn, false);
    });
  }

  function cancelMission(id, btn) {
    setBusy(btn, true, "Avbryter\u2026");
    missions.cancel(id).then(function () {
      toast("ok", "Avbrutt", "Oppdraget stopper s\u00e5 snart den p\u00e5g\u00e5ende jobben er ferdig.");
      renderMission(id);
    }).catch(function (err) {
      toast("err", "Kunne ikke avbryte", err.message);
      setBusy(btn, false);
    });
  }

  function deleteMission(id, btn) {
    if (!window.confirm("Slette oppdraget og alle funnene?")) return;
    setBusy(btn, true, "Sletter\u2026");
    missions.remove(id).then(function () {
      toast("ok", "Slettet", "Oppdrag #" + id + " er fjernet.");
      go("#/spider");
    }).catch(function (err) {
      toast("err", "Kunne ikke slette", err.message);
      setBusy(btn, false);
    });
  }

  // ---------------------------------------------------------------- render
  function render() {
    missions.stop();
    missionPage.reset();
    var route = parseRoute();
    state.route = route;
    setActiveNav(route.view);

    var titles = {
      overview: ["Overview", "Market breadth, tracked quotes, movers and stored headlines."],
      signals: ["Opportunity scanner", "Deterministic rules over stored prices and news. No predictions."],
      news: ["Headlines", "Stored public headlines with transparent lexicon sentiment."],
      briefing: ["Daglig briefing", "Planlagt lokal research over watchlisten. Hver rapport er datert og lagret."],
      providers: ["Providers", "What is enabled, what is missing, and how much budget is left."],
      spider: ["Spider", "Send a Chrome agent on a mission. Every finding keeps its source, quote and timestamp."],
    };

    if (route.view === "asset") {
      pageTitle.textContent = route.symbol;
      pageSub.textContent = "Loading asset\u2026";
      document.title = route.symbol + " \u00b7 MarketPulse";
    } else if (route.view === "mission") {
      pageTitle.textContent = "Oppdrag #" + route.id;
      pageSub.textContent = "Laster oppdrag\u2026";
      document.title = "Mission #" + route.id + " \u00b7 MarketPulse";
    } else {
      pageTitle.textContent = titles[route.view][0];
      pageSub.textContent = titles[route.view][1];
      document.title = titles[route.view][0] + " \u00b7 MarketPulse";
    }

    var promise;
    if (route.view === "overview") promise = views.overview.render();
    else if (route.view === "signals") promise = views.signals.render();
    else if (route.view === "news") promise = views.news.render();
    else if (route.view === "providers") promise = views.providers.render();
    else if (route.view === "briefing") promise = views.briefing.render(route.id);
    else if (route.view === "spider") promise = renderSpider();
    else if (route.view === "mission") promise = renderMission(route.id);
    else promise = views.asset.render(route.symbol).then(function (asset) {
      if (!asset) return;
      pageTitle.textContent = asset.symbol;
      pageSub.textContent = asset.name;
      document.title = asset.name + " (" + asset.symbol + ") \u00b7 MarketPulse";
    });

    return promise.catch(function (err) {
      if (err && err.status === 404 && route.view === "asset") {
        view.innerHTML = placeholder(
          "No stored asset for \"" + route.symbol + "\"",
          "Search is limited to assets already collected. Run a sync, or try one of the tracked symbols below.",
          '<button class="btn btn-accent" data-action="sync">Sync data</button>'
        );
        var list = state.assets.slice(0, 12).map(function (a) {
          return '<a class="chip" href="#/asset/' + encodeURIComponent(a.symbol) + '">' + esc(a.symbol) + "</a>";
        }).join("");
        if (list) view.querySelector(".empty").insertAdjacentHTML("beforeend", '<div class="chips" style="justify-content:center;margin-top:14px">' + list + "</div>");
      } else {
        missionPage.reset();
        view.innerHTML = placeholder("Could not load this view", err.message || "Unexpected error.", '<button class="btn" data-action="retry">Try again</button>');
      }
    });
  }

  // ---------------------------------------------------------------- wiring
  document.addEventListener("click", function (event) {
    var target = event.target.closest("[data-action]");
    if (!target) return;
    var action = target.getAttribute("data-action");
    // Shell-wide actions only; each view wires its own buttons after rendering.
    if (action === "sync") runSync(target);
    else if (action === "scan") runScan(target);
    else if (action === "retry") render();
    else if (action === "plan-preview") loadPlanPreview(target);
    else if (action === "automation-run") runAutomation(target);
    else if (action === "mission-cancel") cancelMission(target.getAttribute("data-id"), target);
    else if (action === "mission-delete") deleteMission(target.getAttribute("data-id"), target);
    if (action === "sync" || action === "scan") event.preventDefault();
  });

  document.addEventListener("submit", function (event) {
    if (event.target && event.target.id === "mission-form") {
      event.preventDefault();
      launchMission(event.target);
    }
  });

  document.getElementById("scan-btn").addEventListener("click", function (e) { runScan(e.currentTarget); });
  document.getElementById("sync-btn").addEventListener("click", function (e) { runSync(e.currentTarget); });
  document.getElementById("watchlist-refresh").addEventListener("click", loadWatchlist);

  document.getElementById("search-form").addEventListener("submit", function (event) {
    event.preventDefault();
    var raw = document.getElementById("search-input").value.trim();
    if (!raw) return;
    var needle = raw.toLowerCase();
    var match = state.assets.find(function (a) {
      return a.symbol.toLowerCase() === needle || a.name.toLowerCase() === needle;
    }) || state.assets.find(function (a) {
      return a.symbol.toLowerCase().indexOf(needle) === 0 || a.name.toLowerCase().indexOf(needle) !== -1;
    });
    if (match) {
      document.getElementById("search-input").blur();
      go("#/asset/" + encodeURIComponent(match.symbol));
    } else {
      toast("err", "Not tracked", '"' + raw + '" is not in the stored universe yet. Run a sync or check the symbol.');
    }
  });

  window.addEventListener("hashchange", render);

  // initial load
  Promise.all([loadAssets(), loadHealth(), loadWatchlist()]).catch(function () {}).then(render);
})();
