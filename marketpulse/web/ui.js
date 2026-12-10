/* Shared formatting, alerts and small presentational pieces. No view state. */
(function () {
  "use strict";

  var ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

  function esc(value) {
    if (value === null || value === undefined) return "";
    return String(value).replace(/[&<>"']/g, function (c) { return ESCAPES[c]; });
  }

  function isNum(v) {
    return typeof v === "number" && isFinite(v);
  }

  function num(v, digits) {
    if (!isNum(v)) return "\u2014";
    digits = digits === undefined ? 2 : digits;
    return v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  function money(v) {
    if (!isNum(v)) return "\u2014";
    var abs = Math.abs(v);
    if (abs >= 1e12) return "$" + num(v / 1e12, 2) + "T";
    if (abs >= 1e9) return "$" + num(v / 1e9, 2) + "B";
    if (abs >= 1e6) return "$" + num(v / 1e6, 2) + "M";
    if (abs >= 1000) return "$" + num(v, 2);
    if (abs >= 1) return "$" + num(v, 2);
    if (abs === 0) return "$0.00";
    return "$" + num(v, abs >= 0.01 ? 4 : 6);
  }

  function compact(v) {
    if (!isNum(v)) return "\u2014";
    var abs = Math.abs(v);
    if (abs >= 1e12) return num(v / 1e12, 2) + "T";
    if (abs >= 1e9) return num(v / 1e9, 2) + "B";
    if (abs >= 1e6) return num(v / 1e6, 2) + "M";
    if (abs >= 1e3) return num(v / 1e3, 1) + "K";
    return num(v, 0);
  }

  function pct(v, digits) {
    if (!isNum(v)) return "\u2014";
    return (v > 0 ? "+" : "") + num(v, digits === undefined ? 2 : digits) + "%";
  }

  function dirClass(v) {
    if (!isNum(v) || v === 0) return "flat";
    return v > 0 ? "up" : "down";
  }

  function arrow(v) {
    if (!isNum(v) || v === 0) return "\u2192";
    return v > 0 ? "\u2197" : "\u2198";
  }

  function timeAgo(iso) {
    if (!iso) return "\u2014";
    var then = new Date(iso).getTime();
    if (!isFinite(then)) return "\u2014";
    var seconds = Math.round((Date.now() - then) / 1000);
    if (seconds < 45) return "n\u00e5";
    if (seconds < 3600) return Math.round(seconds / 60) + " min siden";
    if (seconds < 86400) return Math.round(seconds / 3600) + " t siden";
    if (seconds < 86400 * 30) return Math.round(seconds / 86400) + " d siden";
    return new Date(iso).toLocaleDateString("nb-NO", { month: "short", day: "numeric", year: "numeric" });
  }

  function shortDate(iso) {
    if (!iso) return "\u2014";
    var d = new Date(iso);
    if (!isFinite(d.getTime())) return "\u2014";
    return d.toLocaleDateString("nb-NO", { month: "short", day: "numeric" });
  }

  function timeUntil(iso) {
    if (!iso) return "\u2014";
    var then = new Date(iso).getTime();
    if (!isFinite(then)) return "\u2014";
    var seconds = Math.round((then - Date.now()) / 1000);
    if (seconds <= 0) return "n\u00e5";
    if (seconds < 3600) return "om " + Math.round(seconds / 60) + " min";
    if (seconds < 86400) return "om " + Math.round(seconds / 3600) + " t";
    return "om " + Math.round(seconds / 86400) + " d";
  }

  function dateTime(iso) {
    if (!iso) return "\u2014";
    var d = new Date(iso);
    if (!isFinite(d.getTime())) return "\u2014";
    return d.toLocaleString("nb-NO", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function todayIso() {
    return new Date().toISOString().slice(0, 10);
  }

  function safeUrl(url) {
    if (!url) return "";
    return /^https?:\/\//i.test(url) ? url : "";
  }

  function sourceLabel(url) {
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch (e) { return ""; }
  }

  function toast(kind, title, message) {
    var host = document.getElementById("toasts");
    var el = document.createElement("div");
    el.className = "toast " + kind;
    el.innerHTML = "<strong>" + esc(title) + "</strong>" + esc(message || "");
    host.appendChild(el);
    setTimeout(function () {
      el.style.opacity = "0";
      el.style.transition = "opacity .3s";
      setTimeout(function () { el.remove(); }, 320);
    }, kind === "err" ? 8000 : 4200);
  }

  function svgIcon(name) {
    if (name === "info") return "\u24D8";
    return "\u26A0";
  }

  function placeholder(title, detail, action) {
    return (
      '<div class="empty"><strong>' + esc(title) + "</strong>" + esc(detail || "") +
      (action || "") + "</div>"
    );
  }

  function statTile(label, value, sub, cls) {
    return (
      '<div class="stat"><div class="stat-label">' + esc(label) + "</div>" +
      '<div class="stat-value ' + (cls || "") + '">' + value + "</div>" +
      '<div class="stat-sub">' + esc(sub || "") + "</div></div>"
    );
  }

  // Scanner runs persist every observation, so the same rule can appear once per
  // run. Show the newest observation per asset+signal instead of a growing pile.
  function dedupeSignals(signals) {
    var seen = {};
    return (signals || []).filter(function (sig) {
      var key = sig.asset_id + "|" + sig.signal_type;
      if (seen[key]) return false;
      seen[key] = true;
      return true;
    });
  }

  function newsRow(item) {
    var sentiment = item.sentiment || {};
    var url = safeUrl(item.url);
    var titleHtml = url
      ? '<a class="news-title" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + esc(item.title) + "</a>"
      : '<span class="news-title">' + esc(item.title) + "</span>";
    var symbols = item.symbols || [];
    return (
      '<div class="news-item">' +
        '<span class="sent-dot ' + esc(sentiment.label || "neutral") + '" title="sentiment ' + esc(sentiment.label || "n/a") + '"></span>' +
        "<div style=\"min-width:0\">" + titleHtml +
          '<div class="news-meta"><span>' + esc(item.source) + "</span>" +
          "<span>" + esc(timeAgo(item.published_at || item.fetched_at)) + "</span>" +
          (symbols.length ? '<span class="sym">' + esc(symbols.join(" ")) + "</span>" : "") +
          (sentiment.label ? "<span>" + esc(sentiment.label) + " " + (isNum(sentiment.score) ? num(sentiment.score, 2) : "") + "</span>" : "") +
          "</div></div>" +
      "</div>"
    );
  }

  function statusChip(status) {
    var map = {
      queued: "running", planning: "running", running: "running",
      completed: "ok", failed: "error", cancelled: "degraded", interrupted: "degraded",
      degraded: "degraded", skipped: "degraded",
    };
    var labels = {
      queued: "k\u00f8", planning: "planlegger", running: "kj\u00f8rer", completed: "ferdig",
      failed: "feilet", cancelled: "avbrutt", interrupted: "avbrutt",
      degraded: "delvis", skipped: "hoppet over",
    };
    return '<span class="status-chip ' + (map[status] || "") + '">' + esc(labels[status] || status || "ukjent") + "</span>";
  }

  function setBusy(btn, busy, label) {
    if (!btn) return;
    if (busy) {
      btn.dataset.original = btn.textContent;
      btn.disabled = true;
      btn.innerHTML = '<span class="spin"></span>' + esc(label || "Working\u2026");
    } else {
      btn.disabled = false;
      btn.textContent = btn.dataset.original || btn.textContent;
    }
  }

  window.MarketUI = {
    esc: esc,
    isNum: isNum,
    num: num,
    money: money,
    compact: compact,
    pct: pct,
    dirClass: dirClass,
    arrow: arrow,
    timeAgo: timeAgo,
    shortDate: shortDate,
    timeUntil: timeUntil,
    dateTime: dateTime,
    todayIso: todayIso,
    safeUrl: safeUrl,
    sourceLabel: sourceLabel,
    toast: toast,
    svgIcon: svgIcon,
    placeholder: placeholder,
    statTile: statTile,
    dedupeSignals: dedupeSignals,
    newsRow: newsRow,
    statusChip: statusChip,
    setBusy: setBusy,
  };
})();
