/* Parachute scroll-reveal + stat count-up. Self-contained, idempotent. */
(function () {
  "use strict";

  var FLAG = "__sxBlockSupportInit";
  if (window[FLAG]) { return; }
  window[FLAG] = true;

  var DURATION = 1200; // count-up duration in ms

  function finalCountText(el) {
    var target = el.getAttribute("data-count");
    var suffix = el.getAttribute("data-suffix") || "";
    return String(target) + suffix;
  }

  function reduceMotion() {
    return window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function runCount(el) {
    if (el.getAttribute("data-counted") === "1") { return; }
    el.setAttribute("data-counted", "1");

    var target = parseFloat(el.getAttribute("data-count"));
    var suffix = el.getAttribute("data-suffix") || "";
    if (isNaN(target)) { return; }

    if (reduceMotion() || typeof requestAnimationFrame !== "function") {
      el.textContent = finalCountText(el);
      return;
    }

    var start = null;
    function frame(ts) {
      if (start === null) { start = ts; }
      var p = Math.min((ts - start) / DURATION, 1);
      // ease-out
      var eased = 1 - Math.pow(1 - p, 3);
      var value = Math.round(target * eased);
      el.textContent = String(value) + suffix;
      if (p < 1) {
        requestAnimationFrame(frame);
      } else {
        el.textContent = finalCountText(el);
      }
    }
    requestAnimationFrame(frame);
  }

  function reveal(el) {
    if (el.classList.contains("sx-in")) { return; }
    el.classList.add("sx-in");
    // Trigger any nested count-up within a revealed block.
    var counters = el.querySelectorAll("[data-count]");
    for (var i = 0; i < counters.length; i++) {
      runCount(counters[i]);
    }
    if (el.hasAttribute && el.hasAttribute("data-count")) {
      runCount(el);
    }
  }

  function showAllFinalStates(nodes) {
    for (var i = 0; i < nodes.length; i++) {
      nodes[i].classList.add("sx-in");
    }
    var counters = document.querySelectorAll("[data-count]");
    for (var j = 0; j < counters.length; j++) {
      counters[j].textContent = finalCountText(counters[j]);
      counters[j].setAttribute("data-counted", "1");
    }
  }

  function init() {
    var reveals = document.querySelectorAll("[data-reveal]");
    if (!reveals || !reveals.length) {
      // Nothing to reveal, but still settle any stray counters.
      var stray = document.querySelectorAll("[data-count]");
      for (var s = 0; s < stray.length; s++) {
        runCount(stray[s]);
      }
      return;
    }

    if (typeof IntersectionObserver !== "function") {
      // No observer available: show final state, no harm done.
      showAllFinalStates(reveals);
      return;
    }

    var observer = new IntersectionObserver(function (entries, obs) {
      for (var i = 0; i < entries.length; i++) {
        var entry = entries[i];
        if (entry.isIntersecting) {
          reveal(entry.target);
          obs.unobserve(entry.target);
        }
      }
    }, { root: null, rootMargin: "0px 0px -8% 0px", threshold: 0.15 });

    for (var k = 0; k < reveals.length; k++) {
      observer.observe(reveals[k]);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
