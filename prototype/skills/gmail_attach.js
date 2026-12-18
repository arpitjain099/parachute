// Attaches files to an open Gmail compose window. Constant script: never built
// from user text. The file bytes arrive separately in window.__vaFiles, pushed
// in base64-only chunks (see MacHands.gmail_compose). Polled by AppleScript:
// returns "" while working, then "ok:<n>", "partial:<n>" or "error:<why>".
(function () {
  if (location.hostname === "accounts.google.com") return "error:signed_out";
  var st = window.__vaAttach || (window.__vaAttach = { state: "new" });
  var inputs = document.querySelectorAll('input[type="file"][name="Filedata"]');
  if (!inputs.length) return "";

  function transfer() {
    var dt = new DataTransfer();
    (window.__vaFiles || []).forEach(function (f) {
      var bin = atob(f.data);
      var bytes = new Uint8Array(bin.length);
      for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      dt.items.add(new File([bytes], f.name, { type: f.mime || "application/octet-stream" }));
    });
    return dt;
  }

  function shownCount() {
    var text = document.body.innerText || "";
    var editor = document.querySelector('div[aria-label="Message Body"], div[g_editable="true"]');
    if (editor && editor.innerText) text = text.split(editor.innerText).join(" ");
    return st.names.filter(function (n) { return text.indexOf(n) >= 0; }).length;
  }

  if (st.state === "new") {
    var files = window.__vaFiles || [];
    if (!files.length) return "error:no_data";
    st.names = files.map(function (f) { return f.name; });
    st.dt = transfer();
    window.__vaFiles = null;
    var input = inputs[inputs.length - 1];
    input.files = st.dt.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    st.state = "sent";
    st.t = Date.now();
    return "";
  }

  var shown = shownCount();
  if (shown === st.names.length) return "ok:" + shown;
  // Some Gmail versions ignore the change event; a drop on the draft is the other door.
  if (st.state === "sent" && Date.now() - st.t > 5000) {
    var target = document.querySelector('div[aria-label="Message Body"]') || document.querySelector("form") || document.body;
    target.dispatchEvent(new DragEvent("drop", { dataTransfer: st.dt, bubbles: true, cancelable: true }));
    st.state = "dropped";
    st.t = Date.now();
    return "";
  }
  if (st.state === "dropped" && Date.now() - st.t > 20000) return "partial:" + shown;
  return "";
})();
