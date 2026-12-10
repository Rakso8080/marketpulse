/* Mission page rendering. Owns the mission DOM, its update cache and the live spider instance. */
(function () {
  "use strict";

  var ACTIVE = { queued: true, planning: true, running: true };
  var STANCE_LABELS = {
    constructive: "konstruktiv",
    cautious: "forsiktig",
    mixed: "blandet",
    insufficient: "utilstrekkelig",
  };
  var MISSION_LABELS = {
    early_entry: "Early entry",
    catalyst_scan: "Catalyst scan",
    technical_setup: "Technical setup",
    fundamental_check: "Fundamental check",
    claim_check: "Claim check",
    custom: "Custom research",
  };

  function isActive(mission) {
    return !!(mission && ACTIVE[mission.status]);
  }

  function missionLabel(kind) {
    return MISSION_LABELS[kind] || kind;
  }

  function stanceLabel(stance) {
    return STANCE_LABELS[stance] || stance;
  }

  function sourceHref(url, helpers) {
    if (!url) return "";
    if (url.charAt(0) === "/") return url;
    return helpers.safeUrl(url);
  }

  function confidenceBar(value, esc) {
    var pctValue = Math.round((Number(value) || 0) * 100);
    return '<span class="conf"><span class="conf-bar"><i style="width:' + pctValue + '%"></i></span>' + pctValue + "%</span>";
  }

  function findingCard(item, helpers) {
    var esc = helpers.esc;
    var href = sourceHref(item.source_url, helpers);
    var source = item.source_title || item.source_domain || "source";
    var verdict = item.verdict || (item.group === "verification" ? item.value : "");
    var verdictLabels = { corroborated: "bekreftet", contradicted: "motsagt", unverifiable: "uverifisert" };
    var verdictClasses = { corroborated: "ok", contradicted: "error", unverifiable: "degraded" };
    var verdictHtml = verdict
      ? `<span class="status-chip ${verdictClasses[verdict] || "degraded"}">${esc(verdictLabels[verdict] || verdict)}</span>`
      : "";
    var evidenceLinks = (item.evidence_urls || []).map(function (url) {
      if (url === item.source_url) return "";
      var safe = helpers.safeUrl(url);
      if (!safe) return "";
      return `<a href="${esc(safe)}" target="_blank" rel="noopener noreferrer">${esc((url.split("/")[2] || url))} \u2197</a>`;
    }).filter(Boolean).join("");
    var evidenceHtml = evidenceLinks ? `<div class="finding-evidence">${evidenceLinks}</div>` : "";
    var uncheckedHtml = item.unchecked_reason
      ? `<p class="muted small finding-unchecked">Ikke bekreftet: ${esc(item.unchecked_reason)}</p>`
      : "";
    var reasonHtml = item.reason && item.reason !== item.unchecked_reason
      ? `<p class="muted small finding-reason">${esc(item.reason)}</p>`
      : "";
    var meta = [];
    if (item.page_id) meta.push("page #" + esc(item.page_id));
    if (item.source_domain) meta.push(esc(item.source_domain));
    if (item.published_at) meta.push("published " + esc(helpers.shortDate(item.published_at)));
    if (item.retrieved_at) meta.push("retrieved " + esc(helpers.timeAgo(item.retrieved_at)));
    if (item.freshness === "aging" || item.freshness === "stale") {
      var freshLabel = item.freshness === "stale" ? "gammel" : "eldre";
      meta.push('<span class="freshness ' + esc(item.freshness) + '">' + esc(freshLabel) + (item.age_days !== null && item.age_days !== undefined ? " \u00b7 " + esc(item.age_days) + "d" : "") + "</span>");
    }
    if (item.group !== "verification") {
      meta.push(esc(item.corroboration || "single-source"));
    }
    var link = href
      ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(source)} \u2197</a>`
      : `<span>${esc(source)}</span>`;
    return `<article class="finding">
      <div class="finding-top"><div class="finding-claim">${esc(item.claim)}</div>${verdictHtml || (item.value ? `<span class="finding-value">${esc(item.value)}</span>` : "")}</div>
      ${item.quote ? `<blockquote class="finding-quote">${esc(item.quote)}</blockquote>` : ""}
      ${evidenceHtml}${uncheckedHtml}${reasonHtml}
      <div class="finding-meta">${link}${meta.map(function (m) { return `<span>${m}</span>`; }).join("")}${confidenceBar(item.confidence, esc)}</div>
    </article>`;
  }

  function citationHtml(value, byId, helpers) {
    var text = String(value || "");
    var out = "";
    var last = 0;
    var marker = /\[#?(\d+)\]/g;
    var match;
    while ((match = marker.exec(text))) {
      out += helpers.esc(text.slice(last, match.index));
      var finding = byId[match[1]];
      if (finding) {
        var href = sourceHref(finding.source_url, helpers);
        var label = "[" + match[1] + "]";
        out += href
          ? `<a class="cite" href="${helpers.esc(href)}" target="_blank" rel="noopener noreferrer">${helpers.esc(label)}</a>`
          : `<span class="cite">${helpers.esc(label)}</span>`;
      } else {
        out += helpers.esc(match[0]);
      }
      last = match.index + match[0].length;
    }
    return out + helpers.esc(text.slice(last));
  }

  function answerCard(report, helpers) {
    var answer = report.answer;
    if (!answer || !answer.headline) return "";
    var esc = helpers.esc;
    var points = (answer.points || []).map(function (point) {
      var safe = helpers.safeUrl(point.url || "");
      var sourceLabel = (point.domain || "kilde") + (point.fetched === false ? " \u00b7 ekstern" : "");
      var source = safe
        ? `<a href="${esc(safe)}" target="_blank" rel="noopener noreferrer">${esc(sourceLabel)} \u2197</a>`
        : `<span class="answer-source-none">${esc(point.source_note || "ingen ekstern lenke")}</span>`;
      var quote = point.quote ? `<blockquote class="answer-quote">${esc(point.quote)}</blockquote>` : "";
      return `<li><span class="answer-point">${esc(point.text || "")}</span>${quote}${source}</li>`;
    }).join("");
    var local = (answer.local_context || []).map(function (item) {
      return `<li><span class="answer-point">${esc(item.text || "")}</span><span class="answer-source-none">${esc(item.source_note || "ingen ekstern lenke")}</span></li>`;
    }).join("");
    var localHtml = local
      ? `<div class="answer-local"><strong>Lokale data</strong><ul>${local}</ul></div>`
      : "";
    var counter = answer.counterpoint
      ? `<p class="answer-counter"><strong>Motpunkt:</strong> ${esc(answer.counterpoint)}</p>`
      : "";
    var changes = (answer.what_would_change || []).length
      ? `<div class="answer-change"><strong>Dette mangler</strong><ul>${answer.what_would_change.map(function (item) { return `<li>${esc(item)}</li>`; }).join("")}</ul></div>`
      : "";
    var directionLabels = { down: "ned", up: "opp", mixed: "delt", insufficient: "tynt" };
    var directionClasses = { down: "bearish", up: "bullish", mixed: "mixed", insufficient: "unknown" };
    var direction = answer.direction || report.stance;
    var basis = answer.basis || {};
    var chips = [];
    if (basis.facts !== undefined) chips.push(`${basis.facts} fakta`);
    if (basis.domains !== undefined) chips.push(`${basis.domains} domener`);
    if (basis.checked) chips.push(`${basis.checked} påstander kontrollert`);
    if (basis.checked) {
      chips.push(`${basis.corroborated} bekreftet \u00b7 ${basis.contradicted} motsagt \u00b7 ${basis.unverified} uverifisert`);
    }
    return `<section class="answer-card">
      <div class="answer-kicker"><span>Svar</span><span class="verdict ${directionClasses[direction] || "unknown"}">${esc(directionLabels[direction] || stanceLabel(report.stance || "insufficient"))}</span></div>
      <h3 class="answer-headline">${esc(answer.headline)}</h3>
      ${points ? `<ol class="answer-points">${points}</ol>` : ""}
      ${localHtml}
      ${counter}
      ${changes}
      ${chips.length ? `<div class="answer-basis">${chips.map(function (chip) { return `<span>${esc(chip)}</span>`; }).join("")}</div>` : ""}
    </section>`;
  }

  function pageCard(page, missionId, helpers) {
    var esc = helpers.esc;
    var href = helpers.safeUrl(page.final_url || page.url);
    var shot = page.screenshot_path ? page.screenshot_path.split("/").pop() : "";
    var shotUrl = shot ? "/media/" + encodeURIComponent(missionId) + "/" + encodeURIComponent(shot) : "";
    var shotHtml = shotUrl
      ? `<a class="page-shot" href="${shotUrl}" target="_blank" rel="noopener"><img src="${shotUrl}" alt="Screenshot of ${esc(page.title || page.domain || "page")}" loading="lazy"></a>`
      : `<div class="page-shot empty-shot">no screenshot</div>`;
    var title = href
      ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(page.title || page.url)} \u2197</a>`
      : esc(page.title || page.url);
    return `<article class="page-card">
      ${shotHtml}
      <div class="page-body">
        <div class="page-title">${title}</div>
        <div class="page-meta"><span>${esc(page.domain || "")}</span>${helpers.statusChip(page.status)}${page.http_status ? `<span>HTTP ${esc(page.http_status)}</span>` : ""}${page.published_at ? `<span>${esc(helpers.shortDate(page.published_at))}</span>` : ""}</div>
        ${page.excerpt ? `<p class="page-excerpt">${esc(page.excerpt.slice(0, 280))}</p>` : ""}
        ${page.error ? `<p class="page-error">${esc(page.error)}</p>` : ""}
      </div>
    </article>`;
  }

  function missionShellHtml(mission, helpers) {
    var esc = helpers.esc;
    return `<div class="mission-head panel" data-mission-shell="${esc(mission.id)}"><div class="panel-body">
      <div class="mission-top">
        <div>
          <div class="mission-eyebrow">Oppdrag #${mission.id} \u00b7 ${esc(missionLabel(mission.kind))}</div>
          <h2 class="mission-goal">${esc(mission.goal)}</h2>
          <div class="mission-meta"><span>${(mission.symbols || []).map(esc).join(" \u00b7 ")}</span><span>${mission.mode === "headed" ? "Chrome-vindu" : "bakgrunn"}</span><span>${esc(mission.model || "lokal modell")}</span><span>${esc(helpers.timeAgo(mission.created_at))}</span></div>
        </div>
        <div class="mission-actions" data-mission-actions></div>
      </div>
      <div class="progress"><i data-mission-bar style="width:0%"></i></div>
      <div class="mission-progress-line" data-mission-line></div>
      <div data-mission-verdict></div>
    </div></div>
    <div class="spider-live-host" data-spider-live-host></div>
    <div class="layout spider-layout">
      <div class="col">
        <div class="panel"><div class="panel-head"><h2>Plan og fremdrift</h2><span class="hint" data-mission-step-count></span></div>
          <div class="panel-body"><ol class="timeline" data-mission-timeline></ol><div class="event-log" data-mission-event-log hidden><h3>Hendelser</h3><ul data-mission-events></ul></div></div>
        </div>
        <div class="panel"><div class="panel-head"><h2>Funn og bevis</h2><span class="hint" data-mission-fact-count></span></div>
          <div class="panel-body report-body" data-mission-report></div>
        </div>
      </div>
      <div class="col">
        <div class="panel"><div class="panel-head"><h2>Sider edderkoppen leste</h2><span class="hint" data-mission-page-count></span></div>
          <div class="panel-body tight page-list" data-mission-pages></div>
        </div>
        <div class="panel"><div class="panel-head"><h2>Budsjett</h2></div>
          <div class="panel-body spider-facts" data-mission-budget></div>
        </div>
      </div>
    </div>`;
  }

  function paintMission(instance, mission, parts) {
    var host = instance.host;
    var esc = instance.helpers.esc;
    var setHtml = function (selector, html) {
      var node = host.querySelector(selector);
      if (node) node.innerHTML = html;
    };
    var setText = function (selector, text) {
      var node = host.querySelector(selector);
      if (node) node.textContent = text;
    };
    setHtml("[data-mission-actions]", parts.actionsHtml);
    setHtml("[data-mission-line]", `<span>${esc(mission.message || "Venter\u2026")}</span><span class="mono">${parts.progress}%</span>`);
    setHtml("[data-mission-verdict]", parts.verdictHtml);
    var bar = host.querySelector("[data-mission-bar]");
    if (bar) bar.style.width = parts.progress + "%";
    setText("[data-mission-step-count]", parts.steps.length + " steg");
    setText("[data-mission-page-count]", String(parts.pages.length));
    setText("[data-mission-fact-count]", parts.factCount + " funn \u00b7 fakta");

    var cache = instance.cache;
    var stepSig = parts.steps.map(function (step) {
      return [step.id, step.status, step.items, step.error || ""].join(":");
    }).join("|");
    var stepsChanged = stepSig !== cache.steps;
    var eventsChanged = parts.events.length !== cache.events;
    var reportChanged = parts.reportSig !== cache.report;
    var pagesChanged = parts.pages.length !== cache.pages;
    if (stepsChanged) {
      setHtml("[data-mission-timeline]", parts.stepsHtml);
      cache.steps = stepSig;
    }
    if (eventsChanged) {
      setHtml("[data-mission-events]", parts.eventsHtml);
      var log = host.querySelector("[data-mission-event-log]");
      if (log) log.hidden = !parts.events.length;
      cache.events = parts.events.length;
    }
    if (reportChanged) {
      setHtml("[data-mission-report]", parts.reportHtml);
      cache.report = parts.reportSig;
    }
    if (pagesChanged) {
      setHtml("[data-mission-pages]", parts.pagesHtml);
      cache.pages = parts.pages.length;
    }
    if (reportChanged || pagesChanged) setHtml("[data-mission-budget]", parts.budgetHtml);
    if (window.SpiderLive && instance.spiderLive) SpiderLive.update(instance.spiderLive, mission);
  }

  function create(host, helpers) {
    var instance = {
      host: host,
      helpers: helpers,
      missionId: null,
      cache: null,
      spiderLive: null,
    };

    function reset() {
      if (instance.spiderLive && window.SpiderLive) SpiderLive.destroy(instance.spiderLive);
      instance.spiderLive = null;
      instance.missionId = null;
      instance.cache = null;
    }

    function render(mission) {
      var esc = helpers.esc;
      var report = mission.report || {};
      var findings = mission.findings || [];
      var factCount = findings.filter(function (f) {
        return (f.kind || "fact") === "fact" && !((f.evidence || {}).group === "verification");
      }).length;
      var steps = mission.steps || [];
      var pages = mission.pages || [];
      var active = isActive(mission);
      var stance = report.stance || "insufficient";
      var stanceClass = stance === "constructive" ? "bullish" : stance === "cautious" ? "bearish" : stance === "mixed" ? "mixed" : "unknown";
      var progress = Math.max(0, Math.min(100, Number(mission.progress) || 0));
      var plan = mission.plan || {};
      var events = mission.events || [];
      var gaps = (report.gaps || []).slice();
      var summaryHtml = report.summary && report.summary.length
        ? `<ul class="report-summary">${report.summary.map(function (line) { return `<li>${esc(line)}</li>`; }).join("")}</ul>`
        : `<p class="muted small">${active ? "Rapporten bygges mens edderkoppen jobber." : "Ingen oppsummering er lagret."}</p>`;

      var sectionsHtml = (report.sections || []).map(function (section) {
        return `<section class="finding-section"><h3>${esc(section.title)} <span class="hint">${(section.items || []).length}</span></h3>${(section.items || []).map(function (item) { return findingCard(item, helpers); }).join("")}</section>`;
      }).join("");
      if (!sectionsHtml && findings.length) {
        var groups = {};
        findings.forEach(function (f) {
          var group = (f.evidence || {}).group || "other";
          (groups[group] = groups[group] || []).push(f);
        });
        var labels = { filings: "SEC-filings", financials: "Rapporterte tall", technical: "Pris og volum", news: "Nyheter", search: "S\u00f8k", other: "Andre funn" };
        sectionsHtml = Object.keys(groups).map(function (key) {
          return `<section class="finding-section"><h3>${esc(labels[key] || key)} <span class="hint">${groups[key].length}</span></h3>${groups[key].map(function (item) { return findingCard(item, helpers); }).join("")}</section>`;
        }).join("");
      }

      var aiHtml = "";
      var ai = report.ai_interpretation;
      if (ai) {
        var byId = {};
        findings.forEach(function (finding) { byId[finding.id] = finding; });
        var risks = (ai.risks || []).map(function (r) { return `<li>${citationHtml(r, byId, helpers)}</li>`; }).join("");
        var questions = (ai.open_questions || []).map(function (q) { return `<li>${citationHtml(q, byId, helpers)}</li>`; }).join("");
        var counterpoints = (ai.counterpoints || []).map(function (item) { return `<li>${citationHtml(item, byId, helpers)}</li>`; }).join("");
        var changes = (ai.what_would_change || []).map(function (item) { return `<li>${citationHtml(item, byId, helpers)}</li>`; }).join("");
        // Older unstructured replies stored the model's raw JSON as the
        // interpretation. That is not prose; say so instead of dumping it.
        var rawJson = ai.unstructured && /^\s*\{/.test(String(ai.interpretation || ""));
        aiHtml = `<div class="ai-block">
          <div class="ai-head"><span>AI-tolkning \u00b7 generert, ikke verifisert</span><span class="mono">${esc(report.model || "local")}</span></div>
          <div class="ai-body">
            ${ai.answer ? `<div class="ai-answer"><strong>Svar</strong><p>${citationHtml(ai.answer, byId, helpers)}</p></div>` : ""}
            ${ai.summary ? `<p>${citationHtml(ai.summary, byId, helpers)}</p>` : ""}
            ${ai.interpretation && !rawJson ? `<p>${citationHtml(ai.interpretation, byId, helpers)}</p>` : ""}
            ${rawJson ? '<p class="muted small">Modellen svarte ikke med gyldig JSON. Svaret over er bygget fra lagrede funn.</p>' : ""}
            ${counterpoints ? `<div class="ai-list"><strong>Motpunkter</strong><ul>${counterpoints}</ul></div>` : ""}
            ${changes ? `<div class="ai-list"><strong>Hva som ville endret svaret</strong><ul>${changes}</ul></div>` : ""}
            ${risks ? `<div class="ai-list"><strong>Risiko</strong><ul>${risks}</ul></div>` : ""}
            ${questions ? `<div class="ai-list"><strong>\u00c5pne sp\u00f8rsm\u00e5l</strong><ul>${questions}</ul></div>` : ""}
            <p class="ai-caveat">${esc(ai.caveat || "Kun tolkning. Fakta st\u00e5r over.")}</p>
          </div>
        </div>`;
      }

      var stepsHtml = steps.map(function (step) {
        return `<li class="timeline-step ${esc(step.status)}"><span class="tl-dot"></span><div class="tl-body">
          <div class="tl-top"><strong>${esc(step.action)}</strong>${step.target ? `<span class="mono">${esc(step.target)}</span>` : ""}${helpers.statusChip(step.status)}</div>
          ${step.reason ? `<p class="muted small">${esc(step.reason)}</p>` : ""}
          ${step.error ? `<p class="page-error">${esc(step.error)}</p>` : ""}
          ${step.items ? `<p class="hint">${step.items} funn</p>` : ""}
        </div></li>`;
      }).join("");

      var eventsHtml = events.slice(-10).map(function (event) {
        return `<li class="event ${esc(event.level)}"><span>${esc(event.message)}</span><span class="hint">${esc(helpers.timeAgo(event.created_at))}</span></li>`;
      }).join("");

      var gapsHtml = gaps.length
        ? `<div class="gaps"><h3>Manglende data</h3><ul>${gaps.map(function (g) { return `<li>${esc(g)}</li>`; }).join("")}</ul></div>`
        : "";

      var pagesHtml = pages.map(function (p) { return pageCard(p, mission.id, helpers); }).join("") || `<div class="empty"><strong>Ingen sider enn\u00e5</strong>Bilder og tekst lagres n\u00e5r Chrome bes\u00f8ker en side.</div>`;
      var budgetHtml = `
        <div><span>Sider brukt</span><strong>${((report.budget_used || {}).pages_used) || 0} / ${(plan.budget || {}).max_pages || "\u2014"}</strong></div>
        <div><span>Domener</span><strong>${Object.keys((report.budget_used || {}).domains || {}).length}</strong></div>
        <div><span>Kilder</span><strong>${(report.sources || []).length}</strong></div>
        <div><span>Modell</span><strong>${report.model ? "brukt" : "ikke brukt"}</strong></div>`;
      var actionsHtml = helpers.statusChip(mission.status) +
        (active
          ? `<button class="btn btn-sm" data-action="mission-cancel" data-id="${mission.id}">Avbryt</button>`
          : `<button class="btn btn-sm" data-action="mission-delete" data-id="${mission.id}">Slett</button>`) +
        (report.stance ? `<a class="btn btn-sm" href="/api/missions/${mission.id}/report.md" target="_blank" rel="noopener">Rapport .md</a>` : "");
      var verdictHtml = report.stance
        ? `<div class="verdict-row" style="margin-top:14px"><span class="verdict ${stanceClass}">${esc(stanceLabel(stance))}</span><span class="muted small">tillit</span>${confidenceBar(report.confidence, esc)}<span class="muted small">${findings.length} funn \u00b7 ${(report.sources || []).length} kilder</span></div>`
        : "";
      var answerHtml = answerCard(report, helpers);
      var reportHtml = answerHtml + summaryHtml + gapsHtml + sectionsHtml + aiHtml;
      var reportSig = JSON.stringify(report || {});
      var shell = host.querySelector("[data-mission-shell]");
      var sameShell = !!(shell && instance.missionId === String(mission.id));

      if (!sameShell) {
        if (instance.spiderLive && window.SpiderLive) SpiderLive.destroy(instance.spiderLive);
        instance.spiderLive = null;
        host.innerHTML = missionShellHtml(mission, helpers);
        instance.missionId = String(mission.id);
        instance.cache = { steps: "", events: -1, report: "", pages: -1 };
        var liveHost = host.querySelector("[data-spider-live-host]");
        if (window.SpiderLive && liveHost) {
          instance.spiderLive = SpiderLive.mount(liveHost, mission, { safeUrl: helpers.safeUrl });
        }
      }

      paintMission(instance, mission, {
        actionsHtml: actionsHtml,
        progress: progress,
        verdictHtml: verdictHtml,
        steps: steps,
        events: events,
        stepsHtml: stepsHtml,
        eventsHtml: eventsHtml,
        pages: pages,
        pagesHtml: pagesHtml,
        reportHtml: reportHtml,
        reportSig: reportSig,
        budgetHtml: budgetHtml,
        factCount: factCount,
      });
    }

    return { render: render, reset: reset };
  }

  window.MissionView = {
    create: create,
    isActive: isActive,
    missionLabel: missionLabel,
    stanceLabel: stanceLabel,
  };
})();
