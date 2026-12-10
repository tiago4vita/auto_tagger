//! One-pass measurements on a mono 22050 Hz slice.
//!
//! Energy, bands, and phrasing follow the Python formulas. Onset, tempo, and
//! the harmonic split are the same ideas (spectral flux, autocorrelation,
//! median-filter HPSS) computed here instead of through librosa, so a library
//! of tracks stays in memory instead of spawning a Python process per file.

use rustfft::num_complex::Complex;
use rustfft::FftPlanner;

use crate::model::{Features, HOP, N_FFT, SAMPLE_RATE};
use crate::presets::spectrum_edges;

const MAJOR: [f64; 12] = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88];
const MINOR: [f64; 12] = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17];

pub fn analyze_samples(samples: &[f32]) -> Features {
    let mut y = samples.to_vec();
    if y.len() < N_FFT {
        y.resize(N_FFT, 0.0);
    }
    let (mag, frames, bins) = stft_mag(&y);
    let rms = frame_rms(&y, frames);
    let rms_mean = mean(&rms);
    let rms_std = std_dev(&rms, rms_mean);
    let rel_slope = relative_slope(&rms);
    let (low, high) = percentiles(&rms, 5.0, 95.0);
    let dynamic_range_db = 20.0 * ((high + 1e-9) / (low + 1e-9)).log10();

    let freqs: Vec<f64> = (0..bins).map(|bin| bin as f64 * SAMPLE_RATE as f64 / N_FFT as f64).collect();
    let centroid_frames = centroid_series(&mag, &freqs, frames, bins);
    let centroid = mean(&centroid_frames);
    let (phrase_volatility, pitch_volatility) = phrase_volatility(&rms, &centroid_frames);
    let bandwidth = mean(&bandwidth_series(&mag, &freqs, &centroid_frames, frames, bins));
    let contrast = spectral_contrast(&mag, &freqs, frames, bins);
    let flatness = mean(&flatness_series(&mag, frames, bins));

    let (harmonic_ratio, percussive_ratio, harm_mag, perc_mag) = hpss(&mag, frames, bins);
    let chroma = chroma_mean(&harm_mag, &freqs, frames, bins);
    let chroma_strength = chroma.iter().cloned().fold(0.0, f64::max) / (chroma.iter().sum::<f64>() + 1e-9);
    let majorness = best_profile(&chroma, &MAJOR);
    let minorness = best_profile(&chroma, &MINOR);

    let (sub_ratio, sub_continuity) = sub_bass(&mag, &freqs, frames, bins);
    let (mid_ratio, high_ratio) = band_shares(&mag, &freqs, frames, bins);
    let spec = spectrum_shares(&mag, &freqs, frames, bins);
    let hf_transient = high_frequency_flux(&mag, &freqs, frames, bins);
    let bass_env = low_band_envelope(&mag, &freqs, frames, bins);

    let onset_env = onset_strength(&perc_mag, frames, bins);
    let onset_mean = mean(&onset_env);
    let onset_crest = if onset_mean > 0.0 {
        percentile(&onset_env, 95.0) / (onset_mean + 1e-9)
    } else {
        1.0
    };
    let onset_times = percussive_onsets(&onset_env);
    let seconds = (y.len() as f64 / SAMPLE_RATE as f64).max(1e-6);
    let onset_density = onset_times.len() as f64 / seconds;

    let (mut bpm, mut beat_regularity, mut syncopation, clarity, beats) = groove(&onset_env);
    let bass_offbeat = syncopation_of(&bass_env, &beats);
    let intervals = intervals_of(&onset_times);
    let mut swing = swing_index(&intervals);
    let mut ioi_entropy = interval_entropy(&intervals);
    if onset_times.len() < 4 {
        bpm = 0.0;
        beat_regularity = 0.0;
        syncopation = 0.5;
        swing = 0.0;
        ioi_entropy = 0.0;
    }

    Features {
        bpm: finite(bpm, 0.0),
        rms_mean: finite(rms_mean, 0.0),
        rms_std: finite(rms_std, 0.0),
        rel_slope: finite(rel_slope, 0.0),
        dynamic_range_db: finite(dynamic_range_db, 0.0),
        onset_mean: finite(onset_mean, 0.0),
        onset_density: finite(onset_density, 0.0),
        onset_crest: finite(onset_crest, 1.0),
        centroid: finite(centroid, 0.0),
        bandwidth: finite(bandwidth, 0.0),
        contrast: finite(contrast, 0.0),
        flatness: finite(flatness, 0.0),
        harmonic_ratio: finite(harmonic_ratio, 0.5),
        chroma_strength: finite(chroma_strength, 0.0),
        majorness: finite(majorness, 0.0),
        minorness: finite(minorness, 0.0),
        sub_ratio: finite(sub_ratio, 0.0),
        sub_continuity: finite(sub_continuity, 0.0),
        beat_regularity: finite(beat_regularity, 0.0).clamp(0.0, 1.0),
        syncopation: finite(syncopation, 0.5).clamp(0.0, 1.0),
        swing: finite(swing, 0.0).clamp(0.0, 1.0),
        ioi_entropy: finite(ioi_entropy, 0.0).clamp(0.0, 1.0),
        hf_transient: finite(hf_transient, 0.0),
        mid_ratio: finite(mid_ratio, 0.0),
        high_ratio: finite(high_ratio, 0.0),
        percussive_ratio: finite(percussive_ratio, 0.5).clamp(0.0, 1.0),
        tempogram_clarity: finite(clarity, 1.0),
        spec: spec.map(|value| finite(value, 0.0)),
        phrase_volatility: finite(phrase_volatility, 0.0).clamp(0.0, 2.0),
        pitch_volatility: finite(pitch_volatility, 0.0).clamp(0.0, 2.0),
        bass_offbeat: finite(bass_offbeat, 0.5).clamp(0.0, 1.0),
    }
}

