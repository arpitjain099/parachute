//! va-listen (Windows): the microphone and hotkey side of a Parachute session.
//!
//!   va-listen <folder for clips>
//!
//! A drop-in replacement for the macOS Swift listener (prototype/helpers/listen.swift),
//! reproducing the exact seam session.py talks to: argv, a stdin word stream, a stdout
//! JSON line stream, and 16 kHz mono 16-bit PCM WAV files on disk. See
//! docs/windows/listener-contract.md and README.md.
//!
//! stdout, one JSON object per line:
//!   {"ready": true}                          started; mic closed until "listen"
//!   {"key": "toggle"}                        the hotkey was tapped (start or end a session)
//!   {"speaking": true|false}                 someone started or stopped talking
//!   {"clip": "<abs path>", "secs": <f>, "speech": <f>}   one utterance, cut at a pause
//!   {"mic": "on"|"off"} / {"error": "..."}
//! stdin, one word per line: listen, mute, quit. stdin EOF is a clean shutdown.

mod audio;
mod hotkey;
mod protocol;
mod vad;
mod wav;

use std::io::BufRead;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// Resolve argv[1] to an absolute path (session.py already passes an absolute CLIP_DIR,
/// but be robust). Does not require the path to exist; create_dir_all follows.
fn to_absolute(p: &str) -> PathBuf {
    let path = Path::new(p);
    if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()
            .map(|d| d.join(path))
            .unwrap_or_else(|_| path.to_path_buf())
    }
}

fn main() {
    // argv[1] is the clip directory; fall back to the temp dir if absent (listen.swift:36).
    let args: Vec<String> = std::env::args().collect();
    let clip_arg = args
        .get(1)
        .cloned()
        .unwrap_or_else(|| std::env::temp_dir().to_string_lossy().into_owned());
    let out_dir = to_absolute(&clip_arg);
    let _ = std::fs::create_dir_all(&out_dir); // session.py has usually created it already

    let shared = Arc::new(vad::Shared::new());
    let scorer = vad::default_scorer();
    let seg = Arc::new(Mutex::new(vad::Segmenter::new(
        out_dir,
        std::process::id(),
        shared.clone(),
        scorer,
    )));

    // The audio thread owns the (!Send) cpal Stream and reacts to listen/mute/quit.
    let tx = audio::spawn(shared.clone(), seg);

    // The hotkey watch runs the whole life of the process, even when the mic is closed.
    let mode = hotkey::Mode::from_env();
    std::thread::spawn(move || hotkey::run(mode));

    // Announce readiness once, after the hotkey is installed, mic still closed
    // (listen.swift:351).
    protocol::emit_ready();

    // Read commands, one word per line, trimmed (listen.swift:337-347).
    let stdin = std::io::stdin();
    let mut lines = stdin.lock().lines();
    loop {
        match lines.next() {
            Some(Ok(line)) => match line.trim() {
                "listen" => {
                    let _ = tx.send(audio::Cmd::Listen);
                }
                "mute" => {
                    let _ = tx.send(audio::Cmd::Mute);
                }
                "quit" => {
                    // Close the mic then exit; the audio thread calls process::exit.
                    let _ = tx.send(audio::Cmd::Quit);
                    break;
                }
                other => protocol::emit_error(&format!("unknown command {}", other)),
            },
            // A read error is treated like EOF: shut down.
            Some(Err(_)) | None => {
                // End of stdin: the server went away. Close the mic and exit cleanly
                // (listen.swift:348). session.py relies on this at shutdown, so a
                // listener that does not exit here would leak a process.
                let _ = tx.send(audio::Cmd::Quit);
                break;
            }
        }
    }

    // Fallback: if the audio thread is wedged and never calls exit, do it here.
    std::thread::sleep(Duration::from_secs(2));
    std::process::exit(0);
}
