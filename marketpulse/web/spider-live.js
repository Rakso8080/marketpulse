/* Live spider DOM: graph, page cards and catch stream from stored mission
   data. Queue, phases and timers live in spider-playback.js. */
(function () {
  "use strict";

  var W = 1000;
  var H = 360;
  var MAX_CATCH = 8;
  var ACTIVE = { queued: true, planning: true, running: true };
  var GROUP_LABELS = {
    filings: "SEC-filing",
    financials: "rapporttall",
    technical: "pris/volum",
    news: "nyhet",
    search: "søk",
    verification: "sjekk",
    other: "funn",
  };

  function esc(value) {
    if (value === null || value === undefined) return "";
    return String(value).replace(/[&<>"']/g, function (char) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char];
    });
  }

  function active(mission) {
    return !!(mission && ACTIVE[mission.status]);
  }

  function reducedMotion() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function when(value) {
    var stamp = Date.parse(value || "");
    return isFinite(stamp) ? stamp : null;
  }

  function elapsed(mission) {
    var start = when(mission.started_at) || when(mission.created_at);
    if (!start) return "—";
    var end = active(mission) ? Date.now() : (when(mission.finished_at) || Date.now());
    var seconds = Math.max(0, Math.floor((end - start) / 1000));
    if (seconds < 60) return seconds + "s";
    var minutes = Math.floor(seconds / 60);
    if (minutes < 60) return minutes + "m " + (seconds % 60) + "s";
    return Math.floor(minutes / 60) + "t " + (minutes % 60) + "m";
  }

  function stepPoint(index, total) {
    if (total <= 1) return { x: 500, y: 190 };
    var pad = 100;
    return {
      x: pad + (index / (total - 1)) * (W - pad * 2),
      y: 190 + Math.sin(index * 1.18 + 0.35) * 48,
    };
  }

  function pageStep(page, steps) {
    if (page.step_id !== null && page.step_id !== undefined) {
      for (var i = 0; i < steps.length; i += 1) {
        if (String(steps[i].id) === String(page.step_id)) return steps[i].id;
      }
    }
    var fetched = when(page.fetched_at);
    if (!fetched) return steps.length ? steps[0].id : null;
    var best = null;
    for (var j = 0; j < steps.length; j += 1) {
      var step = steps[j];
      var end = when(step.finished_at);
      if (!end) continue;
      var start = end - (Number(step.duration_ms) || 0);
      if (fetched >= start - 1500 && fetched <= end + 1500) best = step;
    }
    if (best) return best.id;
    for (var k = 0; k < steps.length; k += 1) {
      var finish = when(steps[k].finished_at);
      if (finish && finish <= fetched) best = steps[k];
    }
    return best ? best.id : (steps.length ? steps[0].id : null);
  }

  function buildModel(mission) {
    var steps = (mission.steps || []).slice().sort(function (a, b) {
      return (Number(a.idx) || 0) - (Number(b.idx) || 0) || (a.id - b.id);
    });
    var pages = (mission.pages || []).slice().sort(function (a, b) { return a.id - b.id; });
    var findings = (mission.findings || []).slice().sort(function (a, b) { return a.id - b.id; });
    var pageOwners = {};
    var pageById = {};
    var byStep = {};
    var caught = {};
    steps.forEach(function (step) { byStep[step.id] = []; });
    findings.forEach(function (finding) {
      var pageId = (finding.evidence || {}).page_id;
      if (pageId) caught[pageId] = true;
    });
    pages.forEach(function (page) {
      var owner = pageStep(page, steps);
      pageOwners[page.id] = owner;
      pageById[page.id] = page;
      if (owner !== null && owner !== undefined) byStep[owner].push(page);
    });

    var positions = { start: { x: 48, y: 190 } };
    steps.forEach(function (step, index) {
      var point = stepPoint(index, steps.length);
      positions["step:" + step.id] = point;
      var list = byStep[step.id] || [];
      list.forEach(function (page, slot) {
        // A page's slot depends only on pages already before it, so appending
        // a page never moves an existing leaf.
        var ring = Math.floor(slot / 5);
        var angle = Math.PI * (0.18 + (slot % 5) * 0.16);
        var radius = 56 + ring * 22;
        positions["page:" + page.id] = {
          x: point.x + Math.cos(angle) * radius,
          y: point.y + Math.sin(angle) * (radius * 0.9) + 8,
        };
      });
    });

    var running = null;
    var lastDone = null;
    steps.forEach(function (step) {
      if (step.status === "running") running = step;
      if (step.status !== "pending" && step.status !== "running") lastDone = step;
    });
    var latestPage = pages.length ? pages[pages.length - 1] : null;
    var target = null;
    if (latestPage) {
      target = { id: "page:" + latestPage.id, page: latestPage, stepId: pageOwners[latestPage.id] };
    } else if (running) {
      target = { id: "step:" + running.id, step: running };
    } else if (lastDone) {
      target = { id: "step:" + lastDone.id, step: lastDone };
    } else if (steps.length) {
      target = { id: "step:" + steps[0].id, step: steps[0] };
    } else {
      target = { id: "start" };
    }

    var caughtPages = Object.keys(caught).sort().join(",");
    var signature = [
      mission.id,
      mission.status,
      steps.map(function (step) { return step.id + ":" + step.status + ":" + step.idx; }).join("|"),
      pages.map(function (page) { return page.id + ":" + (pageOwners[page.id] || ""); }).join("|"),
      caughtPages,
    ].join("::");

    return {
      mission: mission,
      active: active(mission),
      steps: steps,
      pages: pages,
      pageById: pageById,
      findings: findings,
      pageOwners: pageOwners,
      byStep: byStep,
      caught: caught,
      positions: positions,
      target: target,
      latestPage: latestPage,
      activeStep: running || steps.filter(function (step) { return step.status === "pending"; })[0] || steps[steps.length - 1] || null,
      done: steps.filter(function (step) { return step.status !== "pending" && step.status !== "running"; }).length,
      signature: signature,
    };
  }

  function link(from, to) {
    if (!from || !to) return "";
    return '<path d="M' + from.x.toFixed(1) + ' ' + from.y.toFixed(1) +
      ' L' + to.x.toFixed(1) + ' ' + to.y.toFixed(1) + '"></path>';
  }

  function tonePage(status) {
    if (status === "ok" || status === "http_fallback") return "ok";
    if (status === "duplicate" || status === "paywall" || status === "partial") return "degraded";
    return "error";
  }

  function toneStep(status) {
    if (status === "running") return "running";
    if (status === "ok") return "ok";
    if (status === "pending") return "pending";
    if (status === "degraded" || status === "skipped" || status === "cancelled") return "degraded";
    return "error";
  }

  function nodeLabel(value, max) {
    var text = String(value || "");
    return text.length > max ? text.slice(0, max - 1) + "…" : text;
  }

  function graphHtml(model) {
    var links = [];
    if (model.steps.length) {
      links.push(link(model.positions.start, model.positions["step:" + model.steps[0].id]));
      for (var i = 1; i < model.steps.length; i += 1) {
        links.push(link(
          model.positions["step:" + model.steps[i - 1].id],
          model.positions["step:" + model.steps[i].id]
        ));
      }
    }
    var nodes = [];
    nodes.push('<g class="web-node web-start" data-node-id="start" transform="translate(48 190)">' +
      '<circle r="7"></circle><text y="22" text-anchor="middle">plan</text></g>');
    model.steps.forEach(function (step) {
      var point = model.positions["step:" + step.id];
      nodes.push('<g class="web-node web-step ' + toneStep(step.status) + '" data-node-id="step:' + step.id +
        '" transform="translate(' + point.x.toFixed(1) + ' ' + point.y.toFixed(1) + ')">' +
        '<circle r="10"></circle>' +
        '<text y="-17" text-anchor="middle">' + esc(nodeLabel(step.action, 18)) + '</text>' +
        '</g>');
      (model.byStep[step.id] || []).forEach(function (page) {
        var leaf = model.positions["page:" + page.id];
        links.push(link(point, leaf));
        var caught = model.caught[page.id] ? " caught" : "";
        nodes.push('<g class="web-node web-page ' + tonePage(page.status) + caught + '" data-node-id="page:' + page.id +
          '" data-step-id="' + step.id + '" transform="translate(' + leaf.x.toFixed(1) + ' ' + leaf.y.toFixed(1) + ')">' +
          '<title>' + esc((page.title || page.url || page.domain || "side")) + '</title>' +
          '<circle r="5.5"></circle>' +
          '<text y="17" text-anchor="middle">' + esc(nodeLabel(page.domain || page.url, 18)) + '</text>' +
          '</g>');
      });
    });

    var deco = [
      '<path d="M620 18 C760 4 900 40 976 140"></path>',
      '<path d="M660 44 C780 34 890 70 946 154"></path>',
      '<path d="M704 72 C804 64 878 96 920 166"></path>',
      '<path d="M620 18 L920 166 M976 140 L704 72 M946 154 L660 44"></path>',
    ].join("");

    return '<svg class="spider-web" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="Kart over edderkoppens steg og sider">' +
      '<g class="web-deco" aria-hidden="true">' + deco + '</g>' +
      '<g class="web-links">' + links.join("") + '</g>' +
      '<g class="web-nodes">' + nodes.join("") + '</g>' +
      '<line class="spider-thread" x1="0" y1="0" x2="0" y2="0"></line>' +
      '<g class="spider" data-node-id="start" transform="translate(48 190)">' +
        '<g class="spider-legs">' +
          '<path d="M-3 -2 C-13 -10 -23 -14 -31 -25"></path>' +
          '<path d="M-4 2 C-16 -3 -28 -5 -38 -13"></path>' +
          '<path d="M-3 6 C-15 8 -25 14 -32 23"></path>' +
          '<path d="M0 9 C-9 16 -16 24 -18 34"></path>' +
          '<path d="M3 -2 C13 -10 23 -14 31 -25"></path>' +
          '<path d="M4 2 C16 -3 28 -5 38 -13"></path>' +
          '<path d="M3 6 C15 8 25 14 32 23"></path>' +
          '<path d="M0 9 C9 16 16 24 18 34"></path>' +
        '</g>' +
        '<ellipse class="spider-abdomen" cx="0" cy="4" rx="8" ry="10"></ellipse>' +
        '<circle class="spider-head" cx="0" cy="-8" r="5.5"></circle>' +
        '<circle class="spider-eye" cx="-2" cy="-9" r="1.2"></circle>' +
        '<circle class="spider-eye" cx="2" cy="-9" r="1.2"></circle>' +
      '</g>' +
      '</svg>';
  }

  function shell() {
    return '<section class="spider-live">' +
      '<div class="spider-live-head">' +
        '<div class="spider-live-intro">' +
          '<div class="spider-live-kicker"><span class="spider-live-dot"></span><span data-live-badge>LIVE</span></div>' +
          '<h2 data-live-title>Edderkoppen jobber</h2>' +
          '<p class="muted small" data-live-sub>Venter på planen.</p>' +
        '</div>' +
        '<div class="spider-live-tools">' +
          '<div class="spider-live-stats" data-live-stats></div>' +
          '<button class="btn btn-sm spider-replay" data-spider-replay hidden>Spill av igjen</button>' +
        '</div>' +
      '</div>' +
      '<div class="spider-live-grid">' +
        '<div class="spider-stage">' +
          '<div class="spider-stage-empty" data-stage-empty hidden>Planen er tom.</div>' +
          '<div class="spider-map" data-spider-map></div>' +
          '<div class="spider-legend"><span><i class="lg-step"></i>steg</span><span><i class="lg-page"></i>side</span><span><i class="lg-catch"></i>funn</span></div>' +
        '</div>' +
        '<aside class="spider-side" data-spider-current></aside>' +
      '</div>' +
      '<div class="catch-panel">' +
        '<div class="catch-head"><h3>Fangststrøm</h3><span class="hint" data-catch-count></span></div>' +
        '<div class="catch-list" data-spider-catch></div>' +
      '</div>' +
      '<p class="spider-caption">Kartet viser bare steg og sider som er lagret i oppdraget. Bevegelsen følger de lagrede sidene.</p>' +
    '</section>';
  }

  function statusLabel(status) {
    var labels = {
      queued: "i kø", planning: "planlegger", running: "kjører", completed: "ferdig",
      failed: "feilet", cancelled: "avbrutt", interrupted: "avbrutt",
      pending: "venter", ok: "ok", degraded: "delvis", skipped: "hoppet over",
      error: "feil", robots_denied: "robots", duplicate: "duplikat",
      paywall: "betalingsmur", blocked: "blokkert", partial: "delvis",
      http_fallback: "http-kopi", browser_error: "nettleserfeil",
    };
    return labels[status] || status || "ukjent";
  }

  function markedText(value) {
    var text = String(value || "");
    var out = "";
    var last = 0;
    var marker = /([+-]?\d[\d.,]*\s?%?)/g;
    var match;
    while ((match = marker.exec(text))) {
      out += esc(text.slice(last, match.index));
      out += "<mark>" + esc(match[1]) + "</mark>";
      last = match.index + match[1].length;
    }
    return out + esc(text.slice(last));
  }

  function readingHtml(reading, findings) {
    if (!reading || !(reading.sentences || []).length) return "";
    var byId = {};
    (findings || []).forEach(function (finding) { byId[finding.id] = finding; });
    var sentences = reading.sentences.map(function (sentence) {
      var picked = sentence.picked || [];
      var claims = picked.map(function (id) { return (byId[id] || {}).claim; }).filter(Boolean);
      return '<p class="read-sentence' + (picked.length ? " is-picked" : "") + '">' +
        '<span class="read-text">' + (picked.length ? markedText(sentence.text) : esc(sentence.text)) + '</span>' +
        (picked.length ? '<span class="picked-tag">sitat</span>' : "") +
        (claims.length ? '<span class="picked-claim">' + esc(claims.join(" · ")) + '</span>' : "") +
        '</p>';
    }).join("");
    var outside = (reading.outside || []).map(function (item) {
      var finding = byId[item.finding_id] || {};
      return '<blockquote><span>' + esc(item.quote) + '</span>' +
        (finding.claim ? '<em>' + esc(finding.claim) + '</em>' : '') + '</blockquote>';
    }).join("");
    var none = "";
    if (!reading.picked_count) {
      none = '<p class="muted small reading-none">Ingen setning ble brukt som sitat herfra.</p>';
    } else if (!reading.matched_count) {
      none = '<p class="muted small reading-none">Sitatet ligger utenfor utdraget.</p>';
    }
    return '<div class="reading-meta">' +
        '<span>' + esc(reading.sentence_count || 0) + ' setninger lest</span>' +
        '<span>' + esc(reading.picked_count || 0) + ' plukket</span>' +
        (reading.truncated ? '<span>utdrag</span>' : "") +
      '</div>' +
      '<div class="read-window">' + sentences + '<i class="scan-line"></i></div>' +
      none +
      (outside ? '<div class="reading-outside"><span>Plukket utenfor utdraget</span>' + outside + '</div>' : "");
  }

  function pageCard(mission, page, helpers, options) {
    options = options || {};
    var raw = page.final_url || page.url;
    var href = helpers && helpers.safeUrl ? helpers.safeUrl(raw) : (/^https?:\/\//i.test(raw || "") ? raw : "");
    var host = "";
    try { host = href ? new URL(href).hostname.replace(/^www\./, "") : (page.domain || ""); } catch (err) { host = page.domain || ""; }
    var shot = page.screenshot_path ? page.screenshot_path.split("/").pop() : "";
    var shotUrl = shot ? "/media/" + encodeURIComponent(mission.id) + "/" + encodeURIComponent(shot) : "";
    var title = page.title || page.url || "Side uten tittel";
    var excerpt = (page.excerpt || "").trim();
    if (excerpt.length > 600) excerpt = excerpt.slice(0, 599) + "…";
    var eyebrow = options.playing
      ? "Leser side " + options.index + " / " + options.total
      : "Siste side";
    var body = page.reading
      ? readingHtml(page.reading, options.findings)
      : (excerpt
          ? '<p class="current-excerpt">' + esc(excerpt) + '</p>'
          : '<p class="current-excerpt muted">Ingen lesbar tekst ble trukket ut; se skjermbildet.</p>');
    return '<div class="current-card">' +
      (shotUrl
        ? '<a class="current-shot" href="' + esc(shotUrl) + '" target="_blank" rel="noopener"><img src="' + esc(shotUrl) + '" alt="Skjermbilde av ' + esc(title) + '" loading="lazy"></a>'
        : '<div class="current-shot is-missing"><span>ingen skjermdump</span></div>') +
      '<div class="current-body">' +
        '<div class="current-eyebrow"><span>' + esc(eyebrow) + '</span><span>' + esc(host) + '</span></div>' +
        '<h3>' + (href ? '<a href="' + esc(href) + '" target="_blank" rel="noopener noreferrer">' + esc(title) + ' ↗</a>' : esc(title)) + '</h3>' +
        '<div class="current-meta"><span class="status-chip ' + (tonePage(page.status) === "ok" ? "ok" : tonePage(page.status)) + '">' + esc(statusLabel(page.status)) + '</span>' +
          (page.fetched_at ? '<span>' + esc(whenAgo(page.fetched_at)) + '</span>' : '') +
          (page.http_status ? '<span>HTTP ' + esc(page.http_status) + '</span>' : '') +
          (page.chars ? '<span>' + esc(page.chars) + ' tegn</span>' : '') +
        '</div>' +
        body +
        (page.error ? '<p class="page-error">' + esc(page.error) + '</p>' : '') +
      '</div>' +
    '</div>';
  }

  function whenAgo(value) {
    var stamp = when(value);
    if (!stamp) return "ukjent tid";
    var seconds = Math.max(0, Math.round((Date.now() - stamp) / 1000));
    if (seconds < 60) return "nå";
    if (seconds < 3600) return Math.round(seconds / 60) + " min siden";
    if (seconds < 86400) return Math.round(seconds / 3600) + " t siden";
    return Math.round(seconds / 86400) + " d siden";
  }

  function waiting(mission, model) {
    var step = model.activeStep;
    var next = step ? step.action + (step.target ? " · " + step.target : "") : "Planen er klar.";
    if (step && step.reason) next = step.reason;
    return '<div class="current-empty">' +
      '<div class="current-orbit"><span></span></div>' +
      '<strong>Ingen sider ennå</strong>' +
      '<p>' + esc(next) + '</p>' +
      (mission.message ? '<p class="muted small">' + esc(mission.message) + '</p>' : '') +
    '</div>';
  }

  function catchHtml(finding, fresh) {
    var evidence = finding.evidence || {};
    var group = evidence.group || finding.kind || "other";
    var label = GROUP_LABELS[group] || group;
    var href = /^https?:\/\//i.test(finding.source_url || "") ? finding.source_url : "";
    var source = finding.source_title || finding.source_domain || "kilde";
    var quote = (finding.quote || "").trim();
    if (quote.length > 170) quote = quote.slice(0, 169) + "…";
    var confidence = Math.round((Number(finding.confidence) || 0) * 100);
    return '<article class="catch-item' + (fresh ? " is-new" : "") + '" data-finding-id="' + esc(finding.id) + '">' +
      '<div class="catch-top"><span class="catch-kind">' + esc(label) + '</span><span class="catch-conf">' + confidence + '%</span></div>' +
      '<p class="catch-claim">' + esc(finding.claim) + '</p>' +
      (quote ? '<blockquote>' + esc(quote) + '</blockquote>' : '') +
      '<div class="catch-meta">' +
        (href ? '<a href="' + esc(href) + '" target="_blank" rel="noopener noreferrer">' + esc(source) + ' ↗</a>' : '<span>' + esc(source) + '</span>') +
        (finding.retrieved_at ? '<span>' + esc(whenAgo(finding.retrieved_at)) + '</span>' : '') +
      '</div>' +
    '</article>';
  }

  function renderStats(host, model, mission, page) {
    var budget = (mission.plan && mission.plan.budget) || mission.budget || {};
    var maxPages = budget.max_pages || "—";
    var reading = page && page.reading;
    host.innerHTML =
      '<span class="spider-stat"><span>Steg</span><strong>' + model.done + " / " + model.steps.length + '</strong></span>' +
      '<span class="spider-stat"><span>Sider</span><strong>' + model.pages.length + " / " + esc(maxPages) + '</strong></span>' +
      '<span class="spider-stat"><span>Funn</span><strong>' + model.findings.length + '</strong></span>' +
      (reading
        ? '<span class="spider-stat"><span>Leste / plukket</span><strong>' + esc(reading.sentence_count || 0) + " / " + esc(reading.picked_count || 0) + '</strong></span>'
        : "") +
      '<span class="spider-stat"><span>Tid</span><strong>' + esc(elapsed(mission)) + '</strong></span>';
  }

  function markCurrent(instance, nodeId) {
    var current = instance.map.querySelectorAll(".is-current");
    for (var index = 0; index < current.length; index += 1) current[index].classList.remove("is-current");
    var node = instance.map.querySelector('[data-node-id="' + String(nodeId).replace(/"/g, "") + '"]');
    if (node) node.classList.add("is-current");
  }

  function placeSpider(instance, point, nodeId) {
    var spider = instance.spider;
    if (!spider || !point) return;
    spider.style.transition = "none";
    spider.style.transform = "translate(" + point.x + "px," + point.y + "px) scale(0.7)";
    if (nodeId) spider.setAttribute("data-node-id", nodeId);
    void spider.getBoundingClientRect();
    spider.style.transition = "";
    instance.spiderPos = point;
  }

  function beginWalk(instance, nodeId) {
    var point = instance.model.positions[nodeId];
    var spider = instance.spider;
    if (!point || !spider) {
      if (point) instance.spiderPos = point;
      return;
    }
    var previous = instance.spiderPos || instance.model.positions.start || point;
    var thread = instance.thread;
    if (thread) {
      thread.setAttribute("x1", previous.x);
      thread.setAttribute("y1", previous.y);
      thread.setAttribute("x2", point.x);
      thread.setAttribute("y2", point.y);
      thread.classList.add("is-visible");
    }
    spider.setAttribute("data-node-id", nodeId);
    spider.classList.add("is-walking");
    spider.style.transition = "none";
    spider.style.transform = "translate(" + previous.x + "px," + previous.y + "px) scale(0.7)";
    void spider.getBoundingClientRect();
    spider.style.transition = "";
    spider.style.transform = "translate(" + point.x + "px," + point.y + "px) scale(0.7)";
    instance.spiderPos = point;
  }

  function stopWalking(instance) {
    if (instance.spider) instance.spider.classList.remove("is-walking");
    if (instance.thread) instance.thread.classList.remove("is-visible");
  }

  function updateStats(instance) {
    var host = instance.root.querySelector("[data-live-stats]");
    if (!host) return;
    var page = instance.playback.pageId() ? instance.model.pageById[instance.playback.pageId()] : null;
    renderStats(host, instance.model, instance.model.mission, page);
  }

  function updateHeader(instance) {
    if (!instance || !instance.model) return;
    var model = instance.model;
    var mission = model.mission;
    var title = "Edderkoppen jobber";
    var badge = "LIVE";

    if (instance.playback.active() && mission.status === "completed") {
      title = "Avspilling av turen";
      badge = "AVSPILLING";
    } else if (instance.playback.active() && (mission.status === "cancelled" || mission.status === "interrupted" || mission.status === "failed")) {
      title = "Edderkoppen stoppet";
      badge = "AVSPILLING";
    } else if (mission.status === "queued" || mission.status === "planning") {
      title = "Edderkoppen våkner";
      badge = "PLAN";
    } else if (mission.status === "completed") {
      title = "Edderkoppen har landet";
      badge = "FERDIG";
    } else if (mission.status === "cancelled" || mission.status === "interrupted") {
      title = "Edderkoppen stoppet";
      badge = "STOPPET";
    } else if (mission.status === "failed") {
      title = "Edderkoppen stoppet";
      badge = "FEILET";
    }

    var sub = mission.message || "";
    if (instance.playback.active()) {
      var page = model.pageById[instance.playback.pageId()];
      var name = page ? (page.domain || page.url || "") : "";
      sub = instance.playback.total()
        ? "Leser " + (name ? name + " · " : "") + "side " + Math.max(1, instance.playback.index()) + " av " + instance.playback.total()
        : "Går gjennom lagrede sider.";
    } else if (!sub && model.activeStep) {
      sub = model.activeStep.action + (model.activeStep.target ? " · " + model.activeStep.target : "");
    }
    if (!sub) sub = model.active ? "Venter på neste steg." : "Rapporten er lagret.";

    instance.root.querySelector("[data-live-title]").textContent = title;
    instance.root.querySelector("[data-live-badge]").textContent = badge;
    instance.root.querySelector("[data-live-sub]").textContent = sub;
    instance.root.classList.toggle("is-playing", instance.playback.active());
  }

  function updateReplay(instance) {
    var button = instance.root.querySelector("[data-spider-replay]");
    if (!button) return;
    button.hidden = !(instance.model.mission.status === "completed" && instance.model.pages.length && !instance.playback.active());
  }

  function showPage(instance, page, options) {
    if (!page) return;
    var host = instance.root.querySelector("[data-spider-current]");
    if (!host) return;
    var reading = page.reading;
    var key = String(page.id) + ":" + (options && options.playing ? "read" : "idle") + ":" +
      (reading ? (reading.offset + ":" + (reading.sentences || []).length + ":" + (reading.picked_count || 0)) : "none");
    if (instance.currentRenderKey === key && host.querySelector(".current-card")) return;
    instance.currentRenderKey = key;
    instance.shownPageId = page.id;
    host.innerHTML = pageCard(instance.model.mission, page, instance.helpers, {
      playing: !!(options && options.playing),
      index: instance.playback.index(),
      total: instance.playback.total(),
      findings: instance.model.findings,
    });
    var image = host.querySelector("img");
    if (image) {
      image.addEventListener("error", function () {
        var frame = image.parentNode;
        if (!frame) return;
        frame.classList.add("is-missing");
        frame.innerHTML = "<span>skjermdump utilgjengelig</span>";
      });
    }
    var picked = host.querySelector(".read-sentence.is-picked");
    if (picked && picked.offsetParent) {
      picked.parentNode.scrollTop = Math.max(0, picked.offsetTop - 26);
    }
  }

  function renderWalking(instance, page) {
    var host = instance.root.querySelector("[data-spider-current]");
    if (!host) return;
    instance.currentRenderKey = null;
    instance.shownPageId = null;
    host.innerHTML = '<div class="current-empty">' +
      '<div class="current-orbit"><span></span></div>' +
      '<strong>Edderkoppen kryper</strong>' +
      '<p>Går til ' + esc(page.domain || page.url || "neste side") + ' …</p>' +
    '</div>';
  }

  function renderWaiting(instance) {
    var host = instance.root.querySelector("[data-spider-current]");
    if (!host) return;
    instance.currentRenderKey = null;
    instance.shownPageId = null;
    host.innerHTML = waiting(instance.model.mission, instance.model);
  }

  function handleStart(instance) {
    instance.root.classList.add("is-playing");
    updateReplay(instance);
    var start = instance.model.positions.start || { x: 48, y: 190 };
    placeSpider(instance, start, "start");
    markCurrent(instance, "start");
  }

  function handleWalk(instance, pageId) {
    var page = instance.model.pageById[pageId];
    if (!page) return;
    if (!instance.shownPageId) renderWalking(instance, page);
    markCurrent(instance, "page:" + pageId);
    updateHeader(instance);
    updateStats(instance);
    beginWalk(instance, "page:" + pageId);
  }

  function handleRead(instance, pageId) {
    var page = instance.model.pageById[pageId];
    if (!page) return;
    stopWalking(instance);
    instance.root.classList.add("is-reading");
    showPage(instance, page, { playing: true });
    var card = instance.root.querySelector(".current-card");
    if (card) card.classList.add("is-reading");
    var pageNode = instance.map.querySelector('[data-node-id="page:' + pageId + '"]');
    if (pageNode) pageNode.classList.add("is-reading");
  }

  function handleReadEnd(instance) {
    clearReading(instance);
  }

  function handleReducedPage(instance, pageId) {
    var page = instance.model.pageById[pageId];
    if (!page) return;
    markCurrent(instance, "page:" + pageId);
    var point = instance.model.positions["page:" + pageId];
    if (point) placeSpider(instance, point, "page:" + pageId);
    showPage(instance, page, { playing: true });
    updateHeader(instance);
    updateStats(instance);
  }

  function handleReset(instance) {
    instance.currentRenderKey = null;
    instance.shownPageId = null;
    instance.knownPages = {};
    instance.model.pages.forEach(function (page) { instance.knownPages[page.id] = true; });
    instance.root.classList.remove("is-playing");
    stopWalking(instance);
    clearReading(instance);
  }

  function handleFinish(instance, pageId) {
    clearReading(instance);
    var page = (pageId && instance.model.pageById[pageId]) || instance.model.latestPage;
    if (page) {
      showPage(instance, page, { playing: false });
      var point = instance.model.positions["page:" + page.id];
      if (point) placeSpider(instance, point, "page:" + page.id);
      markCurrent(instance, "page:" + page.id);
    }
    updateHeader(instance);
    updateReplay(instance);
    updateStats(instance);
  }

  function clearReading(instance) {
    instance.root.classList.remove("is-reading");
    var old = instance.root.querySelector(".current-card");
    if (old) old.classList.remove("is-reading");
    var readingNodes = instance.root.querySelectorAll(".web-page.is-reading");
    for (var index = 0; index < readingNodes.length; index += 1) {
      readingNodes[index].classList.remove("is-reading");
    }
  }

  function renderCatch(instance, model, initial) {
    var list = instance.root.querySelector("[data-spider-catch]");
    var count = instance.root.querySelector("[data-catch-count]");
    count.textContent = model.findings.length + " funn";
    if (initial) {
      var first = model.findings.slice(-MAX_CATCH).reverse();
      list.innerHTML = first.length
        ? first.map(function (finding) { return catchHtml(finding, false); }).join("")
        : '<div class="catch-empty">Ingen funn ennå. Fangsten fylles når en side gir et sitat.</div>';
      instance.lastFindingId = model.findings.length ? model.findings[model.findings.length - 1].id : 0;
      return;
    }
    if (!model.findings.length) return;
    if (!list.querySelector(".catch-item")) {
      var last = model.findings.slice(-MAX_CATCH).reverse();
      list.innerHTML = last.map(function (finding) { return catchHtml(finding, true); }).join("");
      instance.lastFindingId = model.findings[model.findings.length - 1].id;
      return;
    }
    var fresh = model.findings.filter(function (finding) {
      return finding.id > (instance.lastFindingId || 0);
    }).sort(function (a, b) { return b.id - a.id; });
    if (!fresh.length) return;
    list.insertAdjacentHTML("afterbegin", fresh.slice(0, MAX_CATCH).map(function (finding) {
      return catchHtml(finding, true);
    }).join(""));
    instance.lastFindingId = model.findings[model.findings.length - 1].id;
    var items = list.querySelectorAll(".catch-item");
    for (var index = MAX_CATCH; index < items.length; index += 1) items[index].remove();
  }

  function render(instance, mission, initial) {
    if (!instance || !mission || instance.destroyed) return;
    var model = buildModel(mission);
    instance.model = model;
    instance.root.classList.toggle("is-live", model.active);
    instance.root.classList.toggle("is-done", !model.active);

    if (instance.signature !== model.signature) {
      var previous = instance.spiderPos;
      instance.map.innerHTML = graphHtml(model);
      instance.signature = model.signature;
      instance.spider = instance.map.querySelector(".spider");
      instance.thread = instance.map.querySelector(".spider-thread");
      var activePageId = instance.playback.pageId();
      if (instance.playback.active() && activePageId) {
        // The graph was rebuilt for a new page or status. Keep the mounted
        // spider on the page the playback is currently reading instead of
        // leaving it at the start node baked into the new SVG.
        var activeId = "page:" + activePageId;
        var activePoint = model.positions[activeId];
        if (activePoint) {
          placeSpider(instance, activePoint, activeId);
          markCurrent(instance, activeId);
        }
        if (instance.playback.phase() === "walk" && instance.spider) instance.spider.classList.add("is-walking");
        if (instance.playback.phase() === "read" && instance.spider) {
          var activeNode = instance.map.querySelector('[data-node-id="' + activeId + '"]');
          if (activeNode) activeNode.classList.add("is-reading");
        }
      } else if (previous && instance.spider) {
        instance.spider.style.transition = "none";
        instance.spider.style.transform = "translate(" + previous.x + "px," + previous.y + "px) scale(0.7)";
        void instance.spider.getBoundingClientRect();
        instance.spider.style.transition = "";
      }
    }

    var fresh = model.pages.filter(function (page) { return !instance.knownPages[page.id]; });
    fresh.forEach(function (page) { instance.knownPages[page.id] = true; });
    if (fresh.length) {
      if (instance.playback.active()) {
        instance.playback.append(fresh.map(function (page) { return page.id; }));
      } else {
        instance.playback.start(fresh.map(function (page) { return page.id; }), { initial: initial });
      }
    }

    var playbackPageId = instance.playback.pageId();
    var focusId = instance.playback.active() && playbackPageId
      ? "page:" + playbackPageId
      : model.target.id;
    markCurrent(instance, focusId);

    var currentPage = playbackPageId ? model.pageById[playbackPageId] : null;
    renderStats(instance.root.querySelector("[data-live-stats]"), model, mission, currentPage);
    updateHeader(instance);
    updateReplay(instance);
    renderCatch(instance, model, initial);
    instance.root.querySelector("[data-stage-empty]").hidden = model.steps.length > 0;

    if (!instance.playback.active()) {
      if (!model.pages.length) {
        renderWaiting(instance);
      } else {
        var page = currentPage || model.latestPage;
        showPage(instance, page, { playing: false });
      }
      // A redraw replaces the SVG, so the idle spider must be re-placed on the
      // node it belongs to (latest page, running step, or plan) instead of
      // falling back to the start node baked into the markup.
      var idleId = playbackPageId
        ? "page:" + playbackPageId
        : model.target.id;
      var idlePoint = model.positions[idleId];
      if (idlePoint) placeSpider(instance, idlePoint, idleId);
      markCurrent(instance, idleId);
    }
  }

  function mount(host, mission, helpers) {
    if (!host) return null;
    host.innerHTML = shell();
    var instance = {
      host: host,
      helpers: helpers || {},
      root: host.querySelector(".spider-live"),
      map: host.querySelector("[data-spider-map]"),
      spider: null,
      thread: null,
      signature: "",
      spiderPos: null,
      shownPageId: null,
      currentRenderKey: null,
      lastFindingId: 0,
      knownPages: {},
      playback: null,
      destroyed: false,
    };
    instance.playback = SpiderPlayback.create({
      hasPage: function (pageId) { return !!(instance.model && instance.model.pageById[pageId]); },
      reducedMotion: reducedMotion,
      onStart: function () { handleStart(instance); },
      onWalk: function (pageId) { handleWalk(instance, pageId); },
      onRead: function (pageId) { handleRead(instance, pageId); },
      onReadEnd: function () { handleReadEnd(instance); },
      onReducedPage: function (pageId) { handleReducedPage(instance, pageId); },
      onReset: function () { handleReset(instance); },
      onFinish: function (pageId) { handleFinish(instance, pageId); },
    });
    host.querySelector("[data-spider-replay]").addEventListener("click", function () {
      if (!instance.model.pages.length) return;
      instance.playback.replay(instance.model.pages.map(function (page) { return page.id; }));
      renderCatch(instance, instance.model, true);
    });
    render(instance, mission, true);
    return instance;
  }

  function update(instance, mission) {
    if (!instance || instance.destroyed) return;
    if (instance.host && !document.documentElement.contains(instance.host)) {
      destroy(instance);
      return;
    }
    render(instance, mission, false);
  }

  function destroy(instance) {
    if (!instance) return;
    instance.destroyed = true;
    if (instance.playback) instance.playback.destroy();
    if (instance.host) instance.host.innerHTML = "";
  }

  window.SpiderLive = { mount: mount, update: update, destroy: destroy };
})();
