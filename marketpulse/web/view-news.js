/* News view: stored headlines, source filters and lexicon sentiment. */
(function () {
  "use strict";

  var UI = window.MarketUI;
  var api = window.MarketApi.request;
  var esc = UI.esc;

  function create(host) {
    var filter = "all";

    function render() {
      return api("/api/news?limit=120").then(function (data) {
        var items = data.news || [];
        var sources = [];
        items.forEach(function (i) { if (sources.indexOf(i.source) === -1) sources.push(i.source); });
        var filtered = filter === "all" ? items : items.filter(function (i) { return i.source === filter; });
        var positive = items.filter(function (i) { return i.sentiment && i.sentiment.label === "positive"; }).length;
        var negative = items.filter(function (i) { return i.sentiment && i.sentiment.label === "negative"; }).length;

        host.innerHTML =
          '<div class="stats">' +
            UI.statTile("Headlines stored", String(items.length), "newest first") +
            UI.statTile("Positive", String(positive), "lexicon-v1 sentiment") +
            UI.statTile("Negative", String(negative), "not a forecast") +
            UI.statTile("Sources", String(sources.length), sources.slice(0, 3).join(", ")) +
          "</div>" +
          '<section class="panel"><div class="panel-head"><h2>Headlines</h2>' +
            '<div class="chips"><button class="chip ' + (filter === "all" ? "active" : "") + '" data-source="all">all</button>' +
            sources.map(function (s) {
              return '<button class="chip ' + (filter === s ? "active" : "") + '" data-source="' + esc(s) + '">' + esc(s) + "</button>";
            }).join("") + "</div></div>" +
            '<div class="panel-body tight">' + (filtered.length ? filtered.map(UI.newsRow).join("") : UI.placeholder("No headlines", "Run a sync to fetch the configured feeds.")) + "</div>" +
          "</section>" +
          '<div class="disclaimer-box"><span class="ico">' + UI.svgIcon("info") + "</span><span>Sentiment is a transparent keyword lexicon (method <code>lexicon-v1</code>), not a trained model. Every headline links to its original source.</span></div>";

        Array.prototype.forEach.call(host.querySelectorAll("[data-source]"), function (btn) {
          btn.addEventListener("click", function () {
            filter = btn.getAttribute("data-source");
            render();
          });
        });
      });
    }

    return { render: render };
  }

  window.NewsView = { create: create };
})();
