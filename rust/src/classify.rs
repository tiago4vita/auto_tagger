//! Vibe and rhythm scores. The weights match the Python scorer.

use crate::model::{choose_field, Features, RHYTHM_TIEBREAK, RHYTHMS, VIBE_TIEBREAK, VIBES};
use crate::presets::{rhythm_gates, Presets};

const RMS_LO: f64 = 0.015;
const RMS_HI: f64 = 0.18;
const RMS_STD_HI: f64 = 0.04;
const DROP_HI: f64 = 0.04;
const DYN_LO: f64 = 3.0;
const DYN_HI: f64 = 20.0;
const ONSET_LO: f64 = 0.15;
const ONSET_HI: f64 = 2.0;
const DENSITY_LO: f64 = 0.3;
const DENSITY_HI: f64 = 8.0;
const CREST_LO: f64 = 1.2;
const CREST_HI: f64 = 5.5;
const CENTROID_LO: f64 = 400.0;
const CENTROID_HI: f64 = 4500.0;
const BANDWIDTH_LO: f64 = 200.0;
const BANDWIDTH_HI: f64 = 3500.0;
const CONTRAST_LO: f64 = 10.0;
const CONTRAST_HI: f64 = 35.0;
const FLATNESS_LO: f64 = 0.001;
const FLATNESS_HI: f64 = 0.25;
const HARM_LO: f64 = 0.25;
const HARM_HI: f64 = 0.85;
const CHROMA_LO: f64 = 0.12;
const CHROMA_HI: f64 = 0.40;
const SUB_LO: f64 = 0.02;
const SUB_HI: f64 = 0.55;
const SUB_CONT_LO: f64 = 0.0;
const SUB_CONT_HI: f64 = 0.90;
const SYNC_LO: f64 = 0.32;
const SYNC_HI: f64 = 0.70;
const PERC_LO: f64 = 0.20;
const PERC_HI: f64 = 0.80;
const MID_LO: f64 = 0.18;
const MID_HI: f64 = 0.55;
const HIGH_LO: f64 = 0.04;
const HIGH_HI: f64 = 0.30;

struct Scaled {
    rms: f64,
    rms_std: f64,
    drop: f64,
    dynamic: f64,
    onset: f64,
    density: f64,
    crest: f64,
    centroid: f64,
    bandwidth: f64,
    contrast: f64,
    flatness: f64,
    harmonic: f64,
    chroma: f64,
    major: f64,
    minor: f64,
    sub: f64,
    sub_cont: f64,
    regular: f64,
    sync: f64,
    swing: f64,
    ioi_ent: f64,
    mid: f64,
    high_share: f64,
    percussive: f64,
}

fn unit(value: f64, low: f64, high: f64) -> f64 {
    if !value.is_finite() || high <= low {
        return 0.0;
    }
    ((value - low) / (high - low)).clamp(0.0, 1.0)
}

fn bump(value: f64, center: f64, width: f64) -> f64 {
    if !value.is_finite() || width <= 0.0 {
        return 0.0;
    }
    let zed = (value - center) / width;
    (-0.5 * zed * zed).exp()
}

fn scale(features: &Features) -> Scaled {
    Scaled {
        rms: unit(features.rms_mean, RMS_LO, RMS_HI),
        rms_std: unit(features.rms_std, 0.0, RMS_STD_HI),
        drop: unit(-features.rel_slope, 0.0, DROP_HI),
        dynamic: unit(features.dynamic_range_db, DYN_LO, DYN_HI),
        onset: unit(features.onset_mean, ONSET_LO, ONSET_HI),
        density: unit(features.onset_density, DENSITY_LO, DENSITY_HI),
        crest: unit(features.onset_crest, CREST_LO, CREST_HI),
        centroid: unit(features.centroid, CENTROID_LO, CENTROID_HI),
        bandwidth: unit(features.bandwidth, BANDWIDTH_LO, BANDWIDTH_HI),
        contrast: unit(features.contrast, CONTRAST_LO, CONTRAST_HI),
        flatness: unit(features.flatness, FLATNESS_LO, FLATNESS_HI),
        harmonic: unit(features.harmonic_ratio, HARM_LO, HARM_HI),
        chroma: unit(features.chroma_strength, CHROMA_LO, CHROMA_HI),
        major: features.majorness.clamp(0.0, 1.0),
        minor: features.minorness.clamp(0.0, 1.0),
        sub: unit(features.sub_ratio, SUB_LO, SUB_HI),
        sub_cont: unit(features.sub_continuity, SUB_CONT_LO, SUB_CONT_HI),
        regular: features.beat_regularity.clamp(0.0, 1.0),
        sync: unit(features.syncopation, SYNC_LO, SYNC_HI),
        swing: features.swing.clamp(0.0, 1.0),
        ioi_ent: features.ioi_entropy.clamp(0.0, 1.0),
        mid: unit(features.mid_ratio, MID_LO, MID_HI),
        high_share: unit(features.high_ratio, HIGH_LO, HIGH_HI),
        percussive: unit(features.percussive_ratio, PERC_LO, PERC_HI),
    }
}

