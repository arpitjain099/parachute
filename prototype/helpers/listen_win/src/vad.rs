//! Energy VAD segmenter plus the swappable speech-score backend.
//!
//! The segmenter is a verbatim port of the float arithmetic in listen.swift:76-178:
//! an energy detector against an adaptive noise floor, with hysteresis, ~0.4 s of
//! preroll kept before speech starts, and a cut after ~0.8 s of quiet. The constants
//! (contract section 6) are reproduced exactly, because session.py's "one pause ends
//! one command" behaviour depends on their timing.
//!
//! The one piece with no portable equivalent is Apple's SoundAnalysis speech
//! classifier (listen.swift:50-72, 204-207). It is replaced here by a SpeechScorer
//! trait so the backend can be swapped. The default is a pure energy + WebRTC VAD
//! scorer (no model file); Silero (ONNX) is a documented opt-in behind the `silero`
//! cargo feature. Whatever the backend, it must honour the numeric contract:
//! [0, 1] higher = more confident speech, and a NEGATIVE value (we use -1) when it
//! has no opinion, which session.py reads as "keep, do not drop" (session.py:236).

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use crate::protocol::{emit_clip, emit_error, emit_speaking};
use crate::wav;

// ---- Energy VAD constants, ported verbatim from the contract (listen.swift:39-46) ----

/// Sample rate in Hz (listen.swift:39).
pub const RATE: f64 = 16000.0;
/// 30 ms analysis frame (listen.swift:40).
pub const FRAME: usize = 480;
/// Frames kept before speech starts, ~0.42 s, so the first word is whole (listen.swift:41).
pub const PREROLL: usize = 14;
/// Loud frames in a row that start an utterance, ~90 ms (listen.swift:42).
pub const START_RUN: usize = 3;
/// Quiet frames in a row that end it, ~0.8 s (listen.swift:43).
pub const END_RUN: usize = 27;
/// Fewer than ~0.3 s of voice is a click or a cough, discard (listen.swift:44).
pub const MIN_VOICED: usize = 10;
/// Cut a very long utterance at 15 s anyway (listen.swift:45).
pub const MAX_FRAMES: usize = 500;
/// About -44 dBFS: quieter than this is never speech (listen.swift:46).
pub const MIN_LOUD: f32 = 0.006;

// The ~0.7 s delay before a clip is emitted (listen.swift:165). On macOS this let the
// streaming classifier catch up with the tail of the clip. Our scorer runs offline on
// the finished clip and does not need the wait, but the delay is kept because it is the
// window in which a `mute` voids a pending clip via the generation counter: preserving
// it preserves the exact cancellation-across-a-pause timing of the contract.
const EMIT_DELAY: Duration = Duration::from_millis(700);

/// State shared between the audio thread, the capture callback and the delayed-emit
/// threads. `running` is the gate (true only between `listen` and `mute`); `gen` is
/// bumped on every `mute` so a clip scheduled before the pause is not emitted after it
/// (listen.swift:189, 232; contract section 4 "late emit and cancellation").
pub struct Shared {
    pub running: AtomicBool,
    pub gen: AtomicU64,
}

impl Shared {
    pub fn new() -> Self {
        Shared {
            running: AtomicBool::new(false),
            gen: AtomicU64::new(0),
        }
    }
}

// ----------------------------- the speech-score backend -----------------------------

/// A per-clip speech confidence. `score` returns None when the backend cannot decide,
/// which the caller turns into a negative `speech` value (keep, do not drop).
pub trait SpeechScorer: Send {
    /// `samples` is the whole clip as 16 kHz mono f32 in [-1, 1].
    fn score(&mut self, samples: &[f32]) -> Option<f64>;
}

/// Default backend: Google's WebRTC VAD over 30 ms frames, with an energy pre-gate.
/// The score is the fraction of frames the VAD calls voiced. This is a substitute for
/// Apple's speech-vs-noise confidence and its native scale differs, so the 0.5 cut in
/// session.py (MIN_SPEECH, session.py:29) needs empirical calibration against real
/// speech and noise clips (see README "VAD calibration"). The reduction is kept simple
/// on purpose; the contract pins the number's meaning at 0.5, not the formula.
pub struct WebRtcScorer {
    vad: webrtc_vad::Vad,
}

