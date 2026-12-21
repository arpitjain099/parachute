/* Minimal progressive enhancement.
   The animations are pure CSS and loop on their own, so this file only
   does small, non-essential touches. Everything works with JS disabled. */
(function () {
  "use strict";

  // Current year in the footer.
  var yr = document.getElementById("yr");
  if (yr) { yr.textContent = String(new Date().getFullYear()); }

  // If the visitor prefers reduced motion, the CSS already freezes the
  // demos on a readable resting state. Nothing else to do here.
})();