fn pairs(names: &[&str], scores: &[f64]) -> Vec<(String, f64)> {
    names.iter().zip(scores.iter()).map(|(name, value)| ((*name).to_string(), *value)).collect()
}

pub fn classify_vibe(features: &Features) -> (String, Vec<(String, f64)>) {
    let scaled = scale(features);
    let mid_level = bump(scaled.rms, 0.40, 0.22);
    let warmth_band = bump(features.centroid, 1300.0, 900.0);
    let mut scores = [
        1.30 * scaled.harmonic + 1.10 * scaled.chroma + 1.20 * scaled.major + 1.40 * warmth_band + 0.50 * scaled.contrast
            + 0.40 * bump(scaled.rms, 0.45, 0.25)
            - 0.80 * scaled.flatness,
        1.70 * (1.0 - scaled.rms) + 1.20 * (1.0 - scaled.density) + 0.80 * (1.0 - scaled.onset) + 0.40 * (1.0 - scaled.flatness)
            + 0.30 * scaled.harmonic,
        1.50 * scaled.regular + 1.20 * (1.0 - scaled.rms_std) + 1.00 * mid_level + 0.70 * scaled.harmonic + 0.40 * scaled.sub_cont
            - 0.50 * scaled.dynamic,
        1.20 * (1.0 - scaled.centroid) * scaled.flatness + 1.10 * scaled.flatness + 0.80 * scaled.minor * (1.0 - scaled.major)
            + 0.50 * (1.0 - scaled.chroma),
        1.60 * scaled.rms + 1.30 * scaled.onset + 0.90 * scaled.centroid + 0.70 * scaled.density + 0.40 * scaled.bandwidth,
        2.20 * scaled.drop + 0.70 * scaled.harmonic + 0.40 * scaled.chroma + 0.30 * (1.0 - scaled.onset),
    ];
    // warm, chill, hypnotic, dark, peak, release
    if features.rel_slope <= -0.025 {
        scores[5] += 1.40;
    }
    if features.rms_mean >= 0.13 && features.onset_mean >= 1.1 && features.centroid >= 1600.0 && features.dynamic_range_db >= 12.0 {
        scores[4] += 1.00;
    }
    if features.dynamic_range_db <= 9.0
        && features.rel_slope.abs() <= 0.008
        && features.beat_regularity >= 0.50
        && features.flatness <= 0.015
        && features.rms_mean >= 0.12
    {
        scores[2] += 1.20;
        scores[4] -= 1.20;
    }
    if features.rms_mean <= 0.04 && features.onset_density <= 1.5 {
        scores[1] += 1.10;
    }
    if features.beat_regularity >= 0.50 && features.rms_std <= 0.015 && (0.045..=0.13).contains(&features.rms_mean) && features.majorness < 0.62 {
        scores[2] += 0.90;
    }
    if features.centroid <= 1600.0 && features.flatness >= 0.015 && features.majorness < 0.62 && features.rms_mean >= 0.04 && features.harmonic_ratio < 0.85 {
        scores[3] += 1.35;
    }
    if features.centroid <= 1200.0 && features.flatness >= 0.02 && features.majorness < 0.50 && features.rms_mean >= 0.025 && features.harmonic_ratio < 0.92 {
        scores[3] += 2.20;
    }
    if features.centroid <= 600.0
        && features.majorness < 0.25
        && features.minorness < 0.30
        && features.rms_mean >= 0.03
        && features.harmonic_ratio >= 0.55
        && features.onset_density <= 1.2
    {
        scores[3] += 3.30;
        scores[1] -= 0.80;
    }
    if features.harmonic_ratio >= 0.55
        && features.majorness >= 0.60
        && (250.0..=3200.0).contains(&features.centroid)
        && features.flatness <= 0.04
        && features.rms_mean >= 0.04
    {
        scores[0] += 1.25;
    }
    if features.harmonic_ratio >= 0.72
        && features.majorness < 0.25
        && features.minorness < 0.25
        && features.flatness <= 0.04
        && features.centroid >= 1600.0
        && features.dynamic_range_db >= 12.0
        && features.onset_density >= 2.0
    {
        scores[0] += 2.90;
        scores[4] -= 0.90;
    }
    if features.phrase_volatility <= 0.14 && features.harmonic_ratio >= 0.55 && features.rms_mean >= 0.06 {
        scores[0] += 1.35;
        scores[4] -= 0.80;
    }
    if features.phrase_volatility <= 0.14 && features.rel_slope <= 0.008 && features.rms_mean <= 0.22 {
        scores[1] += 1.15;
    }
    if features.beat_regularity >= 0.55 && features.pitch_volatility >= 0.10 && features.phrase_volatility >= 0.10 {
        scores[2] += 1.50;
    }
    if features.phrase_volatility >= 0.22 && features.rms_mean >= 0.10 {
        scores[4] += 1.40;
    }
    if (-0.04..=-0.008).contains(&features.rel_slope) && (0.10..=0.32).contains(&features.phrase_volatility) {
        scores[5] += 1.25;
    }
    let listed = pairs(&VIBES, &scores);
    (choose_field(&listed, &VIBE_TIEBREAK), listed)
}