// webrtc_vad::Vad wraps a raw pointer to a C VAD instance and so is not auto-Send.
// The scorer only ever lives inside the Segmenter, which is reached exclusively through
// an Arc<Mutex<Segmenter>>: every call to `score` happens while that mutex is held, so
// the Vad is never touched from two threads at once. Asserting Send is therefore sound.
unsafe impl Send for WebRtcScorer {}

impl WebRtcScorer {
    pub fn new() -> Self {
        // Rate16kHz matches our fixed clip rate. Aggressive mode leans toward calling
        // marginal frames non-speech, which helps keep typing and room noise below the
        // 0.5 cut; retune the mode if calibration says so.
        let vad = webrtc_vad::Vad::new_with_rate_and_mode(
            webrtc_vad::SampleRate::Rate16kHz,
            webrtc_vad::VadMode::Aggressive,
        );
        WebRtcScorer { vad }
    }
}

impl SpeechScorer for WebRtcScorer {
    fn score(&mut self, samples: &[f32]) -> Option<f64> {
        if samples.len() < FRAME {
            return None; // nothing to decide on
        }
        let mut voiced = 0usize;
        let mut total = 0usize;
        // 30 ms frames (480 samples at 16 kHz), exactly the size webrtc-vad accepts.
        for chunk in samples.chunks_exact(FRAME) {
            let pcm: Vec<i16> = chunk
                .iter()
                .map(|&x| (x.clamp(-1.0, 1.0) * 32767.0) as i16)
                .collect();
            total += 1;
            // is_voice_segment returns Err only on a bad frame length, which cannot
            // happen here (chunks_exact guarantees 480). Treat any error as not voiced.
            if self.vad.is_voice_segment(&pcm).unwrap_or(false) {
                voiced += 1;
            }
        }
        if total == 0 {
            return None;
        }
        Some(voiced as f64 / total as f64)
    }
}

/// Choose the speech-score backend. Default is WebRTC. With the `silero` feature built
/// in and VA_LISTEN_SILERO_MODEL pointing at a Silero ONNX file, Silero is used instead.
pub fn default_scorer() -> Box<dyn SpeechScorer> {
    #[cfg(feature = "silero")]
    {
        if let Ok(path) = std::env::var("VA_LISTEN_SILERO_MODEL") {
            match silero::SileroScorer::new(&path) {
                Ok(s) => return Box::new(s),
                Err(e) => emit_error(&format!("silero load failed, using webrtc vad: {}", e)),
            }
        }
    }
    Box::new(WebRtcScorer::new())
}

// --------------------------------- the segmenter ------------------------------------

/// A verbatim port of listen.swift's Segmenter (listen.swift:76-178). One instance per
/// mic session; `feed` is called with 480-sample frames in order.
pub struct Segmenter {
    pos: usize,          // samples fed since the mic opened
    clip_start: i64,     // sample index where the current clip began
    floor: f32,          // adaptive noise floor
    history: Vec<f32>,   // last ~5 s of frame RMS; floor is their 10th percentile
    warm: usize,         // frames since open; the first ~0.4 s only learns the room
    ring: Vec<Vec<f32>>, // preroll ring buffer
    clip: Vec<Vec<f32>>, // frames of the utterance in progress
    in_speech: bool,
    loud_run: usize,
    quiet_run: usize,
    voiced: usize,
    count: u64, // per-process clip counter, starts at 1 on first write

    out_dir: PathBuf,
    pid: u32,
    shared: Arc<Shared>,
    scorer: Box<dyn SpeechScorer>,
}

impl Segmenter {
    pub fn new(
        out_dir: PathBuf,
        pid: u32,
        shared: Arc<Shared>,
        scorer: Box<dyn SpeechScorer>,
    ) -> Self {
        Segmenter {
            pos: 0,
            clip_start: 0,
            floor: 0.003,
            history: Vec::new(),
            warm: 0,
            ring: Vec::new(),
            clip: Vec::new(),
            in_speech: false,
            loud_run: 0,
            quiet_run: 0,
            voiced: 0,
            count: 0,
            out_dir,
            pid,
            shared,
            scorer,
        }
    }