fn finite(value: f64, default: f64) -> f64 {
    if value.is_finite() { value } else { default }
}

fn stft_mag(y: &[f32]) -> (Vec<f32>, usize, usize) {
    let pad = N_FFT / 2;
    let padded_len = y.len() + 2 * pad;
    let frames = (padded_len - N_FFT) / HOP + 1;
    let bins = N_FFT / 2 + 1;
    let mut mag = vec![0.0f32; frames * bins];
    let mut planner = FftPlanner::<f32>::new();
    let fft = planner.plan_fft_forward(N_FFT);
    let mut buffer = vec![Complex::new(0.0, 0.0); N_FFT];
    let window: Vec<f32> = (0..N_FFT)
        .map(|i| 0.5 - 0.5 * (2.0 * std::f32::consts::PI * i as f32 / (N_FFT as f32 - 1.0)).cos())
        .collect();
    for frame in 0..frames {
        let start = frame * HOP;
        for i in 0..N_FFT {
            let index = start as isize + i as isize - pad as isize;
            let sample = if index >= 0 && (index as usize) < y.len() { y[index as usize] } else { 0.0 };
            buffer[i] = Complex::new(sample * window[i], 0.0);
        }
        fft.process(&mut buffer);
        for bin in 0..bins {
            mag[frame * bins + bin] = buffer[bin].norm();
        }
    }
    (mag, frames, bins)
}

fn frame_rms(y: &[f32], frames: usize) -> Vec<f64> {
    let pad = N_FFT / 2;
    let mut rms = Vec::with_capacity(frames);
    for frame in 0..frames {
        let start = frame * HOP;
        let mut energy = 0.0f64;
        for i in 0..N_FFT {
            let index = start as isize + i as isize - pad as isize;
            let sample = if index >= 0 && (index as usize) < y.len() { y[index as usize] as f64 } else { 0.0 };
            energy += sample * sample;
        }
        rms.push((energy / N_FFT as f64).sqrt());
    }
    rms
}

fn mean(values: &[f64]) -> f64 {
    if values.is_empty() {
        0.0
    } else {
        values.iter().sum::<f64>() / values.len() as f64
    }
}

fn std_dev(values: &[f64], center: f64) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    let var = values.iter().map(|value| (value - center).powi(2)).sum::<f64>() / values.len() as f64;
    var.sqrt()
}

