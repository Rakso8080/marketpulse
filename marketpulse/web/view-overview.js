/* Overview view: market pulse, tracked markets, movers, signals and briefing summary. */
(function () {
  "use strict";

  var UI = window.MarketUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;
  var isNum = UI.isNum;

  // 24h change is only meaningful for a quote that was actually observed
  // recently. Older observations stay visible, but marked and excluded from
  // breadth and mover calculations.
  var STALE_MS = 36 * 60 * 60 * 1000;
  var sparkCache = {};
  var sparkPending = {};
  var marketPrefs = { filter: "all", sort: "move" };

  // ---------------------------------------------------------------- quotes
  function quoteTime(quote) {
    if (!quote) return NaN;
    var raw = quote.observed_at !== null && quote.observed_at !== undefined
      ? quote.observed_at
      : quote.fetched_at;
    if (typeof raw === "number") return raw > 1e11 ? raw : raw * 1000;
    var parsed = Date.parse(raw || "");
    return isFinite(parsed) ? parsed : NaN;
  }

  function quoteAgeMs(asset) {
    var time = quoteTime(asset && asset.quote);
    if (!isFinite(time)) return NaN;
    return Math.max(0, Date.now() - time);
  }

  function quoteState(asset) {
    var quote = asset && asset.quote;
    if (!quote || !isNum(quote.price)) return "missing";
    var age = quoteAgeMs(asset);
    if (!isFinite(age)) return "unknown";
    return age > STALE_MS ? "stale" : "fresh";
  }

  function quoteAgeShort(asset) {
    var age = quoteAgeMs(asset);
    if (!isFinite(age)) return "time unknown";
    var minutes = Math.round(age / 60000);
    if (minutes < 1) return "just now";
    if (minutes < 60) return minutes + "m ago";
    var hours = Math.round(age / 3600000);
    if (hours < 48) return hours + "h ago";
    return Math.round(age / 86400000) + "d ago";
  }

  function marketSummary(assets) {
    var quoted = assets.filter(function (asset) {
      return isNum((asset.quote || {}).price);
    });
    var fresh = quoted.filter(function (asset) {
      return quoteState(asset) === "fresh" && isNum((asset.quote || {}).change_pct);
    });
    var up = fresh.filter(function (asset) { return asset.quote.change_pct > 0; });
    var down = fresh.filter(function (asset) { return asset.quote.change_pct < 0; });
    var flat = fresh.filter(function (asset) { return asset.quote.change_pct === 0; });
    var avg = fresh.length
      ? fresh.reduce(function (sum, asset) { return sum + asset.quote.change_pct; }, 0) / fresh.length
      : null;
    var movers = fresh.filter(function (asset) { return Math.abs(asset.quote.change_pct) >= 3; });
    var ranked = fresh.slice().sort(function (a, b) {
      return Math.abs(b.quote.change_pct) - Math.abs(a.quote.change_pct);
    });
    var laggard = fresh.slice().sort(function (a, b) {
      return a.quote.change_pct - b.quote.change_pct;
    })[0] || null;
    return {
      assets: assets,
      quoted: quoted,
      fresh: fresh,
      up: up.length,
      down: down.length,
      flat: flat.length,
      stale: quoted.length - fresh.length,
      unquoted: assets.length - quoted.length,
      avg: avg,
      movers: movers,
      leader: ranked[0] || null,
      laggard: laggard,
    };
  }

  function pulseHeadline(summary) {
    if (!summary.fresh.length) return "Waiting for a fresh quote";
    if (summary.up === summary.down) return "Breadth is split down the middle";
    if (summary.up > summary.down) {
      return summary.avg > 0 ? "Risk appetite is leaning positive" : "Advances are narrow";
    }
    return summary.avg < 0 ? "Sellers have the edge" : "Declines are shallow";
  }

  function breadthSegment(kind, count, total) {
    if (!count || !total) return "";
    var width = (count / total) * 100;
    return '<i class="breadth-seg ' + kind + '" style="width:' + width.toFixed(2) + '%"></i>';
  }

  function pulsePanel(summary, health) {
    var freshness = health.freshness || {};
    var counts = (health.database || {}).counts || {};
    var syncAt = freshness.latest_quote_fetched_at || freshness.latest_news_fetched_at;
    var scanAt = freshness.last_scan_at;
    var scanAge = scanAt ? Date.parse(scanAt) : NaN;
    var scanOld = isFinite(scanAge) && (Date.now() - scanAge > 24 * 60 * 60 * 1000);
    var leader = summary.leader;
    var laggard = summary.laggard;
    var tone = summary.avg > 0.25 ? "up" : summary.avg < -0.25 ? "down" : "flat";
    var copy = summary.fresh.length
      ? '<strong>' + summary.up + '</strong> advancing, <strong>' + summary.down + '</strong> declining' +
        (summary.flat ? ' and <strong>' + summary.flat + '</strong> flat' : "") +
        " across " + summary.fresh.length + " fresh 24h quotes. Average move " +
        '<strong class="' + UI.dirClass(summary.avg) + '">' + esc(UI.pct(summary.avg)) + "</strong>." +
        (summary.stale ? " " + summary.stale + " stale quote" + (summary.stale === 1 ? " is" : "s are") + " excluded." : "")
      : "No quote has been observed inside the freshness window yet. Run a sync to populate the board.";

    return '<section class="panel pulse-panel">' +
      '<div class="pulse-main">' +
        '<div class="pulse-eyebrow"><span class="pulse-pip ' + tone + '"></span>Market pulse · 24h</div>' +
        '<h2 class="pulse-title">' + esc(pulseHeadline(summary)) + ".</h2>" +
        '<p class="pulse-copy">' + copy + "</p>" +
        '<div class="breadth-track" role="img" aria-label="' +
          summary.up + " advancing, " + summary.down + " declining, " + summary.flat + ' flat">' +
          breadthSegment("up", summary.up, summary.fresh.length) +
          breadthSegment("flat", summary.flat, summary.fresh.length) +
          breadthSegment("down", summary.down, summary.fresh.length) +
        "</div>" +
        '<div class="breadth-legend">' +
          '<span><i class="lg-up"></i><strong>' + summary.up + "</strong> up</span>" +
          '<span><i class="lg-flat"></i><strong>' + summary.flat + "</strong> flat</span>" +
          '<span><i class="lg-down"></i><strong>' + summary.down + "</strong> down</span>" +
          (leader ? '<span class="breadth-leader">Top mover <strong>' + esc(leader.symbol) + "</strong> " +
            '<span class="' + UI.dirClass(leader.quote.change_pct) + '">' + esc(UI.pct(leader.quote.change_pct)) + "</span></span>" : "") +
          (laggard && laggard !== leader ? '<span class="breadth-leader">Laggard <strong>' + esc(laggard.symbol) + "</strong> " +
            '<span class="' + UI.dirClass(laggard.quote.change_pct) + '">' + esc(UI.pct(laggard.quote.change_pct)) + "</span></span>" : "") +
        "</div>" +
        '<div class="pulse-foot">' +
          "<span>Quote sync <strong>" + esc(UI.timeAgo(syncAt)) + "</strong></span>" +
          '<span class="' + (scanOld ? "warn-text" : "") + '">Scanner <strong>' + esc(UI.timeAgo(scanAt)) + "</strong></span>" +
          "<span>" + esc(UI.compact(counts.price_bars || 0)) + " bars · " + esc(counts.news_items || 0) + " headlines</span>" +
          (summary.movers.length ? "<span>" + summary.movers.length + " moved ±3% or more</span>" : "") +
        "</div>" +
      "</div>" +
      '<div class="pulse-side">' +
        '<div class="pulse-kpi"><span>Assets priced</span><strong>' + summary.quoted.length +
          '<em>/' + summary.assets.length + "</em></strong><small>" + summary.unquoted + " without a quote</small></div>" +
        '<div class="pulse-kpi"><span>Fresh quotes</span><strong>' + summary.fresh.length +
          '<em>/' + summary.quoted.length + "</em></strong><small>" + summary.stale + " stale or un-stamped</small></div>" +
        '<div class="pulse-kpi"><span>Breadth</span><strong class="' + tone + '">' + summary.up +
          '<em>up · ' + summary.down + " down</em></strong><small>" + (summary.avg === null ? "no fresh data" : "average " + UI.pct(summary.avg)) + "</small></div>" +
        '<div class="pulse-kpi"><span>Top mover</span><strong class="' + (leader ? UI.dirClass(leader.quote.change_pct) : "") + '">' +
          (leader ? esc(leader.symbol) : "—") + "<em>" + (leader ? esc(UI.pct(leader.quote.change_pct)) : "no data") + "</em></strong>" +
          '<small>' + (leader ? esc(leader.name) : "waiting for quotes") + "</small></div>" +
      "</div>" +
    "</section>";
  }

  // ---------------------------------------------------------------- market cards
  function sparkline(values, muted) {
    if (!values || values.length < 2) return "";
    var min = Math.min.apply(null, values);
    var max = Math.max.apply(null, values);
    var span = max - min || 1;
    var w = 100, h = 34, pad = 2;
    var step = (w - pad * 2) / (values.length - 1);
    var points = values.map(function (value, index) {
      return [pad + index * step, pad + (h - pad * 2) * (1 - (value - min) / span)];
    });
    // Smooth the polyline the way the landing page's sparklines are drawn:
    // control points sit on the midpoint of each segment.
    var line = "M" + points[0][0].toFixed(2) + " " + points[0][1].toFixed(2);
    for (var i = 1; i < points.length; i++) {
      var prev = points[i - 1];
      var mid = (prev[0] + points[i][0]) / 2;
      line += " C" + mid.toFixed(2) + " " + prev[1].toFixed(2) +
        " " + mid.toFixed(2) + " " + points[i][1].toFixed(2) +
        " " + points[i][0].toFixed(2) + " " + points[i][1].toFixed(2);
    }
    var area = line + " L" + (w - pad).toFixed(2) + " " + (h - pad) + " L" + pad + " " + (h - pad) + " Z";
    var lineColor = muted ? "#c3c3be" : "#b5b5b0";
    var dotColor = "#77777c";
    var gid = "sg" + Math.random().toString(36).slice(2, 8);
    var tip = points[points.length - 1];
    return '<svg class="spark" viewBox="0 0 100 34" preserveAspectRatio="none" aria-hidden="true">' +
      '<defs><linearGradient id="' + gid + '" x1="0" y1="0" x2="0" y2="1">' +
        '<stop offset="0%" stop-color="' + lineColor + '" stop-opacity="0.18"/>' +
        '<stop offset="100%" stop-color="' + lineColor + '" stop-opacity="0"/>' +
      "</linearGradient></defs>" +
      '<path d="' + area + '" fill="url(#' + gid + ')"/>' +
      '<path class="spark-line" d="' + line + '" fill="none" stroke="' + lineColor + '" stroke-width="1.5" vector-effect="non-scaling-stroke" stroke-linejoin="round" stroke-linecap="round"/>' +
      '<circle class="spark-dot" cx="' + tip[0].toFixed(2) + '" cy="' + tip[1].toFixed(2) + '" r="1.9" fill="' + dotColor + '"/>' +
    "</svg>";
  }

  function marketCard(asset) {
    var quote = asset.quote || {};
    var state = quoteState(asset);
    var stateClass = state === "stale" || state === "unknown" ? " is-stale" : state === "missing" ? " is-missing" : "";
    var change = quote.change_pct;
    var priced = isNum(quote.price);
    var tone = state === "fresh" ? UI.dirClass(change) : "flat";
    var flag = state === "stale"
      ? '<span class="quote-flag stale">stale</span>'
      : state === "unknown"
        ? '<span class="quote-flag unknown">time unknown</span>'
        : "";
    var footLeft = "";
    if (priced) {
      if (isNum(quote.market_cap)) footLeft = "cap " + UI.money(quote.market_cap);
      else if (isNum(quote.volume)) footLeft = "vol " + UI.money(quote.volume);
      else footLeft = quote.source || "stored quote";
    } else {
      footLeft = "sync to collect a quote";
    }
    return '<a class="market-card' + stateClass + '" href="#/asset/' + encodeURIComponent(asset.symbol) + '" data-card="' + esc(asset.symbol) + '">' +
      '<div class="mc-top"><div><div class="mc-sym">' + esc(asset.symbol) +
        '<span class="kind-tag">' + esc(asset.kind) + "</span></div>" +
        '<div class="mc-name">' + esc(asset.name) + "</div></div>" + flag + "</div>" +
      '<div class="mc-price">' + esc(priced ? UI.money(quote.price) : "\u2014") + "</div>" +
      '<div class="mc-chg ' + tone + '">' + (state === "fresh" ? UI.arrow(change) : "\u2192") + " " +
        esc(isNum(change) ? UI.pct(change) : "\u2014") + ' <span class="mc-window">24h</span></div>' +
      (priced
        ? '<div class="mc-chart"><div data-spark="' + esc(asset.symbol) + '"></div><span class="mc-chart-label">40d</span></div>'
        : '<div class="mc-nospark">no price history</div>') +
      '<div class="mc-foot"><span>' + esc(footLeft) + "</span><span" +
        (state === "stale" || state === "unknown" ? ' class="quote-stale"' : "") + ">" +
        esc(priced ? quoteAgeShort(asset) : "no quote") + "</span></div>" +
    "</a>";
  }

  function loadSparklines(grid, assets) {
    assets.slice(0, 24).forEach(function (asset) {
      if (!isNum((asset.quote || {}).price)) return;
      var cached = sparkCache[asset.symbol];
      if (cached) {
        var cachedNode = grid.querySelector('[data-spark="' + asset.symbol + '"]');
        if (cachedNode) cachedNode.innerHTML = sparkline(cached, quoteState(asset) !== "fresh");
        return;
      }
      if (sparkPending[asset.symbol]) return;
      sparkPending[asset.symbol] = api("/api/assets/" + encodeURIComponent(asset.symbol) + "/prices?limit=40")
        .then(function (data) {
          var values = (data.bars || []).map(function (bar) { return bar.close; }).filter(isNum);
          sparkCache[asset.symbol] = values;
          var node = grid.querySelector('[data-spark="' + asset.symbol + '"]');
          if (node) node.innerHTML = sparkline(values, quoteState(asset) !== "fresh");
        })
        .catch(function () { sparkCache[asset.symbol] = []; })
        .then(function () { delete sparkPending[asset.symbol]; });
    });
  }

  function marketSort(list, mode) {
    return list.slice().sort(function (a, b) {
      if (mode === "symbol") return a.symbol.localeCompare(b.symbol);
      if (mode === "cap") {
        var capA = isNum((a.quote || {}).market_cap) ? a.quote.market_cap : -1;
        var capB = isNum((b.quote || {}).market_cap) ? b.quote.market_cap : -1;
        return capB - capA || a.symbol.localeCompare(b.symbol);
      }
      // Fresh first, then strongly moving first. A stale 8% move should never
      // outrank a current quote.
      var freshA = quoteState(a) === "fresh" ? 1 : 0;
      var freshB = quoteState(b) === "fresh" ? 1 : 0;
      if (freshA !== freshB) return freshB - freshA;
      var moveA = isNum((a.quote || {}).change_pct) ? Math.abs(a.quote.change_pct) : -1;
      var moveB = isNum((b.quote || {}).change_pct) ? Math.abs(b.quote.change_pct) : -1;
      return moveB - moveA || a.symbol.localeCompare(b.symbol);
    });
  }

  function marketToolbar(assets) {
    var counts = { all: assets.length, crypto: 0, stock: 0, etf: 0 };
    assets.forEach(function (asset) {
      if (counts[asset.kind] !== undefined) counts[asset.kind] += 1;
    });
    var filters = [
      ["all", "All"],
      ["crypto", "Crypto"],
      ["stock", "Stocks"],
      ["etf", "ETFs"],
    ];
    var chips = filters.map(function (pair) {
      return '<button type="button" class="chip' + (marketPrefs.filter === pair[0] ? " active" : "") +
        '" data-market-filter="' + pair[0] + '" aria-pressed="' + (marketPrefs.filter === pair[0]) + '">' +
        pair[1] + ' <span class="chip-count">' + counts[pair[0]] + "</span></button>";
    }).join("");
    return '<div class="market-toolbar" id="market-toolbar">' +
      '<div class="chips market-chips" role="group" aria-label="Filter markets">' + chips + "</div>" +
      '<label class="market-sort"><span>Sort</span><select data-market-sort aria-label="Sort markets">' +
        '<option value="move"' + (marketPrefs.sort === "move" ? " selected" : "") + '>Largest move</option>' +
        '<option value="cap"' + (marketPrefs.sort === "cap" ? " selected" : "") + '>Market cap</option>' +
        '<option value="symbol"' + (marketPrefs.sort === "symbol" ? " selected" : "") + '>Symbol A–Z</option>' +
      "</select></label>" +
    "</div>";
  }

  function mountMarkets(host, assets) {
    var grid = host.querySelector("#market-grid");
    var toolbar = host.querySelector("#market-toolbar");
    if (!grid || !toolbar) return;

    function visibleAssets() {
      return assets.filter(function (asset) {
        return marketPrefs.filter === "all" || asset.kind === marketPrefs.filter;
      });
    }

    function paint() {
      var list = marketSort(visibleAssets(), marketPrefs.sort);
      grid.innerHTML = list.length
        ? list.map(marketCard).join("")
        : UI.placeholder("No assets in this filter", "Try another asset class or run a sync to collect more.");
      Array.prototype.forEach.call(toolbar.querySelectorAll("[data-market-filter]"), function (button) {
        var active = button.getAttribute("data-market-filter") === marketPrefs.filter;
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", String(active));
      });
      loadSparklines(grid, list);
    }

    Array.prototype.forEach.call(toolbar.querySelectorAll("[data-market-filter]"), function (button) {
      button.addEventListener("click", function () {
        marketPrefs.filter = button.getAttribute("data-market-filter");
        paint();
      });
    });
    var select = toolbar.querySelector("[data-market-sort]");
    if (select) {
      select.addEventListener("change", function () {
        marketPrefs.sort = select.value;
        paint();
      });
    }
    paint();
  }

  function marketSection(summary) {
    return '<section class="panel market-panel">' +
      '<div class="panel-head"><div><h2>Markets</h2><p class="panel-sub">' +
        summary.quoted.length + " quoted · " + summary.assets.length + " tracked · stale quotes are marked" +
      "</p></div><a class=\"panel-link\" href=\"#/signals\">scanner \u2192</a></div>" +
      '<div class="panel-body">' + marketToolbar(summary.assets) +
        '<div id="market-grid" class="market-grid"></div>' +
      "</div></section>";
  }

  // ---------------------------------------------------------------- movers
  function moversPanel(summary) {
    var list = summary.fresh.slice().sort(function (a, b) {
      return Math.abs(b.quote.change_pct) - Math.abs(a.quote.change_pct);
    }).slice(0, 6);
    var max = list.reduce(function (value, asset) {
      return Math.max(value, Math.abs(asset.quote.change_pct));
    }, 0) || 1;
    var rows = list.map(function (asset) {
      var change = asset.quote.change_pct;
      var tone = UI.dirClass(change);
      return '<a class="mover-row" href="#/asset/' + encodeURIComponent(asset.symbol) + '">' +
        '<span class="mover-id"><strong>' + esc(asset.symbol) + "</strong><small>" + esc(asset.name) + "</small></span>" +
        '<span class="mover-price">' + esc(UI.money(asset.quote.price)) + "</span>" +
        '<span class="mover-pct ' + tone + '">' + UI.arrow(change) + " " + esc(UI.pct(change)) + "</span>" +
        '<span class="mover-bar"><i class="' + tone + '" style="width:' +
          Math.max(8, Math.abs(change) / max * 100).toFixed(1) + '%"></i></span>' +
      "</a>";
    }).join("");
    return '<section class="panel">' +
      '<div class="panel-head"><div><h2>Top movers</h2><p class="panel-sub">Fresh quotes · 24h</p></div>' +
        '<span class="hint">' + summary.fresh.length + " fresh</span></div>" +
      '<div class="panel-body tight mover-list">' +
        (rows || UI.placeholder("No fresh movers", "Run a sync to refresh stored quotes.", '<button class="btn" data-action="sync">Sync data</button>')) +
      "</div></section>";
  }

  // ---------------------------------------------------------------- news
  function newsMix(news) {
    var mix = { positive: 0, neutral: 0, negative: 0 };
    news.forEach(function (item) {
      var label = (item.sentiment || {}).label;
      if (mix[label] !== undefined) mix[label] += 1;
      else mix.neutral += 1;
    });
    return '<div class="news-mix" aria-label="Headline sentiment mix">' +
      '<span class="mix up">+ ' + mix.positive + "</span>" +
      '<span class="mix flat">' + mix.neutral + " neutral</span>" +
      '<span class="mix down">\u2212 ' + mix.negative + "</span>" +
    "</div>";
  }

  function newsLead(item) {
    if (!item) return "";
    var sentiment = item.sentiment || {};
    var url = UI.safeUrl(item.url);
    var title = url
      ? '<a class="news-lead-title" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + esc(item.title) + "</a>"
      : '<span class="news-lead-title">' + esc(item.title) + "</span>";
    return '<article class="news-lead">' +
      '<div class="news-lead-kicker"><span class="sent-dot ' + esc(sentiment.label || "neutral") + '"></span>' +
        esc(item.source || "source") + " · " + esc(UI.timeAgo(item.published_at || item.fetched_at)) +
        (sentiment.label ? " · " + esc(sentiment.label) : "") + "</div>" +
      title +
      (item.summary ? '<p class="news-lead-summary">' + esc(item.summary) + "</p>" : "") +
    "</article>";
  }

  function newsPanel(news) {
    var visible = news.slice(0, 10);
    var rows = visible.slice(1, 9).map(UI.newsRow).join("");
    return '<section class="panel news-panel">' +
      '<div class="panel-head"><div><h2>Latest headlines</h2><p class="panel-sub">Stored public feeds · lexicon sentiment</p></div>' +
        newsMix(news) + '<a class="panel-link" href="#/news">all news \u2192</a></div>' +
      '<div class="panel-body tight">' +
        (visible.length
          ? newsLead(visible[0]) + (rows ? '<div class="news-grid">' + rows + "</div>" : "")
          : UI.placeholder("No headlines stored", "Run a sync to collect the configured RSS feeds.")) +
      "</div></section>";
  }

  // ---------------------------------------------------------------- right rail
  function overviewBriefing(automation) {
    var latest = automation.latest_briefing;
    var enabled = !!automation.enabled;
    var days = Math.max(1, Math.round((automation.interval_minutes || 1440) / 1440));
    var stateChip = '<span class="status-chip ' + (enabled ? "ok" : "degraded") + '">' +
      (enabled ? "p\u00e5 \u00b7 hver " + (days === 1 ? "dag" : days + ". dag") : "av") + "</span>";
    var body;
    if (latest) {
      var lines = (latest.summary || []).slice(0, 3);
      body = '<div class="brief-overview-top">' + stateChip + UI.statusChip(latest.status) +
          '<span class="muted small">' + esc(UI.dateTime(latest.generated_at || latest.started_at)) + " \u00b7 " +
          esc((latest.sources || []).length) + " kilder</span></div>" +
        (latest.symbols && latest.symbols.length
          ? '<div class="brief-symbols">' + latest.symbols.map(function (symbol) { return '<span class="chip">' + esc(symbol) + "</span>"; }).join("") + "</div>"
          : "") +
        (lines.length ? '<ul class="brief-lines">' + lines.map(function (line) { return "<li>" + esc(line) + "</li>"; }).join("") + "</ul>" : "") +
        '<p class="muted small brief-next">Neste kj\u00f8ring: ' + esc(UI.dateTime(automation.next_run_at)) + "</p>";
    } else {
      body = '<div class="brief-overview-top">' + stateChip + "</div>" +
        UI.placeholder(
          "Ingen briefing enn\u00e5",
          enabled ? "F\u00f8rste kj\u00f8ring starter straks, lokalt." : "Sl\u00e5 p\u00e5 automatikken for en daglig oppsummering av watchlisten.",
          '<button class="btn btn-accent" data-action="automation-run">Lag briefing n\u00e5</button>'
        );
    }
    return '<section class="panel">' +
      '<div class="panel-head"><div><h2>Daglig briefing</h2><p class="panel-sub">Watchlist research</p></div>' +
        '<a class="panel-link" href="#/briefing">\u00e5pne \u2192</a></div>' +
      '<div class="panel-body">' + body + "</div></section>";
  }

  function overviewSniper(trading) {
    if (!trading || !trading.mode) return "";
    var paper = trading.paper || {};
    var gate = trading.gate || {};
    var open = (trading.positions || []).length;
    var tone = trading.armed ? "warn" : gate.passed ? "ok" : "degraded";
    return '<section class="panel">' +
      '<div class="panel-head"><div><h2>Sniper</h2><p class="panel-sub">Paper execution desk</p></div>' +
        '<a class="panel-link" href="/sniper">open desk \u2192</a></div>' +
      '<div class="panel-body">' +
        '<div class="brief-overview-top"><span class="status-chip ' + tone + '">' + esc(trading.mode) + (trading.armed ? " \u00b7 armed" : "") + "</span>" +
          '<span class="muted small">paper ' + esc(isNum(paper.equity) ? UI.money(paper.equity) : "\u2014") + " \u00b7 " + esc(open) + " open</span></div>" +
        '<p class="muted small" style="margin:8px 0 2px">Live gate: <b>' + (gate.passed ? "passed" : "not passed") + "</b>" +
          (gate.passed ? "" : " \u2014 " + esc(gate.reason || "run a backtest")) + "</p>" +
        '<p class="muted small">Next scan ' + esc(UI.timeUntil(trading.next_scan_at)) + " \u00b7 " +
          esc((trading.readiness || []).length) + " live blocker(s)</p>" +
      "</div></section>";
  }

  function overviewSignals(signals, health) {
    var scanAt = (health.freshness || {}).last_scan_at;
    return '<section class="panel">' +
      '<div class="panel-head"><div><h2>Scanner signals</h2><p class="panel-sub">Last 7 days · deterministic rules</p></div>' +
        '<a class="panel-link" href="#/signals">all \u2192</a></div>' +
      '<div class="panel-body tight">' +
        (signals.length
          ? signals.map(signalRow).join("")
          : UI.placeholder(
              "No signals in the last 7 days",
              "Last scan " + UI.timeAgo(scanAt) + ". Run the scanner over stored bars and headlines.",
              '<button class="btn" data-action="scan">Run scan</button>'
            )) +
      "</div></section>";
  }

  function overviewProviders(health) {
    var providers = health.providers || [];
    var available = providers.filter(function (provider) { return provider.available; }).length;
    return '<section class="panel">' +
      '<div class="panel-head"><div><h2>Data sources</h2><p class="panel-sub">' + available + " / " + providers.length + ' available</p></div>' +
        '<a class="panel-link" href="#/providers">details \u2192</a></div>' +
      '<div class="panel-body source-list">' +
        providers.map(function (provider) {
          return '<div class="source-row" title="' + esc(provider.reason || (provider.available ? "available" : "unavailable")) + '">' +
            '<span class="dot ' + (provider.available ? "ok" : "warn") + '"></span>' +
            '<span class="source-name">' + esc(provider.slug) + "</span>" +
            '<span class="status-chip ' + (provider.available ? "ok" : "degraded") + '">' +
              (provider.available ? "available" : "off") + "</span></div>";
        }).join("") +
      "</div></section>";
  }

  function overviewLocalAi(health) {
    var ollama = health.ollama || {};
    return '<section class="panel">' +
      '<div class="panel-head"><div><h2>Local AI</h2><p class="panel-sub">Interpretation only</p></div>' +
        '<span class="status-chip ' + (ollama.available ? "ok" : "degraded") + '">' +
          (ollama.available ? "ready" : "off") + "</span></div>" +
      '<div class="panel-body">' +
        (ollama.available
          ? '<div class="brief-overview-top"><span class="dot ok"></span><strong class="mono small">' +
              esc(ollama.model || "local model") + "</strong></div>" +
            '<p class="muted small" style="margin-top:7px">Answers are labelled and kept separate from stored facts.</p>'
          : '<p class="small muted">Ollama: ' + esc(ollama.reason || "not available") +
            ". Technical facts are still computed and stored; the interpretation block stays empty rather than being invented.</p>") +
      "</div></section>";
  }

  function signalRow(signal) {
    var facts = signal.facts || [];
    var factLine = facts.slice(0, 2).map(function (fact) {
      return fact.label + ": " + (isNum(fact.value) ? UI.num(fact.value, 2) : String(fact.value)) + (fact.unit ? " " + fact.unit : "");
    }).join(" \u00b7 ");
    return '<a class="signal" href="#/asset/' + encodeURIComponent(signal.symbol) + '">' +
      '<div><div class="signal-sym">' + esc(signal.symbol) + "</div>" +
        '<div class="signal-type">' + esc(signal.kind) + "</div></div>" +
      '<div><div class="signal-head">' + esc(signal.headline) + "</div>" +
        '<div class="signal-meta"><span>' + esc(String(signal.signal_type).replace(/_/g, " ")) + "</span>" +
        "<span>" + esc(UI.timeAgo(signal.created_at)) + "</span>" +
        (factLine ? "<span>" + esc(factLine) + "</span>" : "") +
        "</div></div>" +
      '<div class="score"><span class="sev ' + esc(signal.severity) + '">' + esc(signal.severity) + "</span></div>" +
    "</a>";
  }

  // ---------------------------------------------------------------- view
  function create(host, shell) {
    function render() {
      return Promise.all([
        shell.loadHealth(),
        shell.loadAssets(),
        api("/api/opportunities?limit=40"),
        api("/api/news?limit=10"),
        api("/api/automation").catch(function () { return {}; }),
        api("/api/trading/status").catch(function () { return null; }),
      ]).then(function (results) {
        var health = results[0] || {};
        var assets = results[1] || [];
        var allSignals = results[2].signals || [];
        var signals = UI.dedupeSignals(allSignals).slice(0, 8);
        var news = results[3].news || [];
        var automation = results[4] || {};
        var summary = marketSummary(assets);

        host.innerHTML =
          pulsePanel(summary, health) +
          '<div class="layout overview-layout">' +
            '<div class="col">' +
              marketSection(summary) +
              newsPanel(news) +
            "</div>" +
            '<div class="col">' +
              moversPanel(summary) +
              overviewSignals(signals, health) +
              overviewBriefing(automation) +
              overviewSniper(results[5]) +
              overviewProviders(health) +
              overviewLocalAi(health) +
            "</div>" +
          "</div>" +
          '<div class="disclaimer-box"><span class="ico">' + UI.svgIcon("info") + "</span><span>" +
            esc(health.disclaimer || "Research output only, not investment advice.") + "</span></div>";

        mountMarkets(host, assets);
      });
    }

    return { render: render };
  }

  window.OverviewView = { create: create };
})();
