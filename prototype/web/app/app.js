/* Voice Agent app: shared helpers. Same-origin only, no dependencies. */
"use strict";

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

/* Server text is untrusted (email subjects, file names): always pass it through esc() before innerHTML. */
function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* api(path) is a GET, api(path, body) a JSON POST. Throws Error(message from the server). */
async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let r;
  try {
    r = await fetch(path, opt);
  } catch (e) {
    throw new Error("Can't reach the Voice Agent server. Is it running?");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok && r.status !== 202) {
    const err = new Error(data.error || data.message || r.statusText || "Request failed");
    err.status = r.status;
    throw err;
  }
  return data;
}

/* tauri(cmd, args): native shell command if present, else a browser fallback for development. */
async function tauri(cmd, args) {
  args = args || {};
  const t = window.__TAURI__;
  if (t && t.core && t.core.invoke) {
    try { return await t.core.invoke(cmd, args); } catch (e) { console.warn("shell command failed: " + cmd, e); return undefined; }
  }
  if (cmd === "open_window") {
    if (args.name === "settings" || args.name === "onboarding" || args.name === "popover") location.href = "/app/" + args.name + ".html";
  } else if (cmd === "close_window") {
    if (args.name === "popover" || args.name === "onboarding") { try { window.close(); } catch (e) { /* ignore */ } }
  }
  return undefined;
}

/* poll(fn, ms): run fn now and again ms after each run finishes (no overlap). Returns stop(). */
function poll(fn, ms) {
  let stopped = false, timer = null;
  const tick = async () => {
    if (stopped) return;
    try { await fn(); } catch (e) { /* the caller shows its own errors */ }
    if (!stopped) timer = setTimeout(tick, ms);
  };
  tick();
  return () => { stopped = true; clearTimeout(timer); };
}

/* Inline icons, 24px grid, stroke style. */
const ICONS = {
  check: "M5 12l5 5L20 7",
  x: "M6 6l12 12M18 6L6 18",
  undo: "M9 14L4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13",
  bulb: "M12 3a6 6 0 0 0-6 6c0 2.2 1.2 3.6 2.4 4.7.8.8 1.1 1.4 1.1 2.3h5c0-.9.3-1.5 1.1-2.3C16.8 12.6 18 11.2 18 9a6 6 0 0 0-6-6zM10 20h4",
  mail: "M4 6h16v12H4zM4 7l8 6 8-6",
  clock: "M12 7v5l3 2M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z",
  calendar: "M4 6h16v14H4zM4 10h16M8 3v5M16 3v5",
  file: "M6 3h8l4 4v14H6zM14 3v4h4",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
  app: "M4 5h16v11H4zM9 20h6M12 16v4",
  dots: "M5 12h.01M12 12h.01M19 12h.01",
  alert: "M12 8v5M12 16.5v.5M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z",
  cloud: "M7 18a4 4 0 0 1-.6-7.96A6 6 0 0 1 18 9a4 4 0 0 1 0 9z",
  shield: "M12 3l8 4v5c0 5-3.5 8-8 9-4.5-1-8-4-8-9V7z",
  brain: "M9 3h6v4h4v6h-4v8H9v-8H5V7h4z",
  list: "M4 6h16M4 12h16M4 18h10",
  keys: "M3 7h18v10H3zM7 11h1M11 11h1M15 11h1M8 14h8",
  pulse: "M3 12h4l3-7 4 14 3-7h4",
  mic: "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3",
  access: "M12 4a1.5 1.5 0 1 0 0 .01M5 8l7 1 7-1M12 9v5l-3 6M12 14l3 6",
  person: "M16 19v-1a4 4 0 0 0-8 0v1M12 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
  spinner: "M12 3a9 9 0 1 1-9 9",
};
function icon(name, size, sw, extra) {
  return `<svg width="${size || 16}" height="${size || 16}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${sw || 2}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"${extra ? " " + extra : ""}><path d="${ICONS[name] || name}"></path></svg>`;
}
/* Which icon and tone an activity item gets. */
const ACTIVITY_LOOK = {
  files: ["trash", "amber"], memory: ["bulb", "mint"], mail: ["mail", "blue"], reminder: ["clock", "blue"], calendar: ["calendar", "blue"],
  app: ["check", ""], search: ["search", ""], other: ["check", ""], error: ["alert", "amber"],
};

/* "option+shift+space" -> keycap markup. Names are mapped to what the keyboard prints. */
const KEY_NAMES = {
  option: "Option", alt: "Option", shift: "Shift", command: "Command", cmd: "Command", super: "Command", meta: "Command",
  control: "Control", ctrl: "Control", space: "Space", return: "Return", enter: "Return", escape: "Esc", esc: "Esc", tab: "Tab",
  shift_left: "Left Shift", shift_right: "Right Shift", option_left: "Left Option", option_right: "Right Option",
  alt_left: "Left Option", alt_right: "Right Option", command_left: "Left Command", command_right: "Right Command",
  control_left: "Left Control", control_right: "Right Control", ctrl_left: "Left Control", ctrl_right: "Right Control",
  fn: "Fn", capslock: "Caps Lock",
};
function keyName(k) {
  const key = String(k || "").trim().toLowerCase();
  if (!key) return "";
  if (KEY_NAMES[key]) return KEY_NAMES[key];
  return key.length === 1 ? key.toUpperCase() : key.charAt(0).toUpperCase() + key.slice(1).replace(/_/g, " ");
}
function keyList(hotkey) {
  return String(hotkey || "").split("+").map(keyName).filter(Boolean);
}
function keycaps(hotkey, cls) {
  const ks = keyList(hotkey);
  if (!ks.length) return "";
  return `<span class="keys">${ks.map((k) => `<kbd${cls ? ` class="${cls}"` : ""}>${esc(k)}</kbd>`).join("")}</span>`;
}
function keyText(hotkey) { return keyList(hotkey).join(" + "); }

/* Relative time for activity rows. */
function when(ts) {
  const d = new Date(ts * 1000), secs = Math.max(0, Date.now() / 1000 - ts);
  if (secs < 45) return "Just now";
  if (secs < 3600) return Math.round(secs / 60) + " min ago";
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function bytesLabel(gb) { return gb ? gb + " GB" : ""; }

/* Inside the app, floating windows (popover, confirm) have no frame: round them here. */
document.addEventListener("DOMContentLoaded", () => {
  if (window.__TAURI__ && document.body && document.body.dataset.floating === "1") {
    document.documentElement.classList.add("floating");
  }
});
