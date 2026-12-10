/* Sniper desk formatting, toasts and tiny presentational helpers. No desk state. */
(function () {
  "use strict";

  var ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

  function esc(value) {
    if (value === null || value === undefined) return "";
    return String(value).replace(/[&<>"']/g, function (c) { return ESCAPES[c]; });
  }

  function num(v, digits) {
    if (typeof v !== "number" || !isFinite(v)) return "—";
    digits = digits === undefined ? 2 : digits;
    return v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  function money(v) {
    if (typeof v !== "number" || !isFinite(v)) return "—";
    var a = Math.abs(v);
    if (a >= 1e9) return "$" + num(v / 1e9, 2) + "B";
    if (a >= 1e6) return "$" + num(v / 1e6, 2) + "M";
    return "$" + num(v, a >= 100 ? 0 : 2);
  }

  function pct(v, digits) {
    if (typeof v !== "number" || !isFinite(v)) return "—";
    return (v > 0 ? "+" : "") + num(v, digits === undefined ? 2 : digits) + "%";
  }

  function cls(v) {
    if (typeof v !== "number" || v === 0) return "";
    return v > 0 ? "up" : "down";
  }

  function ago(iso) {
    if (!iso) return "—";
    var then = new Date(iso).getTime();
    if (!isFinite(then)) return "—";
    var s = Math.round((Date.now() - then) / 1000);
    if (s < 45) return "now";
    if (s < 3600) return Math.round(s / 60) + "m ago";
    if (s < 86400) return Math.round(s / 3600) + "h ago";
    return Math.round(s / 86400) + "d ago";
  }

  function until(iso) {
    if (!iso) return "—";
    var s = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
    if (!isFinite(s)) return "—";
    if (s <= 0) return "due";
    if (s < 3600) return "in " + Math.round(s / 60) + "m";
    if (s < 86400) return "in " + Math.round(s / 3600) + "h";
    return "in " + Math.round(s / 86400) + "d";
  }

  function date(iso) {
    if (!iso) return "—";
    var d = new Date(iso);
    return isFinite(d.getTime()) ? d.toLocaleString("en-GB", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
  }

  function epochDate(seconds) {
    var d = new Date(Number(seconds) * 1000);
    return isFinite(d.getTime()) ? d.toLocaleDateString("en-GB", { year: "numeric", month: "short", day: "numeric" }) : "—";
  }

  function safeUrl(url) {
    return typeof url === "string" && /^https?:\/\//i.test(url) ? url : null;
  }

  function toast(message, bad) {
    var host = document.getElementById("toasts");
    var el = document.createElement("div");
    el.className = "toast" + (bad ? " toast-error" : "");
    el.textContent = message;
    host.appendChild(el);
    setTimeout(function () { el.remove(); }, 5200);
  }

  window.SniperUI = {
    esc: esc,
    num: num,
    money: money,
    pct: pct,
    cls: cls,
    ago: ago,
    until: until,
    date: date,
    epochDate: epochDate,
    safeUrl: safeUrl,
    toast: toast,
  };
})();