    /// True if an utterance is in progress; the audio thread reads this on `mute` to
    /// decide whether to emit a closing {"speaking": false} (listen.swift:235).
    pub fn in_speech(&self) -> bool {
        self.in_speech
    }

    /// Clear the per-utterance state but keep the learned room floor (listen.swift:90-92).
    pub fn reset(&mut self) {
        self.ring.clear();
        self.clip.clear();
        self.in_speech = false;
        self.loud_run = 0;
        self.quiet_run = 0;
        self.voiced = 0;
    }

    /// A full restart for a fresh mic session (listen.swift:94): also forget the room.
    pub fn restart(&mut self) {
        self.reset();
        self.history.clear();
        self.warm = 0;
        self.pos = 0;
    }

    fn learn(&mut self, rms: f32) {
        self.history.push(rms);
        if self.history.len() > 166 {
            self.history.remove(0);
        }
        if self.history.len() % 5 == 0 || self.history.len() < 20 {
            let mut sorted = self.history.clone();
            sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            // 10th percentile, floored at 0.0005 (listen.swift:101).
            self.floor = sorted[sorted.len() / 10].max(0.0005);
        }
    }

    /// Feed one 480-sample frame. Ported from listen.swift:105-141.
    pub fn feed(&mut self, f: Vec<f32>) {
        let mut sum: f32 = 0.0;
        for &x in &f {
            sum += x * x;
        }
        let rms = (sum / f.len() as f32).sqrt();
        self.pos += f.len();
        self.learn(rms);
        self.warm += 1;

        // The first ~0.4 s only learns the room; keep filling the preroll ring.
        if self.warm < 14 {
            self.ring.push(f);
            if self.ring.len() > PREROLL {
                self.ring.remove(0);
            }
            return;
        }

        if !self.in_speech {
            let loud = rms > (self.floor * 2.5).max(MIN_LOUD);
            self.loud_run = if loud { self.loud_run + 1 } else { 0 };
            self.ring.push(f);
            if self.ring.len() > PREROLL {
                self.ring.remove(0);
            }
            if self.loud_run >= START_RUN {
                self.in_speech = true;
                self.clip = std::mem::take(&mut self.ring);
                self.clip_start = self.pos as i64 - (self.clip.len() * FRAME) as i64;
                self.ring = Vec::new();
                self.voiced = self.loud_run;
                self.quiet_run = 0;
                emit_speaking(true);
            }
            return;
        }

        self.clip.push(f);
        // Hysteresis: easier to stay in speech than to start it (listen.swift:131).
        let voice = rms > (self.floor * 1.6).max(MIN_LOUD * 0.7);
        if voice {
            self.voiced += 1;
            self.quiet_run = 0;
        } else {
            self.quiet_run += 1;
        }

        if self.quiet_run >= END_RUN || self.clip.len() >= MAX_FRAMES {
            // Keep ~0.2 s of the trailing quiet (listen.swift:134): drop (quietRun - 7).
            let drop_tail = self.quiet_run.saturating_sub(7);
            let keep = self.clip.len().saturating_sub(drop_tail);
            let frames: Vec<Vec<f32>> = self.clip[..keep].to_vec();
            let enough = self.voiced >= MIN_VOICED;
            let secs = (frames.len() * FRAME) as f64 / RATE;
            let _ = self.clip_start; // placed on the clock like listen.swift; unused offline
            self.reset();
            emit_speaking(false);
            if enough {
                self.write(frames, secs);
            }
        }
    }

