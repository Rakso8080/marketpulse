/* Asset view: quote, chart, technical facts, analysis and filings. */
(function () {
  "use strict";

  var UI = window.MarketUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;
  var isNum = UI.isNum;
  var num = UI.num;
  var money = UI.money;
  var compact = UI.compact;
  var pct = UI.pct;
  var dirClass = UI.dirClass;
  var arrow = UI.arrow;
  var timeAgo = UI.timeAgo;
  var shortDate = UI.shortDate;
  var safeUrl = UI.safeUrl;
  var sourceLabel = UI.sourceLabel;
  var svgIcon = UI.svgIcon;
  var placeholder = UI.placeholder;
  var newsRow = UI.newsRow;

  function drawChart(bars, page) {
    var host = page.querySelector("#chart-host");
    if (!host) return;
    if (!bars || bars.length < 2) {
      host.innerHTML = placeholder("Not enough history", "Sync data to store daily bars for this asset.");
      return;
    }
    var W = 1000, H = 380;
    var cssW = Math.max(280, host.clientWidth - 16);
    var unit = W / cssW;
    var padL = 6, padR = Math.max(78, 70 * unit), padT = Math.max(12, 12 * unit), padB = Math.max(22, 14 * unit), volH = 52, volGap = 12;
    var priceFont = 10 * unit, axisFont = 9.5 * unit, volFont = 9 * unit;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB - volH - volGap;
    var volTop = padT + plotH + volGap;

    var highs = bars.map(function (b) { return isNum(b.high) ? b.high : b.close; });
    var lows = bars.map(function (b) { return isNum(b.low) ? b.low : b.close; });
    var maxP = Math.max.apply(null, highs);
    var minP = Math.min.apply(null, lows);
    var padding = (maxP - minP) * 0.08 || Math.abs(maxP) * 0.02 || 1;
    maxP += padding;
    minP -= padding;
    var spanP = maxP - minP || 1;

    var vols = bars.map(function (b) { return isNum(b.volume) ? b.volume : 0; });
    var maxV = Math.max.apply(null, vols) || 1;

    var step = plotW / bars.length;
    var bodyW = Math.max(1.2, Math.min(9, step * 0.62));

    function x(i) { return padL + step * (i + 0.5); }
    function y(price) { return padT + plotH * (1 - (price - minP) / spanP); }

    var parts = [];
    // grid + price axis
    for (var g = 0; g <= 4; g++) {
      var gy = padT + (plotH * g) / 4;
      var price = maxP - (spanP * g) / 4;
      parts.push('<line x1="' + padL + '" y1="' + gy.toFixed(1) + '" x2="' + (padL + plotW) + '" y2="' + gy.toFixed(1) + '" stroke="#e8e8e4" stroke-width="1"/>');
      parts.push('<text x="' + (padL + plotW + 8) + '" y="' + (gy + 3.5).toFixed(1) + '" fill="#717176" font-size="' + priceFont.toFixed(1) + '" font-family="Inter Tight, Inter, sans-serif">' + esc(money(price)) + "</text>");
    }

    // volume grid baseline
    parts.push('<line x1="' + padL + '" y1="' + (volTop + volH) + '" x2="' + (padL + plotW) + '" y2="' + (volTop + volH) + '" stroke="#e8e8e4" stroke-width="1"/>');
    parts.push('<text x="' + (padL + plotW + 8) + '" y="' + (volTop + 10) + '" fill="#717176" font-size="' + volFont.toFixed(1) + '" font-family="Inter Tight, Inter, sans-serif">vol</text>');

    // Some free sources (CoinGecko) only publish a daily close, which makes
    // every candle a hairline. Detect that and draw an honest close line instead.
    var closeOnly = bars.filter(function (b) {
      return !isNum(b.open) || Math.abs(b.open - b.close) < Math.max(1e-9, Math.abs(b.close) * 1e-9);
    }).length > bars.length * 0.8;

    if (closeOnly) {
      var gid = "cg" + Math.random().toString(36).slice(2, 8);
      var rising = bars[bars.length - 1].close >= bars[0].close;
      var tint = rising ? "#3f8f63" : "#bd6a5c";
      var pointPath = bars.map(function (b, i) {
        return (i ? "L" : "M") + x(i).toFixed(2) + " " + y(b.close).toFixed(2);
      }).join(" ");
      var baseline = padT + plotH;
      parts.push('<defs><linearGradient id="' + gid + '" x1="0" y1="0" x2="0" y2="1">' +
        '<stop offset="0%" stop-color="' + tint + '" stop-opacity="0.24"/>' +
        '<stop offset="100%" stop-color="' + tint + '" stop-opacity="0"/></linearGradient></defs>');
      parts.push('<path d="' + pointPath + " L" + x(bars.length - 1).toFixed(2) + " " + baseline + " L" + x(0).toFixed(2) + " " + baseline + ' Z" fill="url(#' + gid + ')"/>');
      parts.push('<path d="' + pointPath + '" fill="none" stroke="' + tint + '" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>');
    }

    // volume, and candles when the source actually provides OHLC
    bars.forEach(function (b, i) {
      var open = isNum(b.open) ? b.open : b.close;
      var up = b.close >= open;
      var color = up ? "#3f8f63" : "#bd6a5c";
      var cx = x(i);
      if (!closeOnly) {
        var high = isNum(b.high) ? b.high : Math.max(open, b.close);
        var low = isNum(b.low) ? b.low : Math.min(open, b.close);
        var yOpen = y(open), yClose = y(b.close), yHigh = y(high), yLow = y(low);
        parts.push('<line x1="' + cx.toFixed(2) + '" y1="' + yHigh.toFixed(2) + '" x2="' + cx.toFixed(2) + '" y2="' + yLow.toFixed(2) + '" stroke="' + color + '" stroke-width="1"/>');
        var top = Math.min(yOpen, yClose);
        var bh = Math.max(1, Math.abs(yClose - yOpen));
        parts.push('<rect x="' + (cx - bodyW / 2).toFixed(2) + '" y="' + top.toFixed(2) + '" width="' + bodyW.toFixed(2) + '" height="' + bh.toFixed(2) + '" fill="' + color + '" opacity="' + (up ? "0.85" : "0.9") + '"/>');
      }
      if (vols[i] > 0) {
        var vh = Math.max(0.6, (vols[i] / maxV) * volH);
        parts.push('<rect x="' + (cx - bodyW / 2).toFixed(2) + '" y="' + (volTop + volH - vh).toFixed(2) + '" width="' + bodyW.toFixed(2) + '" height="' + vh.toFixed(2) + '" fill="' + color + '" opacity="0.28"/>');
      }
    });

    // SMA20 overlay
    var smaPoints = [];
    for (var i = 0; i < bars.length; i++) {
      if (i < 19) continue;
      var sum = 0;
      for (var j = i - 19; j <= i; j++) sum += bars[j].close;
      smaPoints.push([x(i), y(sum / 20)]);
    }
    if (smaPoints.length > 1) {
      parts.push('<path d="' + smaPoints.map(function (p, k) { return (k ? "L" : "M") + p[0].toFixed(2) + " " + p[1].toFixed(2); }).join(" ") +
        '" fill="none" stroke="#0b0b0c" stroke-width="1.3" opacity="0.75" vector-effect="non-scaling-stroke"/>');
    }

    // x axis labels
    var ticks = Math.min(cssW < 480 ? 3 : 6, bars.length);
    for (var t = 0; t < ticks; t++) {
      var idx = Math.round((bars.length - 1) * (t / (ticks - 1 || 1)));
      var label = shortDate(bars[idx].t);
      var anchor = t === 0 ? "start" : t === ticks - 1 ? "end" : "middle";
      parts.push('<text x="' + x(idx).toFixed(1) + '" y="' + (H - 6) + '" fill="#717176" font-size="' + axisFont.toFixed(1) + '" text-anchor="' + anchor + '" font-family="ui-monospace, monospace">' + esc(label) + "</text>");
    }

    parts.push('<line id="crosshair" x1="0" y1="' + padT + '" x2="0" y2="' + (volTop + volH) + '" stroke="#a8a8a3" stroke-width="1" stroke-dasharray="3 3" opacity="0"/>');
    parts.push('<rect id="chart-hit" x="' + padL + '" y="' + padT + '" width="' + plotW + '" height="' + (plotH + volGap + volH) + '" fill="transparent"/>');

    host.innerHTML =
      '<div class="chart-tip" id="chart-tip"></div>' +
      '<svg id="chart" viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Daily price chart">' + parts.join("") + "</svg>";

    var mode = page.querySelector("#chart-mode");
    if (mode) {
      mode.textContent = closeOnly ? "Daily close" : "Daily candles";
      mode.title = closeOnly
        ? "This source publishes a daily close only (open equals close), so a close line is shown instead of misleading hairline candles."
        : "OHLC daily candles computed from stored bars.";
    }

    var svg = page.querySelector("#chart");
    var tip = page.querySelector("#chart-tip");
    var cross = page.querySelector("#crosshair");
    var hit = page.querySelector("#chart-hit");

    hit.addEventListener("mousemove", function (event) {
      var rect = svg.getBoundingClientRect();
      var scale = W / rect.width;
      var mouseX = (event.clientX - rect.left) * scale;
      var idx = Math.max(0, Math.min(bars.length - 1, Math.floor((mouseX - padL) / step)));
      var bar = bars[idx];
      cross.setAttribute("x1", x(idx));
      cross.setAttribute("x2", x(idx));
      cross.setAttribute("opacity", "0.6");
      tip.style.display = "block";
      tip.innerHTML =
        '<div class="t-date">' + esc(new Date(bar.t).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" })) + "</div>" +
        '<div class="t-row"><span>Open</span><span>' + esc(money(bar.open)) + "</span></div>" +
        '<div class="t-row"><span>High</span><span>' + esc(money(bar.high)) + "</span></div>" +
        '<div class="t-row"><span>Low</span><span>' + esc(money(bar.low)) + "</span></div>" +
        '<div class="t-row"><span>Close</span><span>' + esc(money(bar.close)) + "</span></div>" +
        '<div class="t-row"><span>Volume</span><span>' + esc(compact(bar.volume)) + "</span></div>";
      var hostRect = host.getBoundingClientRect();
      var px = event.clientX - hostRect.left;
      var py = event.clientY - hostRect.top;
      if (px > hostRect.width - 180) px -= 172;
      else px += 14;
      tip.style.left = px + "px";
      tip.style.top = Math.max(6, py - 60) + "px";
    });
    hit.addEventListener("mouseleave", function () {
      tip.style.display = "none";
      cross.setAttribute("opacity", "0");
    });
  }

  function factValue(fact) {
    var value = fact.value;
    if (value && typeof value === "object") {
      return Object.keys(value).map(function (key) {
        var inner = value[key];
        return key + " " + (isNum(inner) ? num(inner, 0) : String(inner));
      }).join(" \u00b7 ") + (fact.unit ? " " + fact.unit : "");
    }
    if (isNum(value)) {
      if (fact.unit === "USD" || fact.unit === "$") return money(value);
      if (fact.unit === "%") return num(value, 2) + "%";
      return num(value, Math.abs(value) >= 100 ? 1 : 3) + (fact.unit ? " " + fact.unit : "");
    }
    return String(value === null || value === undefined ? "\u2014" : value) + (fact.unit ? " " + fact.unit : "");
  }

  function factsHtml(facts) {
    if (!facts || !facts.length) return placeholder("No facts stored", "This analysis carries no computed evidence.");
    return '<div class="facts">' + facts.map(function (fact) {
      var evidence = (fact.evidence || []).slice(0, 3).map(function (e) {
        var url = safeUrl(e.url);
        var label = e.description || e.source || "source";
        var inner = "<span class=\"src\">" + esc(e.source || sourceLabel(url)) + "</span>" +
          (e.as_of ? '<span class="src">' + esc(timeAgo(e.as_of)) + "</span>" : "");
        return url
          ? '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + esc(label) + inner + "</a>"
          : "<span>" + esc(label) + inner + "</span>";
      }).join("");
      return (
        '<div class="fact">' +
          '<div><div class="fact-label">' + esc(fact.label) + "</div>" +
            '<div class="fact-key">' + esc(fact.key) + (fact.verified ? " \u00b7 verified" : "") + "</div></div>" +
          '<div class="fact-value">' + esc(factValue(fact)) + "</div>" +
          (fact.formula ? '<div class="fact-formula">method: <code>' + esc(fact.formula) + "</code></div>" : "") +
          (evidence ? '<div class="evidence">' + evidence + "</div>" : "") +
        "</div>"
      );
    }).join("") + "</div>";
  }

  function analysisHtml(analysis) {
    if (!analysis) {
      return placeholder("No analysis stored yet", "Run the analysis engine to compute indicators, a documented verdict and evidence links.", '<button class="btn btn-accent" data-action="analyze">Analyze now</button>');
    }
    var verdict = String(analysis.verdict || "unknown").toLowerCase();
    var confidence = isNum(analysis.confidence) ? analysis.confidence : 0;
    var status = analysis.status || "unknown";
    var notes = analysis.notes || [];

    var html =
      '<div class="panel-body">' +
        '<div class="verdict-row">' +
          '<span class="verdict ' + esc(verdict) + '">' + esc(verdict) + "</span>" +
          '<span class="conf">confidence <span class="conf-bar"><i style="width:' + Math.round(confidence * 100) + '%"></i></span>' + esc(num(confidence * 100, 0)) + "%</span>" +
          '<span class="status-chip ' + esc(status) + '">' + esc(status) + "</span>" +
          '<span class="muted small">as of ' + esc(timeAgo(analysis.data_as_of || analysis.generated_at)) + "</span>" +
        "</div>" +
        (notes.length ? '<p class="muted small" style="margin-top:8px">' + esc(notes.join(" \u00b7 ")) + "</p>" : "") +
      "</div>" +
      factsHtml(analysis.facts);

    if (analysis.interpretation) {
      html +=
        '<div class="ai-block"><div class="ai-head"><span>AI interpretation \u2014 not verified</span>' +
          "<span>" + esc(analysis.model || "local model") + "</span></div>" +
          '<div class="ai-body">' + esc(analysis.interpretation) + "</div></div>";
    } else {
      html +=
        '<div class="ai-note"><strong>No AI interpretation</strong>' +
          esc(analysis.error || (notes.length ? notes.join(" \u00b7 ") : "The local model was unavailable or returned nothing usable. Facts above are unaffected.")) +
          "<br><span class=\"small\">Enable it by pulling a model: <code>ollama pull llama3.2</code>, then re-run the analysis.</span></div>";
    }
    html += '<div class="disclaimer-box" style="margin:0 16px 16px"><span class="ico">' + svgIcon("info") + "</span><span>" + esc(analysis.disclaimer || "Research output only, not investment advice.") + "</span></div>";
    return html;
  }

  function indicatorsHtml(indicators) {
    if (!indicators) return placeholder("No indicators", "At least two daily bars are needed.");
    function kv(label, value, cls) {
      return '<div class="kv"><div class="k">' + esc(label) + '</div><div class="v ' + (cls || "") + '">' + value + "</div></div>";
    }
    var rsi = indicators.rsi14;
    var rsiClass = !isNum(rsi) ? "" : rsi >= 70 ? "down" : rsi <= 30 ? "up" : "";
    var macdHist = indicators.macd_histogram;
    return '<div class="kv-grid">' +
      kv("Last close", esc(money(indicators.last_close))) +
      kv("RSI (14)", esc(num(rsi, 1)), rsiClass) +
      kv("Trend", '<span class="smallv">' + esc(String(indicators.trend || "").replace(/_/g, " ")) + "</span>") +
      kv("SMA 20", esc(money(indicators.sma20))) +
      kv("SMA 50", esc(money(indicators.sma50))) +
      kv("SMA 200", esc(money(indicators.sma200))) +
      kv("MACD hist.", esc(num(macdHist, 4)), dirClass(macdHist)) +
      kv("ATR %", esc(num(indicators.atr_pct, 2)) + "%") +
      kv("Volatility 30d", esc(num(indicators.volatility_30d_annualized_pct, 1)) + "%") +
      kv("Max drawdown 90d", '<span class="down">' + esc(num(indicators.max_drawdown_90d_pct, 1)) + "%</span>") +
      kv("90d range position", esc(num((indicators.range_position_90d || 0) * 100, 0)) + "%") +
      kv("Volume z-score", esc(num(indicators.volume_zscore, 2))) +
      kv("Bars stored", esc(String(indicators.bars))) +
      kv("1d / 5d / 20d", '<span class="smallv ' + dirClass(indicators.change_1d_pct) + '">' + esc(pct(indicators.change_1d_pct, 1)) + "</span> / " +
        '<span class="smallv ' + dirClass(indicators.change_5d_pct) + '">' + esc(pct(indicators.change_5d_pct, 1)) + "</span> / " +
        '<span class="smallv ' + dirClass(indicators.change_20d_pct) + '">' + esc(pct(indicators.change_20d_pct, 1)) + "</span>") +
    "</div>";
  }

  function analyze(btn, symbol, shell) {
    UI.setBusy(btn, true, "Analyzing\u2026");
    api("/api/assets/" + encodeURIComponent(symbol) + "/analyze", {
      method: "POST",
      body: JSON.stringify({ include_ai: true, refresh: false }),
    }).then(function (result) {
      var a = result.analysis || {};
      UI.toast("ok", "Analysis stored", "Verdict " + (a.verdict || "unknown") + " at " + num((a.confidence || 0) * 100, 0) + "% confidence.");
      shell.render();
    }).catch(function (err) {
      UI.toast("err", "Analysis failed", err.message);
      UI.setBusy(btn, false);
    });
  }

  function toggleWatch(btn, symbol, watchlisted, shell) {
    UI.setBusy(btn, true);
    var request = watchlisted
      ? api("/api/watchlist/" + encodeURIComponent(symbol), { method: "DELETE" })
      : api("/api/watchlist", { method: "POST", body: JSON.stringify({ symbol: symbol }) });
    request.then(function () {
      UI.toast("ok", watchlisted ? "Removed from watchlist" : "Added to watchlist", symbol);
      return Promise.all([shell.loadWatchlist(), shell.render()]);
    }).catch(function (err) {
      UI.toast("err", "Watchlist update failed", err.message);
      UI.setBusy(btn, false);
    });
  }

  function refresh(btn, symbol, shell) {
    shell.sync(btn).then(function () { shell.go("#/asset/" + encodeURIComponent(symbol)); });
  }

  function renderAsset(host, symbol, state, shell) {
    return Promise.all([
      api("/api/assets/" + encodeURIComponent(symbol)),
      api("/api/assets/" + encodeURIComponent(symbol) + "/prices?limit=400"),
      api("/api/assets/" + encodeURIComponent(symbol) + "/news?limit=12"),
    ]).then(function (results) {
      var detail = results[0];
      var prices = results[1];
      var news = results[2];
      var asset = detail.asset || {};
      var quote = asset.quote || {};
      var analysis = detail.analysis;
      var indicators = detail.indicators;
      var bars = prices.bars || [];
      state.range = Math.min(90, bars.length);

      var change = quote.change_pct;
      var currency = asset.currency || "USD";
      var meta = [asset.kind, asset.exchange, asset.sector, "source " + (quote.source || asset.provider || "unknown")].filter(Boolean);

      host.innerHTML =
        '<div class="asset-head">' +
          '<div class="asset-id">' +
            '<div class="asset-avatar">' + esc(String(asset.symbol || "?").slice(0, 4)) + "</div>" +
            "<div>" +
              '<div class="asset-title"><h2>' + esc(asset.name) + '</h2><span class="kind-tag">' + esc(asset.kind) + "</span>" +
                (detail.watchlisted ? '<span class="status-chip ok">watchlisted</span>' : "") + "</div>" +
              '<div class="asset-sub">' + esc(asset.symbol) + " \u00b7 " + esc(meta.join(" \u00b7 ")) + "</div>" +
              '<div class="asset-price"><span class="p">' + esc(money(quote.price)) + '</span><span class="c ' + dirClass(change) + '">' + arrow(change) + " " + esc(pct(change)) + ' <span class="muted small">24h</span></span>' +
                '<span class="meta">' + (currency === "USD" ? "" : esc(currency) + " \u00b7 ") + "observed " + esc(timeAgo(quote.observed_at)) + " \u00b7 fetched " + esc(timeAgo(quote.fetched_at)) + "</span></div>" +
            "</div>" +
          "</div>" +
          '<div class="asset-actions">' +
            '<button class="btn" data-action="watch">' + (detail.watchlisted ? "Remove from watchlist" : "Add to watchlist") + "</button>" +
            '<button class="btn" data-action="refresh">Refresh data</button>' +
            '<button class="btn btn-ai ai" data-action="analyze">Analyze with evidence</button>' +
          "</div>" +
        "</div>" +

        '<section class="panel chart-panel">' +
          '<div class="chart-toolbar"><h3><span id="chart-mode">Daily price</span> <span class="muted">\u00b7 ' + esc(String(detail.history_bars || bars.length)) + " bars stored</span></h3>" +
            '<div class="range-group">' + [30, 90, 180].map(function (r) {
              return '<button class="range-btn" data-range="' + r + '">' + r + "D</button>";
            }).join("") + "</div>" +
          "</div>" +
          '<div class="chart-host" id="chart-host"></div>' +
        "</section>" +

        '<div class="layout">' +
          '<div class="col">' +
            '<section class="panel"><div class="panel-head"><h2>Analysis</h2>' +
              (analysis ? '<span class="hint">' + esc(analysis.status) + " \u00b7 " + esc(timeAgo(analysis.generated_at)) + "</span>" : "") +
            "</div>" + analysisHtml(analysis) + "</section>" +
            '<section class="panel"><div class="panel-head"><h2>Headlines</h2><span class="hint">' + esc((detail.news && detail.news.items) || 0) + " linked \u00b7 30d sentiment " + esc(num(detail.news && detail.news.average, 2)) + "</span></div>" +
              '<div class="panel-body tight">' + ((news.news || []).length ? news.news.map(newsRow).join("") : placeholder("No linked headlines", "Keyword matching links headlines that mention this asset.")) + "</div>" +
            "</section>" +
          "</div>" +
          '<div class="col">' +
            '<section class="panel"><div class="panel-head"><h2>Technical facts</h2><span class="hint">deterministic, not AI</span></div>' + indicatorsHtml(indicators) + "</section>" +
            '<section class="panel"><div class="panel-head"><h2>Details</h2></div><div class="panel-body">' +
              '<div class="kv-grid" style="grid-template-columns:1fr 1fr">' +
                '<div class="kv"><div class="k">Provider</div><div class="v smallv">' + esc(asset.provider || "\u2014") + "</div></div>" +
                '<div class="kv"><div class="k">Currency</div><div class="v smallv">' + esc(asset.currency || "\u2014") + "</div></div>" +
                '<div class="kv"><div class="k">Market cap</div><div class="v smallv">' + esc(money(quote.market_cap)) + "</div></div>" +
                '<div class="kv"><div class="k">Volume</div><div class="v smallv">' + esc(compact(quote.volume)) + "</div></div>" +
                '<div class="kv"><div class="k">CIK</div><div class="v smallv">' + esc(asset.cik || "\u2014") + "</div></div>" +
                '<div class="kv"><div class="k">Filings</div><div class="v smallv">' + esc(String((detail.filings || []).length)) + "</div></div>" +
              "</div>" +
              ((detail.filings || []).length
                ? '<div style="padding:10px 0 0">' + detail.filings.map(function (f) {
                    return '<a class="evidence" style="display:block;padding:4px 0" href="' + esc(safeUrl(f.url)) + '" target="_blank" rel="noopener noreferrer">' +
                      esc(f.form_type) + " \u00b7 " + esc(f.title) + ' <span class="src">' + esc(shortDate(f.filed_at)) + "</span></a>";
                  }).join("") + "</div>"
                : '<p class="small muted" style="padding-top:10px">No filings stored. SEC EDGAR requires <code>SEC_USER_AGENT</code> to be set.</p>') +
            "</div></section>" +
          "</div>" +
        "</div>" +
        '<div class="disclaimer-box"><span class="ico">' + svgIcon("info") + "</span><span>" + esc(detail.disclaimer || "Research output only, not investment advice.") + "</span></div>";

      // chart
      var rangeBtns = host.querySelectorAll("[data-range]");
      function paintChart() {
        Array.prototype.forEach.call(rangeBtns, function (btn) {
          btn.classList.toggle("active", Number(btn.getAttribute("data-range")) === state.range);
        });
        drawChart(bars.slice(-state.range), host);
      }
      Array.prototype.forEach.call(rangeBtns, function (btn) {
        btn.addEventListener("click", function () {
          state.range = Number(btn.getAttribute("data-range"));
          paintChart();
        });
      });
      paintChart();

      Array.prototype.forEach.call(host.querySelectorAll("[data-action]"), function (btn) {
        btn.addEventListener("click", function () {
          var action = btn.getAttribute("data-action");
          if (action === "watch") toggleWatch(btn, symbol, !!detail.watchlisted, shell);
          else if (action === "analyze") analyze(btn, symbol, shell);
          else if (action === "refresh") refresh(btn, symbol, shell);
        });
      });
      return { symbol: asset.symbol, name: asset.name };
    });
  }


  function create(host, shell) {
    var state = { range: 90 };

    function render(symbol) {
      return renderAsset(host, symbol, state, shell);
    }

    return { render: render };
  }

  window.AssetView = { create: create };
})();
