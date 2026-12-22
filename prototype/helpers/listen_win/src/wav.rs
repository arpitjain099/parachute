//! Canonical 44-byte-header PCM WAV writer.
//!
//! Byte for byte the same container the macOS listener writes (listen.swift:143-158),
//! because the downstream transcriber (session.py handy_transcribe, session.py:62-73)
//! opens these files directly:
//!
//!   RIFF/WAVE, PCM integer (format tag 1), 1 channel (mono), 16000 Hz,
//!   byte rate 32000, block align 2, 16 bits per sample.
//!   Samples: signed 16-bit little-endian, clamped to [-1, 1] then scaled by 32767.

use std::fs::File;
use std::io::{self, BufWriter, Write};
use std::path::Path;

use crate::vad::RATE;

/// Write the clip frames (each a Vec of f32 in [-1, 1]) to `path` as a standard
/// 16 kHz mono 16-bit little-endian PCM WAV.
pub fn write_pcm16(path: &Path, frames: &[Vec<f32>]) -> io::Result<()> {
    // Build the sample payload first so we know the data chunk length.
    let sample_count: usize = frames.iter().map(|f| f.len()).sum();
    let data_len = sample_count * 2; // 16-bit
    let mut pcm = Vec::with_capacity(data_len);
    for f in frames {
        for &x in f {
            // Clamp to [-1, 1] then scale, exactly as listen.swift:149.
            let v = (x.clamp(-1.0, 1.0) * 32767.0) as i16;
            pcm.extend_from_slice(&v.to_le_bytes());
        }
    }

    let f = File::create(path)?;
    let mut w = BufWriter::new(f);

    let rate: u32 = RATE as u32; // 16000
    let byte_rate: u32 = rate * 2; // mono * 16-bit = 2 bytes/sample
    let riff_len: u32 = 36 + data_len as u32;

    // RIFF header
    w.write_all(b"RIFF")?;
    w.write_all(&riff_len.to_le_bytes())?;
    w.write_all(b"WAVE")?;

    // fmt chunk (16 bytes)
    w.write_all(b"fmt ")?;
    w.write_all(&16u32.to_le_bytes())?;
    w.write_all(&1u16.to_le_bytes())?; // PCM integer
    w.write_all(&1u16.to_le_bytes())?; // mono
    w.write_all(&rate.to_le_bytes())?; // 16000
    w.write_all(&byte_rate.to_le_bytes())?; // 32000
    w.write_all(&2u16.to_le_bytes())?; // block align
    w.write_all(&16u16.to_le_bytes())?; // bits per sample

    // data chunk
    w.write_all(b"data")?;
    w.write_all(&(data_len as u32).to_le_bytes())?;
    w.write_all(&pcm)?;

    w.flush()?;
    Ok(())
}