    /// Write a saved utterance and schedule its (gated) emit. Ported from
    /// listen.swift:143-177, with the SoundAnalysis call replaced by `self.scorer`.
    fn write(&mut self, frames: Vec<Vec<f32>>, secs: f64) {
        self.count += 1;
        let fname = format!("clip-{}-{}.wav", self.pid, self.count);
        let path = self.out_dir.join(&fname);

        // Score the finished clip now (cheap). None -> emit -1 ("keep when unsure").
        let score = {
            let mut flat: Vec<f32> = Vec::with_capacity(frames.len() * FRAME);
            for fr in &frames {
                flat.extend_from_slice(fr);
            }
            self.scorer.score(&flat)
        };
        let speech = score.map(|v| v.clamp(0.0, 1.0)).unwrap_or(-1.0);

        match wav::write_pcm16(&path, &frames) {
            Ok(()) => {
                // Capture the generation now; emit only if the session is still this
                // same live one after the delay, otherwise delete the file silently.
                let g = self.shared.gen.load(Ordering::SeqCst);
                let shared = self.shared.clone();
                let path_str = path.to_string_lossy().into_owned();
                let path_buf = path.clone();
                std::thread::spawn(move || {
                    std::thread::sleep(EMIT_DELAY);
                    let live = shared.running.load(Ordering::SeqCst)
                        && shared.gen.load(Ordering::SeqCst) == g;
                    if live {
                        emit_clip(&path_str, secs, speech);
                    } else {
                        // A clip from before a pause: discard, no event (listen.swift:168).
                        let _ = std::fs::remove_file(&path_buf);
                    }
                });
            }
            Err(e) => emit_error(&format!("couldn't save a clip: {}", e)),
        }
    }
}

// --------------------------- optional Silero ONNX backend ---------------------------

#[cfg(feature = "silero")]
mod silero {
    //! Opt-in Silero VAD backend. Built only with `--features silero` and used only when
    //! VA_LISTEN_SILERO_MODEL points at a Silero v4/v5 ONNX file. Silero emits a per-window
    //! speech probability in [0, 1] already, so it needs no rescaling to the 0.5 cut, only
    //! calibration confirmation. This code is not exercised by the default build; the ort
    //! API surface may need a minor adjustment against the exact ort release chosen.

    use super::{SpeechScorer, FRAME, RATE};

    pub struct SileroScorer {
        session: ort::session::Session,
        // Silero keeps a recurrent state between windows; reset per clip.
        state: ndarray::Array3<f32>,
    }

    impl SileroScorer {
        pub fn new(model_path: &str) -> Result<Self, String> {
            let session = ort::session::Session::builder()
                .map_err(|e| e.to_string())?
                .commit_from_file(model_path)
                .map_err(|e| e.to_string())?;
            Ok(SileroScorer {
                session,
                state: ndarray::Array3::<f32>::zeros((2, 1, 128)),
            })
        }
    }

    impl SpeechScorer for SileroScorer {
        fn score(&mut self, samples: &[f32]) -> Option<f64> {
            if samples.len() < FRAME {
                return None;
            }
            // Silero v5 wants 512-sample windows at 16 kHz.
            const WIN: usize = 512;
            self.state.fill(0.0);
            let sr = ndarray::Array1::from(vec![RATE as i64]);
            let mut probs: Vec<f32> = Vec::new();

            for chunk in samples.chunks(WIN) {
                let mut buf = vec![0.0f32; WIN];
                buf[..chunk.len()].copy_from_slice(chunk);
                let input = ndarray::Array2::from_shape_vec((1, WIN), buf).ok()?;

                let outputs = self
                    .session
                    .run(ort::inputs![
                        "input" => ort::value::Value::from_array(input).ok()?,
                        "sr" => ort::value::Value::from_array(sr.clone()).ok()?,
                        "state" => ort::value::Value::from_array(self.state.clone()).ok()?,
                    ])
                    .ok()?;

                // Window speech probability.
                let out = outputs.get("output")?;
                let (_shape, data) = out.try_extract_raw_tensor::<f32>().ok()?;
                if let Some(&p) = data.first() {
                    probs.push(p);
                }
                // Carry the recurrent state forward.
                if let Some(state_out) = outputs.get("stateN") {
                    if let Ok((_s, sdata)) = state_out.try_extract_raw_tensor::<f32>() {
                        if sdata.len() == self.state.len() {
                            self.state = ndarray::Array3::from_shape_vec(
                                (2, 1, 128),
                                sdata.to_vec(),
                            )
                            .ok()?;
                        }
                    }
                }
            }

            if probs.is_empty() {
                return None;
            }
            // Same blend shape as listen.swift's SpeechScore.score (listen.swift:70):
            // half the peak window, half the mean window.
            let max = probs.iter().cloned().fold(f32::MIN, f32::max);
            let mean = probs.iter().sum::<f32>() / probs.len() as f32;
            Some((0.5 * max + 0.5 * mean) as f64)
        }
    }
}
