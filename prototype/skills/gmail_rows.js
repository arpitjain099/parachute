// Reads Gmail search result rows. Constant script: never built from user text.
// Gmail selectors live only in this file (SPEC risk table: Gmail page changes).
// Returns "" while the page is still loading so the caller keeps polling.
(function () {
  if (location.hostname === "accounts.google.com") return JSON.stringify({ error: "signed_out" });
  if (!location.hash.startsWith("#search")) return "";
  var main = document.querySelector('div[role="main"]');
  if (!main) return "";
  var rows = Array.prototype.slice.call(main.querySelectorAll("tr.zA")).filter(function (r) {
    return r.offsetParent !== null;
  });
  if (!rows.length) {
    var empty = main.querySelector("td.TC");
    return empty && empty.offsetParent !== null ? "[]" : "";
  }
  function text(el) { return el ? el.textContent.replace(/\s+/g, " ").trim() : ""; }
  return JSON.stringify(rows.slice(0, 15).map(function (r) {
    var who = r.querySelector("span[email]");
    var date = r.querySelector("td.xW span[title]") || r.querySelector("td.xW span");
    return {
      from: who ? (who.getAttribute("name") || text(who)) : "",
      email: who ? who.getAttribute("email") : "",
      subject: text(r.querySelector(".bog")),
      snippet: text(r.querySelector(".y2")).replace(/^[-\u2013\s]+/, ""),
      date: date ? (date.getAttribute("title") || text(date)) : ""
    };
  }));
})();