fn relative_slope(rms: &[f64]) -> f64 {
    if rms.len() < 2 {
        return 0.0;
    }
    let n = rms.len() as f64;
    let mut sum_x = 0.0;
    let mut sum_y = 0.0;
    let mut sum_xy = 0.0;
    let mut sum_xx = 0.0;
    for (index, value) in rms.iter().enumerate() {
        let x = index as f64;
        sum_x += x;
        sum_y += value;
        sum_xy += x * value;
        sum_xx += x * x;
    }
    let denom = n * sum_xx - sum_x * sum_x;
    if denom.abs() < 1e-12 {
        return 0.0;
    }
    let per_frame = (n * sum_xy - sum_x * sum_y) / denom;
    let per_second = per_frame * (SAMPLE_RATE as f64 / HOP as f64);
    per_second / (mean(rms) + 1e-9)
}

fn percentile(values: &[f64], pct: f64) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    let mut sorted = values.to_vec();
    sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let index = ((pct / 100.0) * (sorted.len() - 1) as f64).round() as usize;
    sorted[index.min(sorted.len() - 1)]
}

fn percentiles(values: &[f64], low: f64, high: f64) -> (f64, f64) {
    (percentile(values, low), percentile(values, high))
}

fn centroid_series(mag: &[f32], freqs: &[f64], frames: usize, bins: usize) -> Vec<f64> {
    (0..frames)
        .map(|frame| {
            let mut weight = 0.0;
            let mut total = 0.0;
            for bin in 0..bins {
                let value = mag[frame * bins + bin] as f64;
                weight += freqs[bin] * value;
                total += value;
            }
            if total > 0.0 { weight / total } else { 0.0 }
        })
        .collect()
}

fn bandwidth_series(mag: &[f32], freqs: &[f64], centroid: &[f64], frames: usize, bins: usize) -> Vec<f64> {
    (0..frames)
        .map(|frame| {
            let mut moment = 0.0;
            let mut total = 0.0;
            for bin in 0..bins {
                let value = mag[frame * bins + bin] as f64;
                let delta = freqs[bin] - centroid[frame];
                moment += value * delta * delta;
                total += value;
            }
            if total > 0.0 { (moment / total).sqrt() } else { 0.0 }
        })
        .collect()
}

fn flatness_series(mag: &[f32], frames: usize, bins: usize) -> Vec<f64> {
    (0..frames)
        .map(|frame| {
            let mut log_sum = 0.0;
            let mut arith = 0.0;
            let used = (bins - 1).max(1);
            for bin in 1..bins {
                let value = (mag[frame * bins + bin] as f64).max(1e-10);
                log_sum += value.ln();
                arith += value;
            }
            let geometric = (log_sum / used as f64).exp();
            geometric / (arith / used as f64)
        })
        .collect()
}

fn spectral_contrast(mag: &[f32], freqs: &[f64], frames: usize, bins: usize) -> f64 {
    let mut edges = vec![200.0f64];
    while *edges.last().unwrap() * 2.0 < SAMPLE_RATE as f64 / 2.0 && edges.len() < 7 {
        edges.push(edges.last().unwrap() * 2.0);
    }
    if edges.len() < 2 {
        return 0.0;
    }
    let mut contrasts = Vec::new();
    for frame in 0..frames {
        for pair in edges.windows(2) {
            let mut values = Vec::new();
            for bin in 0..bins {
                if freqs[bin] >= pair[0] && freqs[bin] < pair[1] {
                    values.push(mag[frame * bins + bin] as f64);
                }
            }
            if values.len() < 4 {
                continue;
            }
            values.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
            let valley = values[values.len() / 5].max(1e-10);
            let peak = values[values.len() - 1].max(1e-10);
            contrasts.push(20.0 * (peak / valley).log10());
        }
    }
    mean(&contrasts)
}

fn hpss(mag: &[f32], frames: usize, bins: usize) -> (f64, f64, Vec<f32>, Vec<f32>) {
    let kernel = 31;
    let harmonic = median_time(mag, frames, bins, kernel);
    let percussive = median_freq(mag, frames, bins, kernel);
    let mut harm = vec![0.0f32; mag.len()];
    let mut perc = vec![0.0f32; mag.len()];
    let mut harm_energy = 0.0f64;
    let mut perc_energy = 0.0f64;
    for index in 0..mag.len() {
        let h = harmonic[index] as f64;
        let p = percussive[index] as f64;
        let mask = h / (h + p + 1e-9);
        let hv = mag[index] * mask as f32;
        let pv = mag[index] * (1.0 - mask) as f32;
        harm[index] = hv;
        perc[index] = pv;
        harm_energy += (hv as f64) * (hv as f64);
        perc_energy += (pv as f64) * (pv as f64);
    }
    let total = harm_energy + perc_energy + 1e-9;
    (harm_energy / total, perc_energy / total, harm, perc)
}

