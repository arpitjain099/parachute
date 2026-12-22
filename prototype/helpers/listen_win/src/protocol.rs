//! stdout event protocol: one JSON object per line, flushed per line, UTF-8.
//!
//! This mirrors listen.swift's `emit()` (listen.swift:26-34): line buffered output,
//! one whole serialized object at a time, written under a single lock so lines from
//! different threads never interleave (contract section 3). session.py reads the
//! stream line by line and json.loads each line (session.py:134-139), keying on
//! `key`, `speaking`, `clip` and `error`; `ready` and `mic` are informational.
//!
//! JSON is hand rolled rather than pulled from serde: the objects are tiny and fixed
//! shape, and this keeps the dependency graph small (the brief forbids large fetches).
//! The one subtlety that matters is escaping: Windows clip paths contain backslashes,
//! so the path and error strings MUST be JSON string escaped or session.py's json.loads
//! would choke on `"C:\Users\..."`.

use std::io::Write;
use std::sync::Mutex;

// One lock for the whole process so two threads can never write half a line each.
// Mutex::new is const since Rust 1.63, so this needs no lazy initialiser.
static EMIT_LOCK: Mutex<()> = Mutex::new(());

fn emit_line(s: &str) {
    let _guard = EMIT_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let out = std::io::stdout();
    let mut h = out.lock();
    // Best effort: if stdout is gone the server has died and we are shutting down anyway.
    let _ = h.write_all(s.as_bytes());
    let _ = h.write_all(b"\n");
    let _ = h.flush();
}

/// JSON string escape. Handles the characters json.loads rejects in a bare string,
/// above all the backslash that every Windows path carries.
fn esc(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o
}

/// Render an f64 as a JSON number. `{}` gives the shortest round trippable form
/// (1.4 -> "1.4", 2.0 -> "2", -1.0 -> "-1"); all parse under Python float().
fn num(v: f64) -> String {
    if v.is_finite() {
        format!("{}", v)
    } else {
        // Should never happen for secs/speech, but never emit a bare NaN/Infinity
        // token, which is not valid JSON for json.loads with default settings.
        "-1".to_string()
    }
}

/// `{"ready": true}` once at startup, mic still closed (listen.swift:351).
pub fn emit_ready() {
    emit_line(r#"{"ready": true}"#);
}

/// `{"key": "toggle"}` on the hotkey gesture (listen.swift:320). The only thing the
/// gesture is allowed to emit (session.py:218-219 -> Session.toggle()).
pub fn emit_toggle() {
    emit_line(r#"{"key": "toggle"}"#);
}

/// `{"mic": "on"|"off"}` (listen.swift:215, 238). Informational, session.py ignores it.
pub fn emit_mic(on: bool) {
    emit_line(if on {
        r#"{"mic": "on"}"#
    } else {
        r#"{"mic": "off"}"#
    });
}

/// `{"speaking": true|false}` at utterance start/end (listen.swift:126, 138, 235).
pub fn emit_speaking(speaking: bool) {
    emit_line(if speaking {
        r#"{"speaking": true}"#
    } else {
        r#"{"speaking": false}"#
    });
}

/// `{"clip": "<abs path>", "secs": <float>, "speech": <float>}` per accepted utterance
/// (listen.swift:171). `path` is an absolute path inside CLIP_DIR; `speech` is in [0,1]
/// for a real score or negative (we use -1) when the backend has no opinion, which
/// session.py reads as "keep, do not drop" (session.py:236).
pub fn emit_clip(path: &str, secs: f64, speech: f64) {
    emit_line(&format!(
        r#"{{"clip": "{}", "secs": {}, "speech": {}}}"#,
        esc(path),
        num(secs),
        num(speech)
    ));
}

/// `{"error": "<text>"}` on failure (listen.swift:175, 198, 218, 344). For a mic
/// access failure the text MUST contain the substring "microphone" so session.py
/// forces the state to off (session.py:227-229).
pub fn emit_error(msg: &str) {
    emit_line(&format!(r#"{{"error": "{}"}}"#, esc(msg)));
}