pub fn classify_rhythm(features: &Features, presets: &Presets) -> (String, Vec<(String, f64)>) {
    let scaled = scale(features);
    let off_drive = 1.0 - unit(features.bass_offbeat, 0.25, 0.70);
    let off_roll = unit(features.bass_offbeat, 0.35, 0.75);
    let off_bounce = unit(features.bass_offbeat, 0.35, 0.80);
    let density_gate = unit(features.onset_density, 1.8, 5.0);
    let mut scores = [
        1.80 * scaled.regular + 1.10 * scaled.crest * scaled.regular + 0.70 * scaled.sub + 0.60 * (1.0 - scaled.sync)
            + 0.40 * (1.0 - scaled.swing)
            + 0.35 * (1.0 - scaled.ioi_ent)
            + 0.80 * off_drive,
        1.70 * scaled.sub + 1.50 * scaled.sub_cont + 0.60 * scaled.regular + 0.50 * (1.0 - scaled.crest) + 0.30 * scaled.mid + 0.90 * off_roll,
        1.40 * scaled.swing + 0.70 * scaled.sync + 1.30 * off_bounce + 0.70 * scaled.sub * (1.0 - 0.55 * scaled.sub_cont) + 0.50 * scaled.regular,
        1.40 * scaled.high_share * scaled.crest
            + 1.10 * scaled.ioi_ent
            + (0.90 * (1.0 - scaled.regular) + 0.50 * scaled.sync) * density_gate,
        1.50 * (1.0 - scaled.density) + 1.20 * scaled.crest + 0.40 * (1.0 - scaled.onset),
        1.70 * scaled.mid + 1.10 * scaled.density + 0.80 * scaled.percussive + 0.50 * (1.0 - scaled.high_share),
    ];
    let gates = rhythm_gates(features, presets);
    for (index, name) in RHYTHMS.iter().enumerate() {
        if !gates.get(*name).copied().unwrap_or(false) {
            continue;
        }
        let Some(values) = presets.get(*name) else {
            continue;
        };
        scores[index] += values.get("bonus").copied().unwrap_or(0.0);
        for (key, amount) in values {
            let Some(target) = key.strip_prefix("pull_") else {
                continue;
            };
            if let Some(target_index) = RHYTHMS.iter().position(|label| *label == target) {
                scores[target_index] -= *amount;
            }
        }
    }
    let listed = pairs(&RHYTHMS, &scores);
    (choose_field(&listed, &RHYTHM_TIEBREAK), listed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::choose_field;

    #[test]
    fn close_scores_join() {
        let scores = vec![
            ("warm".to_string(), 5.0),
            ("chill".to_string(), 0.1),
            ("hypnotic".to_string(), 0.1),
            ("dark".to_string(), 0.1),
            ("peak".to_string(), 4.6),
            ("release".to_string(), 0.1),
        ];
        assert_eq!(choose_field(&scores, &VIBE_TIEBREAK), "warm/peak");
    }
}