fn median_time(mag: &[f32], frames: usize, bins: usize, kernel: usize) -> Vec<f32> {
    let radius = kernel / 2;
    let mut out = vec![0.0f32; mag.len()];
    let mut window = Vec::with_capacity(kernel);
    for bin in 0..bins {
        for frame in 0..frames {
            window.clear();
            let start = frame.saturating_sub(radius);
            let end = (frame + radius + 1).min(frames);
            for time in start..end {
                window.push(mag[time * bins + bin]);
            }
            out[frame * bins + bin] = median_nth(&mut window);
        }
    }
    out
}

fn median_freq(mag: &[f32], frames: usize, bins: usize, kernel: usize) -> Vec<f32> {
    let radius = kernel / 2;
    let mut out = vec![0.0f32; mag.len()];
    let mut window = Vec::with_capacity(kernel);
    for frame in 0..frames {
        for bin in 0..bins {
            window.clear();
            let start = bin.saturating_sub(radius);
            let end = (bin + radius + 1).min(bins);
            for freq in start..end {
                window.push(mag[frame * bins + freq]);
            }
            out[frame * bins + bin] = median_nth(&mut window);
        }
    }
    out
}

fn median_nth(window: &mut [f32]) -> f32 {
    if window.is_empty() {
        return 0.0;
    }
    let mid = window.len() / 2;
    window.select_nth_unstable_by(mid, |a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    window[mid]
}

fn chroma_mean(harm: &[f32], freqs: &[f64], frames: usize, bins: usize) -> [f64; 12] {
    let mut chroma = [0.0; 12];
    let mut count = 0.0;
    for frame in 0..frames {
        let mut frame_chroma = [0.0; 12];
        for bin in 1..bins {
            let freq = freqs[bin];
            if freq < 40.0 {
                continue;
            }
            let midi = 12.0 * (freq / 440.0).log2() + 69.0;
            let class = midi.round().rem_euclid(12.0) as usize;
            frame_chroma[class] += harm[frame * bins + bin] as f64;
        }
        let norm = frame_chroma.iter().sum::<f64>() + 1e-9;
        for class in 0..12 {
            chroma[class] += frame_chroma[class] / norm;
        }
        count += 1.0;
    }
    if count > 0.0 {
        for class in &mut chroma {
            *class /= count;
        }
    }
    chroma
}

fn best_profile(chroma: &[f64; 12], profile: &[f64; 12]) -> f64 {
    let chroma_mean = chroma.iter().sum::<f64>() / 12.0;
    let profile_mean = profile.iter().sum::<f64>() / 12.0;
    let centered: Vec<f64> = chroma.iter().map(|value| value - chroma_mean).collect();
    let template: Vec<f64> = profile.iter().map(|value| value - profile_mean).collect();
    let denom = centered.iter().map(|value| value * value).sum::<f64>().sqrt() * template.iter().map(|value| value * value).sum::<f64>().sqrt()
        + 1e-9;
    let mut best = 0.0f64;
    for shift in 0..12 {
        let mut dot = 0.0;
        for index in 0..12 {
            dot += centered[index] * template[(index + shift) % 12];
        }
        best = best.max(dot / denom);
    }
    best.clamp(0.0, 1.0)
}

fn band_sum(mag: &[f32], freqs: &[f64], frames: usize, bins: usize, pred: impl Fn(f64) -> bool) -> f64 {
    let mut total = 0.0;
    for frame in 0..frames {
        for bin in 0..bins {
            if pred(freqs[bin]) {
                total += mag[frame * bins + bin] as f64;
            }
        }
    }
    total
}

fn sub_bass(mag: &[f32], freqs: &[f64], frames: usize, bins: usize) -> (f64, f64) {
    let sub = band_sum(mag, freqs, frames, bins, |freq| (20.0..=120.0).contains(&freq));
    let above = band_sum(mag, freqs, frames, bins, |freq| freq >= 20.0);
    if above <= 0.0 {
        return (0.0, 0.0);
    }
    let mut envelope = vec![0.0; frames];
    for frame in 0..frames {
        for bin in 0..bins {
            if (20.0..=120.0).contains(&freqs[bin]) {
                envelope[frame] += mag[frame * bins + bin] as f64;
            }
        }
    }
    (sub / (above + 1e-9), pearson_lag1(&envelope))
}

fn band_shares(mag: &[f32], freqs: &[f64], frames: usize, bins: usize) -> (f64, f64) {
    let above = band_sum(mag, freqs, frames, bins, |freq| freq >= 20.0) + 1e-9;
    let mid = band_sum(mag, freqs, frames, bins, |freq| (200.0..2000.0).contains(&freq));
    let high = band_sum(mag, freqs, frames, bins, |freq| (2000.0..=8000.0).contains(&freq));
    (mid / above, high / above)
}

fn spectrum_shares(mag: &[f32], freqs: &[f64], frames: usize, bins: usize) -> [f64; 16] {
    let edges = spectrum_edges();
    let above = band_sum(mag, freqs, frames, bins, |freq| freq >= 20.0) + 1e-9;
    let mut shares = [0.0; 16];
    for index in 0..16 {
        let start = edges[index];
        let end = edges[index + 1];
        let last = index == 15;
        let energy = band_sum(mag, freqs, frames, bins, |freq| freq >= start && if last { freq <= end } else { freq < end });
        shares[index] = energy / above;
    }
    shares
}

fn high_frequency_flux(mag: &[f32], freqs: &[f64], frames: usize, bins: usize) -> f64 {
    if frames < 2 {
        return 0.0;
    }
    let mut total = 0.0;
    let mut count = 0.0;
    for frame in 1..frames {
        for bin in 0..bins {
            if freqs[bin] >= 5000.0 {
                let delta = mag[frame * bins + bin] - mag[(frame - 1) * bins + bin];
                if delta > 0.0 {
                    total += delta as f64;
                }
                count += 1.0;
            }
        }
    }
    if count > 0.0 { total / count } else { 0.0 }
}

fn low_band_envelope(mag: &[f32], freqs: &[f64], frames: usize, bins: usize) -> Vec<f64> {
    let mut envelope = vec![0.0; frames];
    for frame in 0..frames {
        for bin in 0..bins {
            if (20.0..=200.0).contains(&freqs[bin]) {
                envelope[frame] += mag[frame * bins + bin] as f64;
            }
        }
    }
    envelope
}

fn onset_strength(perc: &[f32], frames: usize, bins: usize) -> Vec<f64> {
    let mut env = vec![0.0; frames];
    for frame in 1..frames {
        let mut flux = 0.0;
        for bin in 0..bins {
            let current = (1.0 + perc[frame * bins + bin] as f64).ln();
            let previous = (1.0 + perc[(frame - 1) * bins + bin] as f64).ln();
            flux += (current - previous).max(0.0);
        }
        env[frame] = flux / bins as f64;
    }
    env
}

fn percussive_onsets(env: &[f64]) -> Vec<f64> {
    if env.len() < 3 {
        return Vec::new();
    }
    let mean = mean(env);
    let peak = percentile(env, 95.0);
    if peak <= 1e-8 || peak < mean * 2.05 {
        return Vec::new();
    }
    let max = env.iter().cloned().fold(0.0, f64::max);
    if max <= 1e-12 {
        return Vec::new();
    }
    let wait = ((0.03 * SAMPLE_RATE as f64) / HOP as f64).max(1.0) as usize;
    let mut times = Vec::new();
    let mut last = -(wait as isize);
    for index in 1..env.len() - 1 {
        let value = env[index] / max;
        if value < 0.07 || env[index] < env[index - 1] || env[index] < env[index + 1] {
            continue;
        }
        if (index as isize) < last + wait as isize {
            continue;
        }
        last = index as isize;
        times.push(index as f64 * HOP as f64 / SAMPLE_RATE as f64);
    }
    times
}

fn groove(env: &[f64]) -> (f64, f64, f64, f64, Vec<usize>) {
    let max_lag = (4.0 * SAMPLE_RATE as f64 / HOP as f64).max(2.0) as usize;
    let autocorr = autocorrelate(env, max_lag.min(env.len().saturating_sub(1)));
    let (mut bpm, clarity) = bpm_from_autocorr(&autocorr);
    bpm = fold_bpm(bpm, &autocorr);
    let beats = beat_frames(env, bpm);
    let mut regularity = autocorr_at_bpm(&autocorr, bpm);
    regularity = (0.70 * regularity + 0.30 * unit_clarity(clarity)).clamp(0.0, 1.0);
    let sync = syncopation_of(env, &beats);
    (bpm, regularity, sync, clarity, beats)
}

fn unit_clarity(clarity: f64) -> f64 {
    ((clarity - 2.0) / (9.0 - 2.0)).clamp(0.0, 1.0)
}

fn autocorrelate(env: &[f64], max_lag: usize) -> Vec<f64> {
    let mut ac = vec![0.0; max_lag + 1];
    for lag in 0..=max_lag {
        let mut sum = 0.0;
        let end = env.len() - lag;
        for index in 0..end {
            sum += env[index] * env[index + lag];
        }
        ac[lag] = sum;
    }
    ac
}

fn bpm_from_autocorr(autocorr: &[f64]) -> (f64, f64) {
    if autocorr.len() < 3 {
        return (0.0, 1.0);
    }
    let mut best_bpm = 0.0;
    let mut best_value = -1.0;
    for lag in 1..autocorr.len() {
        let period = lag as f64 * HOP as f64 / SAMPLE_RATE as f64;
        if period <= 0.0 {
            continue;
        }
        let candidate = 60.0 / period;
        if (70.0..=180.0).contains(&candidate) && autocorr[lag] > best_value {
            best_value = autocorr[lag];
            best_bpm = candidate;
        }
    }
    let body = &autocorr[1..];
    let clarity = if body.is_empty() {
        1.0
    } else {
        body.iter().cloned().fold(0.0, f64::max) / (mean(body) + 1e-9)
    };
    (best_bpm, clarity)
}

fn fold_bpm(bpm: f64, autocorr: &[f64]) -> f64 {
    if bpm <= 0.0 || autocorr.len() < 2 {
        return bpm.max(0.0);
    }
    let mut best = bpm;
    let mut best_score = autocorr_at_bpm(autocorr, bpm);
    for factor in [2.0, 0.5, 1.5, 2.0 / 3.0] {
        let candidate = bpm * factor;
        if !(90.0..=180.0).contains(&candidate) {
            continue;
        }
        let score = autocorr_at_bpm(autocorr, candidate);
        let margin = if factor == 1.5 || (factor - 2.0 / 3.0).abs() < 1e-9 { 0.02 } else { 0.05 };
        if score > best_score + margin {
            best_score = score;
            best = candidate;
        }
    }
    best
}

fn autocorr_at_bpm(autocorr: &[f64], bpm: f64) -> f64 {
    if bpm <= 0.0 || autocorr.len() < 2 || autocorr[0] <= 0.0 {
        return 0.0;
    }
    let lag = ((60.0 / bpm) * SAMPLE_RATE as f64 / HOP as f64).round() as usize;
    if lag == 0 || lag >= autocorr.len() {
        return 0.0;
    }
    (autocorr[lag] / autocorr[0]).clamp(0.0, 1.0)
}

fn beat_frames(env: &[f64], bpm: f64) -> Vec<usize> {
    if bpm <= 0.0 || env.len() < 4 {
        return Vec::new();
    }
    let period = ((60.0 / bpm) * SAMPLE_RATE as f64 / HOP as f64).round().max(1.0) as usize;
    let mut best_phase = 0;
    let mut best_score = f64::MIN;
    for phase in 0..period {
        let mut score = 0.0;
        let mut index = phase;
        while index < env.len() {
            score += env[index];
            index += period;
        }
        if score > best_score {
            best_score = score;
            best_phase = phase;
        }
    }
    let mut beats = Vec::new();
    let mut index = best_phase;
    while index < env.len() {
        beats.push(index);
        index += period;
    }
    beats
}

fn syncopation_of(env: &[f64], beats: &[usize]) -> f64 {
    if beats.len() < 4 || env.len() < 4 {
        return 0.5;
    }
    let limit = env.len() - 1;
    let on_energy: f64 = beats.iter().map(|beat| env[(*beat).min(limit)]).sum();
    let mut off_energy = 0.0;
    for pair in beats.windows(2) {
        if pair[1] <= pair[0] {
            continue;
        }
        let middle = (pair[0] + pair[1]) / 2;
        off_energy += env[middle.min(limit)];
    }
    off_energy / (on_energy + off_energy + 1e-9)
}

fn intervals_of(times: &[f64]) -> Vec<f64> {
    times.windows(2).map(|pair| pair[1] - pair[0]).collect()
}

fn swing_index(intervals: &[f64]) -> f64 {
    if intervals.len() < 6 {
        return 0.0;
    }
    let mut swung = 0.0;
    let mut signs = Vec::new();
    for pair in intervals.windows(2) {
        let small = pair[0].min(pair[1]).max(1e-3);
        let large = pair[0].max(pair[1]);
        let ratio = large / small;
        if (1.35..=2.40).contains(&ratio) {
            swung += 1.0;
        }
        signs.push((pair[0] - pair[1]).signum());
    }
    let fraction = swung / (intervals.len() - 1) as f64;
    if signs.len() < 2 {
        return 0.0;
    }
    let mut flips = 0.0;
    for pair in signs.windows(2) {
        if pair[1] * pair[0] < 0.0 {
            flips += 1.0;
        }
    }
    (fraction * (flips / (signs.len() - 1) as f64)).clamp(0.0, 1.0)
}

fn interval_entropy(intervals: &[f64]) -> f64 {
    if intervals.len() < 4 {
        return 0.0;
    }
    let mut counts = [0.0; 10];
    let width = (1.2 - 0.05) / 10.0;
    for interval in intervals {
        if *interval < 0.05 || *interval > 1.2 {
            continue;
        }
        let mut bin = ((*interval - 0.05) / width).floor() as usize;
        if bin > 9 {
            bin = 9;
        }
        counts[bin] += 1.0;
    }
    let total: f64 = counts.iter().sum();
    if total <= 0.0 {
        return 0.0;
    }
    let mut entropy = 0.0;
    for count in counts {
        if count > 0.0 {
            let probability = count / total;
            entropy -= probability * probability.ln();
        }
    }
    (entropy / 10.0f64.ln()).clamp(0.0, 1.0)
}

fn phrase_volatility(energy: &[f64], pitch: &[f64]) -> (f64, f64) {
    (variation(energy), variation(pitch))
}

fn variation(series: &[f64]) -> f64 {
    if series.len() < 16 {
        return 0.0;
    }
    let chunks = 8;
    let mut means = Vec::new();
    for chunk in 0..chunks {
        let start = series.len() * chunk / chunks;
        let end = series.len() * (chunk + 1) / chunks;
        if start < end {
            means.push(mean(&series[start..end]));
        }
    }
    if means.len() < 4 {
        return 0.0;
    }
    let center = mean(&means.iter().map(|value| value.abs()).collect::<Vec<_>>());
    if center <= 1e-9 {
        return 0.0;
    }
    std_dev(&means, mean(&means)) / center
}

fn pearson_lag1(values: &[f64]) -> f64 {
    if values.len() < 3 {
        return 0.0;
    }
    let n = (values.len() - 1) as f64;
    let mut mean_x = 0.0;
    let mut mean_y = 0.0;
    for index in 0..values.len() - 1 {
        mean_x += values[index];
        mean_y += values[index + 1];
    }
    mean_x /= n;
    mean_y /= n;
    let mut num = 0.0;
    let mut dx = 0.0;
    let mut dy = 0.0;
    for index in 0..values.len() - 1 {
        let x = values[index] - mean_x;
        let y = values[index + 1] - mean_y;
        num += x * y;
        dx += x * x;
        dy += y * y;
    }
    if dx <= 0.0 || dy <= 0.0 {
        return 0.0;
    }
    let coefficient = num / (dx.sqrt() * dy.sqrt());
    if coefficient.is_finite() { coefficient } else { 0.0 }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sine_does_not_panic() {
        let sr = SAMPLE_RATE as f32;
        let samples: Vec<f32> = (0..SAMPLE_RATE as usize * 2)
            .map(|i| (2.0 * std::f32::consts::PI * 220.0 * i as f32 / sr).sin() * 0.2)
            .collect();
        let features = analyze_samples(&samples);
        assert!(features.centroid > 50.0);
        assert!(features.harmonic_ratio >= 0.0);
    }
}
