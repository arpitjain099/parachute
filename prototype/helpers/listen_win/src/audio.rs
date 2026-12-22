//! Microphone capture with cpal, resampled to 16 kHz mono, fed to the segmenter.
//!
//! Mirrors the Mic class in listen.swift:180-301: the mic is open only between `listen`
//! and `mute`, all captured audio is converted to 16 kHz mono f32, cut into 480-sample
//! frames and handed to the segmenter, and a gate (`running`) drops any audio captured
//! around a pause so no clip is segmented or emitted after `mute`.
//!
//! cpal's Stream is !Send, so it must be built and dropped on one thread. This module
//! runs a dedicated audio thread that owns the current Stream and reacts to Listen /
//! Mute / Quit commands sent over a channel from the stdin reader.

use std::sync::atomic::Ordering;
use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, Mutex};

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::SampleFormat;

use crate::protocol::{emit_error, emit_mic, emit_speaking};
use crate::vad::{Segmenter, Shared, FRAME, RATE};

/// Commands the stdin reader sends to the audio thread.
pub enum Cmd {
    Listen,
    Mute,
    Quit,
}

/// Start the audio thread and return the channel to drive it. The thread owns the live
/// Stream; building and dropping it there keeps the !Send Stream on a single thread.
pub fn spawn(shared: Arc<Shared>, seg: Arc<Mutex<Segmenter>>) -> Sender<Cmd> {
    let (tx, rx) = mpsc::channel::<Cmd>();
    std::thread::Builder::new()
        .name("va-listen-audio".into())
        .spawn(move || {
            let mut stream: Option<cpal::Stream> = None;
            while let Ok(cmd) = rx.recv() {
                match cmd {
                    Cmd::Listen => {
                        if stream.is_some() {
                            continue; // idempotent: a second listen is harmless (listen.swift:194)
                        }
                        // Fresh segmenter, then open the gate, then start the stream.
                        {
                            let mut g = seg.lock().unwrap_or_else(|e| e.into_inner());
                            g.restart();
                        }
                        shared.running.store(true, Ordering::SeqCst);
                        match build_stream(shared.clone(), seg.clone()) {
                            Ok(s) => match s.play() {
                                Ok(()) => {
                                    stream = Some(s);
                                    emit_mic(true);
                                }
                                Err(e) => {
                                    shared.running.store(false, Ordering::SeqCst);
                                    emit_error(&format!(
                                        "couldn't open the microphone: {}",
                                        e
                                    ));
                                }
                            },
                            Err(e) => {
                                shared.running.store(false, Ordering::SeqCst);
                                emit_error(&e);
                            }
                        }
                    }
                    Cmd::Mute => {
                        if stream.is_none() {
                            continue; // idempotent: a second mute is harmless (listen.swift:223)
                        }
                        // Shut the gate and void any pending clip before tearing down,
                        // so no buffer already queued is segmented after mute
                        // (listen.swift:229-232).
                        shared.running.store(false, Ordering::SeqCst);
                        shared.gen.fetch_add(1, Ordering::SeqCst);
                        stream = None; // drop stops capture and closes the mic
                        {
                            let mut g = seg.lock().unwrap_or_else(|e| e.into_inner());
                            if g.in_speech() {
                                emit_speaking(false);
                            }
                            g.restart();
                        }
                        emit_mic(false);
                    }
                    Cmd::Quit => {
                        // Close the mic cleanly, then end the whole process. This is the
                        // path taken on stdin EOF and on the `quit` word (listen.swift:343,
                        // 348); session.py relies on EOF at shutdown (contract section 1).
                        shared.running.store(false, Ordering::SeqCst);
                        shared.gen.fetch_add(1, Ordering::SeqCst);
                        drop(stream.take()); // close the mic before exiting (exit skips destructors)
                        emit_mic(false);
                        std::process::exit(0);
                    }
                }
            }
        })
        .expect("failed to spawn audio thread");
    tx
}

/// A small linear resampler: downmix to mono then resample to 16 kHz. Linear
/// interpolation is adequate for an energy VAD and a frame-rate speech VAD, and it
/// avoids pulling in an FFT resampler (and its dependency weight). It carries the last
/// input sample across callbacks so buffer boundaries do not click.
struct Resampler {
    ratio: f64, // input samples consumed per output sample (in_rate / 16000)
    pos: f64,   // fractional read position within the extended buffer
    prev: f32,  // last input sample from the previous callback
    primed: bool,
}

impl Resampler {
    fn new(in_rate: f64) -> Self {
        Resampler {
            ratio: in_rate / RATE,
            pos: 0.0,
            prev: 0.0,
            primed: false,
        }
    }

