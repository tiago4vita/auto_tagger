//! Measurements the scorer reads. The names match the Python analyzer.

pub const VIBES: [&str; 6] = ["warm", "chill", "hypnotic", "dark", "peak", "release"];
pub const RHYTHMS: [&str; 6] = ["driving", "rolling", "bouncy", "broken", "minimal", "percussive"];
pub const VIBE_TIEBREAK: [&str; 6] = ["peak", "dark", "warm", "hypnotic", "release", "chill"];
pub const RHYTHM_TIEBREAK: [&str; 6] = ["driving", "rolling", "bouncy", "broken", "percussive", "minimal"];

pub const SAMPLE_RATE: u32 = 22_050;
pub const SLICE_SECONDS: f64 = 60.0;
pub const SLICE_START_RATIO: f64 = 0.35;
pub const HOP: usize = 512;
pub const N_FFT: usize = 2048;
pub const LABEL_CLOSE: f64 = 0.10;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[allow(dead_code)]
pub enum Feat {
    BeatRegularity,
    OnsetCrest,
    Swing,
    Syncopation,
    OnsetDensity,
    SubRatio,
    SubContinuity,
    BassOffbeat,
    IoiEntropy,
    HighRatio,
    MidRatio,
    PercussiveRatio,
}

#[derive(Clone, Debug)]
pub struct Features {
    pub bpm: f64,
    pub rms_mean: f64,
    pub rms_std: f64,
    pub rel_slope: f64,
    pub dynamic_range_db: f64,
    pub onset_mean: f64,
    pub onset_density: f64,
    pub onset_crest: f64,
    pub centroid: f64,
    pub bandwidth: f64,
    pub contrast: f64,
    pub flatness: f64,
    pub harmonic_ratio: f64,
    pub chroma_strength: f64,
    pub majorness: f64,
    pub minorness: f64,
    pub sub_ratio: f64,
    pub sub_continuity: f64,
    pub beat_regularity: f64,
    pub syncopation: f64,
    pub swing: f64,
    pub ioi_entropy: f64,
    pub hf_transient: f64,
    pub mid_ratio: f64,
    pub high_ratio: f64,
    pub percussive_ratio: f64,
    #[allow(dead_code)]
    pub tempogram_clarity: f64,
    pub spec: [f64; 16],
    pub phrase_volatility: f64,
    pub pitch_volatility: f64,
    pub bass_offbeat: f64,
}

impl Features {
    pub fn get(&self, feat: Feat) -> f64 {
        match feat {
            Feat::BeatRegularity => self.beat_regularity,
            Feat::OnsetCrest => self.onset_crest,
            Feat::Swing => self.swing,
            Feat::Syncopation => self.syncopation,
            Feat::OnsetDensity => self.onset_density,
            Feat::SubRatio => self.sub_ratio,
            Feat::SubContinuity => self.sub_continuity,
            Feat::BassOffbeat => self.bass_offbeat,
            Feat::IoiEntropy => self.ioi_entropy,
            Feat::HighRatio => self.high_ratio,
            Feat::MidRatio => self.mid_ratio,
            Feat::PercussiveRatio => self.percussive_ratio,
        }
    }
}

#[derive(Clone, Debug)]
pub struct TrackResult {
    pub path: String,
    pub track: String,
    pub bpm: f64,
    pub vibe: String,
    pub rhythm: String,
    pub existing_vibe: String,
    pub existing_rhythm: String,
    #[allow(dead_code)]
    pub details: String,
    pub error: Option<String>,
    pub features: Option<Features>,
    pub vibe_scores: Vec<(String, f64)>,
    pub rhythm_scores: Vec<(String, f64)>,
}

pub fn slice_bounds(duration: f64) -> (f64, f64) {
    if duration <= SLICE_SECONDS + 0.25 {
        return (0.0, duration.max(0.0));
    }
    let mut start = duration * SLICE_START_RATIO;
    if start + SLICE_SECONDS > duration {
        start = (duration - SLICE_SECONDS).max(0.0);
    }
    (start, SLICE_SECONDS)
}

pub fn choose_field(scores: &[(String, f64)], tiebreak: &[&str]) -> String {
    let mut ranked: Vec<&str> = tiebreak.to_vec();
    let score_of = |name: &str| -> f64 {
        scores
            .iter()
            .find(|(label, _)| label == name)
            .map(|(_, value)| *value)
            .unwrap_or(0.0)
    };
    ranked.sort_by(|a, b| {
        let sa = (score_of(a) * 1e6).round() as i64;
        let sb = (score_of(b) * 1e6).round() as i64;
        sb.cmp(&sa).then_with(|| {
            let ia = tiebreak.iter().position(|name| name == a).unwrap_or(99);
            let ib = tiebreak.iter().position(|name| name == b).unwrap_or(99);
            ia.cmp(&ib)
        })
    });
    let first = ranked[0];
    let second = ranked[1];
    let top = score_of(first);
    if top > 0.0 && score_of(second) >= top * (1.0 - LABEL_CLOSE) {
        format!("{first}/{second}")
    } else {
        first.to_string()
    }
}

pub fn describe(features: &Features, vibe: &str, rhythm: &str, vibe_scores: &[(String, f64)], rhythm_scores: &[(String, f64)]) -> String {
    let vibe_line = vibe_scores
        .iter()
        .map(|(name, value)| format!("{name} {value:.2}"))
        .collect::<Vec<_>>()
        .join(", ");
    let rhythm_line = rhythm_scores
        .iter()
        .map(|(name, value)| format!("{name} {value:.2}"))
        .collect::<Vec<_>>()
        .join(", ");
    format!(
        "Slice: {SLICE_SECONDS:.0}s starting at {SLICE_START_RATIO:.0}% of the track, {SAMPLE_RATE} Hz mono\n\
BPM {bpm:.1}   RMS {rms:.3}   RMS change/s {slope:+.3}   dynamic range {dyn:.1} dB\n\
Centroid {centroid:.0} Hz   flatness {flat:.3}   harmonic {harm:.2}   major {major:.2}   minor {minor:.2}\n\
Onsets {onsets:.2}/s   crest {crest:.2}   sub-bass {sub:.2}   sub continuity {cont:.2}\n\
Mid band {mid:.2}   high band {high:.2}   percussive ratio {perc:.2}\n\
Regularity {reg:.2}   syncopation {sync:.2}   swing {swing:.2}   off-bar bass {off:.2}   IOI entropy {ioi:.2}\n\
Phrase volatility {phrase:.2}   pitch volatility {pitch:.2}   HF flux {hf:.4}\n\
Vibe scores: {vibe_line}\n\
Rhythm scores: {rhythm_line}\n\
Chosen {vibe} / {rhythm}",
        bpm = features.bpm,
        rms = features.rms_mean,
        slope = features.rel_slope,
        dyn = features.dynamic_range_db,
        centroid = features.centroid,
        flat = features.flatness,
        harm = features.harmonic_ratio,
        major = features.majorness,
        minor = features.minorness,
        onsets = features.onset_density,
        crest = features.onset_crest,
        sub = features.sub_ratio,
        cont = features.sub_continuity,
        mid = features.mid_ratio,
        high = features.high_ratio,
        perc = features.percussive_ratio,
        reg = features.beat_regularity,
        sync = features.syncopation,
        swing = features.swing,
        off = features.bass_offbeat,
        ioi = features.ioi_entropy,
        phrase = features.phrase_volatility,
        pitch = features.pitch_volatility,
        hf = features.hf_transient,
    )
}
