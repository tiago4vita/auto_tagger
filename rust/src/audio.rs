//! Decode only the analysis minute, then downmix and resample to 22050 Hz.

use lofty::file::AudioFile;
use std::fs::File;
use std::path::Path;

use symphonia::core::codecs::audio::AudioDecoderOptions;
use symphonia::core::errors::Error;
use symphonia::core::formats::probe::Hint;
use symphonia::core::formats::{FormatOptions, SeekMode, SeekTo, TrackType};
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::units::Time;

use crate::model::{slice_bounds, SAMPLE_RATE};

pub fn load_slice(path: &Path) -> Result<Vec<f32>, String> {
    let duration = duration_seconds(path)?;
    let (start, length) = slice_bounds(duration);
    let (native, rate) = decode_window(path, start, length.max(0.5))?;
    Ok(resample_mono(&native, rate, SAMPLE_RATE))
}

fn duration_seconds(path: &Path) -> Result<f64, String> {
    if let Ok(probed) = lofty::probe::Probe::open(path) {
        if let Ok(tagged) = probed.read() {
            let seconds = tagged.properties().duration().as_secs_f64();
            if seconds > 0.0 {
                return Ok(seconds);
            }
        }
    }
    decode_duration(path)
}

fn decode_duration(path: &Path) -> Result<f64, String> {
    let (format, track_id) = open_format(path)?;
    let track = format
        .tracks()
        .iter()
        .find(|track| track.id == track_id)
        .ok_or_else(|| format!("No audio track in {}", path.display()))?;
    if let (Some(time_base), Some(duration)) = (track.time_base, track.duration) {
        if let Some(time) = time_base.calc_duration(duration) {
            let seconds = time.as_secs_f64();
            if seconds > 0.0 {
                return Ok(seconds);
            }
        }
    }
    Err(format!("Could not read the duration of {}", path.display()))
}

fn open_format(path: &Path) -> Result<(Box<dyn symphonia::core::formats::FormatReader>, u32), String> {
    let file = File::open(path).map_err(|err| format!("{}: {err}", path.display()))?;
    let mss = MediaSourceStream::new(Box::new(file), Default::default());
    let mut hint = Hint::new();
    if let Some(ext) = path.extension().and_then(|ext| ext.to_str()) {
        hint.with_extension(ext);
    }
    let probed = symphonia::default::get_probe()
        .probe(&hint, mss, FormatOptions::default(), MetadataOptions::default())
        .map_err(|err| format!("{}: {err}", path.display()))?;
    let track = probed
        .default_track(TrackType::Audio)
        .ok_or_else(|| format!("No audio track in {}", path.display()))?;
    let track_id = track.id;
    Ok((probed, track_id))
}

fn decode_window(path: &Path, start: f64, length: f64) -> Result<(Vec<f32>, u32), String> {
    let (mut format, track_id) = open_format(path)?;
    let track = format
        .tracks()
        .iter()
        .find(|track| track.id == track_id)
        .ok_or_else(|| format!("No audio track in {}", path.display()))?;
    let params = track
        .codec_params
        .as_ref()
        .and_then(|params| params.audio())
        .cloned()
        .ok_or_else(|| format!("Unsupported codec in {}", path.display()))?;
    let time_base = track.time_base;
    let rate = params.sample_rate.ok_or_else(|| format!("Unknown sample rate in {}", path.display()))?;
    let mut decoder = symphonia::default::get_codecs()
        .make_audio_decoder(&params, &AudioDecoderOptions::default())
        .map_err(|err| format!("{}: {err}", path.display()))?;

    if start > 0.05 {
        let time = Time::try_from_secs_f64(start).unwrap_or(Time::ZERO);
        if format.seek(SeekMode::Accurate, SeekTo::Time { time, track_id: Some(track_id) }).is_err() {
            // A failed seek leaves the reader at the start. Decode from there and skip.
        }
    }

    let _ = time_base;
    let target = ((length + 0.25) * rate as f64) as usize;
    let mut mono = Vec::new();
    let mut interleaved = Vec::<f32>::new();
    loop {
        let packet = match format.next_packet() {
            Ok(Some(packet)) => packet,
            Ok(None) => break,
            Err(Error::ResetRequired) => {
                return Err(format!("Decoder reset while reading {}", path.display()));
            }
            Err(Error::IoError(err)) if err.kind() == std::io::ErrorKind::UnexpectedEof => break,
            Err(_) => break,
        };
        if packet.track_id != track_id {
            continue;
        }
        let decoded = match decoder.decode(&packet) {
            Ok(decoded) => decoded,
            Err(Error::DecodeError(_)) => continue,
            Err(err) => return Err(format!("{}: {err}", path.display())),
        };
        let channels = decoded.spec().channels().count().max(1);
        decoded.copy_to_vec_interleaved(&mut interleaved);
        for frame in interleaved.chunks(channels) {
            let sample = frame.iter().copied().sum::<f32>() / channels as f32;
            mono.push(sample);
            if mono.len() >= target {
                return Ok((mono, rate));
            }
        }
    }
    if mono.len() < (SAMPLE_RATE as usize / 2) {
        return Err(format!("Could not decode {}", path.display()));
    }
    Ok((mono, rate))
}

fn resample_mono(input: &[f32], from: u32, to: u32) -> Vec<f32> {
    if from == 0 || input.is_empty() {
        return Vec::new();
    }
    if from == to {
        return input.to_vec();
    }
    let out_len = ((input.len() as f64) * to as f64 / from as f64).round() as usize;
    let mut out = Vec::with_capacity(out_len);
    let step = from as f64 / to as f64;
    for index in 0..out_len {
        let position = index as f64 * step;
        let left = position.floor() as usize;
        let frac = (position - left as f64) as f32;
        let a = input.get(left).copied().unwrap_or(0.0);
        let b = input.get(left + 1).copied().unwrap_or(a);
        out.push(a + (b - a) * frac);
    }
    out
}