    /// Append the 16 kHz output for this block of mono input into `out`.
    fn process(&mut self, mono: &[f32], out: &mut Vec<f32>) {
        if mono.is_empty() {
            return;
        }
        if !self.primed {
            // First block: read directly from mono, no carried sample yet.
            self.primed = true;
            self.pos = 0.0;
            let vlen = mono.len();
            while self.pos < (vlen - 1) as f64 {
                let i = self.pos.floor() as usize;
                let frac = (self.pos - i as f64) as f32;
                let a = mono[i];
                let b = mono[i + 1];
                out.push(a + (b - a) * frac);
                self.pos += self.ratio;
            }
            self.pos -= (vlen - 1) as f64;
            self.prev = mono[mono.len() - 1];
            return;
        }
        // Virtual buffer v where v[0] = prev (carried), v[k] = mono[k-1] for k >= 1.
        let vlen = mono.len() + 1;
        while self.pos < (vlen - 1) as f64 {
            let i = self.pos.floor() as usize;
            let frac = (self.pos - i as f64) as f32;
            let a = if i == 0 { self.prev } else { mono[i - 1] };
            let b = mono[i]; // v[i + 1] = mono[i]
            out.push(a + (b - a) * frac);
            self.pos += self.ratio;
        }
        self.pos -= (vlen - 1) as f64;
        self.prev = mono[mono.len() - 1];
    }
}

/// Build the input stream for the default device, converting whatever native format it
/// delivers to 16 kHz mono f32 frames and feeding the segmenter.
fn build_stream(
    shared: Arc<Shared>,
    seg: Arc<Mutex<Segmenter>>,
) -> Result<cpal::Stream, String> {
    const MIC_ERR: &str = "no microphone, or microphone access is off for this app";

    let host = cpal::default_host();
    let device = host.default_input_device().ok_or(MIC_ERR.to_string())?;
    let supported = device
        .default_input_config()
        .map_err(|_| MIC_ERR.to_string())?;
    let sample_format = supported.sample_format();
    let config: cpal::StreamConfig = supported.into();
    let in_rate = config.sample_rate.0 as f64;
    let channels = config.channels as usize;

    // Per-stream processing state, owned by the capture callback.
    let mut resampler = Resampler::new(in_rate);
    let mut mono_buf: Vec<f32> = Vec::new();
    let mut out_buf: Vec<f32> = Vec::new();
    let mut frame_acc: Vec<f32> = Vec::new();
    let shared_cb = shared.clone();
    let seg_cb = seg.clone();

    // The core path, shared by every sample format: it receives already-f32 mono-or-
    // multichannel interleaved samples, downmixes, resamples and feeds 480-sample frames.
    let mut process = move |samples: &[f32]| {
        // Gate: drop audio captured while muted (listen.swift:290).
        if !shared_cb.running.load(Ordering::SeqCst) {
            return;
        }
        mono_buf.clear();
        if channels <= 1 {
            mono_buf.extend_from_slice(samples);
        } else {
            for frame in samples.chunks(channels) {
                let s: f32 = frame.iter().copied().sum::<f32>() / channels as f32;
                mono_buf.push(s);
            }
        }
        out_buf.clear();
        resampler.process(&mono_buf, &mut out_buf);
        frame_acc.extend_from_slice(&out_buf);
        if frame_acc.len() >= FRAME {
            let mut g = seg_cb.lock().unwrap_or_else(|e| e.into_inner());
            while frame_acc.len() >= FRAME {
                let f: Vec<f32> = frame_acc.drain(..FRAME).collect();
                g.feed(f);
            }
        }
    };

    let err_fn = |e: cpal::StreamError| {
        // Include "microphone" so a device loss drops session.py to off (session.py:227).
        emit_error(&format!("microphone stream error: {}", e));
    };

    // Build per native sample format, converting each to f32 before `process`.
    let stream = match sample_format {
        SampleFormat::F32 => device.build_input_stream(
            &config,
            move |data: &[f32], _: &cpal::InputCallbackInfo| process(data),
            err_fn,
            None,
        ),
        SampleFormat::I16 => device.build_input_stream(
            &config,
            move |data: &[i16], _: &cpal::InputCallbackInfo| {
                let v: Vec<f32> = data.iter().map(|&s| s as f32 / 32768.0).collect();
                process(&v);
            },
            err_fn,
            None,
        ),
        SampleFormat::U16 => device.build_input_stream(
            &config,
            move |data: &[u16], _: &cpal::InputCallbackInfo| {
                let v: Vec<f32> = data
                    .iter()
                    .map(|&s| (s as f32 - 32768.0) / 32768.0)
                    .collect();
                process(&v);
            },
            err_fn,
            None,
        ),
        other => {
            return Err(format!(
                "unsupported microphone sample format {:?}",
                other
            ))
        }
    }
    .map_err(|e| format!("couldn't open the microphone: {}", e))?;

    Ok(stream)
}
