//! Rhythm gates. Numbers come from `rhythm_presets.json` when that file exists.

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

use crate::model::{Feat, Features, RHYTHMS};

#[derive(Clone, Copy)]
#[allow(dead_code)]
pub enum Op {
    Ge,
    Gt,
    Le,
    Lt,
}

pub struct Control {
    pub key: &'static str,
    pub group: &'static str,
    pub label: &'static str,
    pub help: &'static str,
    pub feature: Feat,
    pub op: Op,
    pub default: f64,
    pub lo: f64,
    pub hi: f64,
}

pub struct Pull {
    pub key: &'static str,
    pub help: &'static str,
    pub default: f64,
}

pub struct RhythmSpec {
    pub name: &'static str,
    pub blurb: &'static str,
    pub match_any: bool,
    pub bonus: f64,
    pub pulls: &'static [Pull],
    pub controls: &'static [Control],
    pub filter: Option<FilterDefault>,
}

#[derive(Clone, Copy)]
pub struct FilterDefault {
    pub kind: i32,
    pub lo: f64,
    pub hi: f64,
    pub level: f64,
    pub help: &'static str,
}

pub type Values = HashMap<String, f64>;
pub type Presets = HashMap<String, Values>;

const SPECTRUM_LO: f64 = 20.0;
const SPECTRUM_HI: f64 = 8000.0;

pub fn specs() -> &'static [RhythmSpec] {
    &SPECS
}

pub fn default_presets() -> Presets {
    let mut presets = HashMap::new();
    for spec in specs() {
        let mut values = HashMap::new();
        values.insert("bonus".to_string(), spec.bonus);
        for pull in spec.pulls {
            values.insert(pull.key.to_string(), pull.default);
        }
        for control in spec.controls {
            values.insert(control.key.to_string(), control.default);
        }
        if let Some(filter) = &spec.filter {
            values.insert("filter_type".to_string(), filter.kind as f64);
            values.insert("filter_lo".to_string(), filter.lo);
            values.insert("filter_hi".to_string(), filter.hi);
            values.insert("filter_level".to_string(), filter.level);
        }
        presets.insert(spec.name.to_string(), values);
    }
    presets
}

pub fn normalize(raw: Option<&serde_json::Value>) -> Presets {
    let mut presets = default_presets();
    let Some(raw) = raw else {
        return presets;
    };
    let Some(map) = raw.as_object() else {
        return presets;
    };
    for (rhythm, values) in map {
        let Some(dest) = presets.get_mut(rhythm) else {
            continue;
        };
        let Some(values) = values.as_object() else {
            continue;
        };
        for (key, value) in values {
            if dest.contains_key(key) {
                if let Some(number) = value.as_f64() {
                    dest.insert(key.clone(), number);
                }
            }
        }
    }
    presets
}

pub fn load_presets(path: &Path) -> Presets {
    let Ok(text) = fs::read_to_string(path) else {
        return default_presets();
    };
    let Ok(raw) = serde_json::from_str::<serde_json::Value>(&text) else {
        return default_presets();
    };
    normalize(Some(&raw))
}

pub fn save_presets(presets: &Presets, path: &Path) -> Result<(), String> {
    let clean = overlay_on_defaults(presets);
    let mut ordered = serde_json::Map::new();
    for name in RHYTHMS {
        if let Some(values) = clean.get(name) {
            let mut keys: Vec<_> = values.keys().cloned().collect();
            keys.sort();
            let mut obj = serde_json::Map::new();
            for key in keys {
                obj.insert(key.clone(), serde_json::json!(values[&key]));
            }
            ordered.insert((*name).to_string(), serde_json::Value::Object(obj));
        }
    }
    let text = serde_json::to_string_pretty(&ordered).map_err(|err| err.to_string())?;
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|err| err.to_string())?;
        }
    }
    fs::write(path, text).map_err(|err| err.to_string())
}

fn overlay_on_defaults(presets: &Presets) -> Presets {
    let mut clean = default_presets();
    for (rhythm, values) in presets {
        let Some(dest) = clean.get_mut(rhythm) else {
            continue;
        };
        for (key, value) in values {
            if dest.contains_key(key) && value.is_finite() {
                dest.insert(key.clone(), *value);
            }
        }
    }
    clean
}

pub fn find_preset_file() -> PathBuf {
    let candidates = [
        PathBuf::from("rhythm_presets.json"),
        exe_relative("rhythm_presets.json"),
        exe_relative("../rhythm_presets.json"),
        exe_relative("../../rhythm_presets.json"),
        exe_relative("../../../rhythm_presets.json"),
    ];
    for path in candidates {
        if path.exists() {
            return path;
        }
    }
    PathBuf::from("rhythm_presets.json")
}

fn exe_relative(tail: &str) -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|path| path.parent().map(|dir| dir.join(tail)))
        .unwrap_or_else(|| PathBuf::from(tail))
}

pub fn rhythm_gates(features: &Features, presets: &Presets) -> HashMap<String, bool> {
    let mut gates = HashMap::new();
    for spec in specs() {
        let values = presets.get(spec.name);
        let matched = values
            .map(|values| definition_matches(features, spec, values))
            .unwrap_or(false);
        gates.insert(spec.name.to_string(), matched);
    }
    let blocked = gates.get("driving").copied().unwrap_or(false)
        || gates.get("bouncy").copied().unwrap_or(false)
        || gates.get("broken").copied().unwrap_or(false);
    if blocked {
        gates.insert("rolling".to_string(), false);
    }
    if gates.get("broken").copied().unwrap_or(false) {
        gates.insert("percussive".to_string(), false);
    }
    gates
}

fn definition_matches(features: &Features, spec: &RhythmSpec, values: &Values) -> bool {
    let mut groups: Vec<&str> = Vec::new();
    let mut group_ok: Vec<bool> = Vec::new();
    for control in spec.controls {
        let passed = rule_passes(features, control, values.get(control.key).copied().unwrap_or(control.default));
        if let Some(index) = groups.iter().position(|name| *name == control.group) {
            group_ok[index] &= passed;
        } else {
            groups.push(control.group);
            group_ok.push(passed);
        }
    }
    if group_ok.is_empty() {
        return false;
    }
    let rules = if spec.match_any {
        group_ok.into_iter().any(|ok| ok)
    } else {
        group_ok.into_iter().all(|ok| ok)
    };
    rules && listen_passes(features, spec, values)
}

pub fn listen_share(features: &Features, values: &Values) -> Option<f64> {
    filter_share(features, values)
}

pub fn group_matches(features: &Features, spec: &RhythmSpec, values: &Values) -> Vec<(&'static str, bool)> {
    let mut names: Vec<&str> = Vec::new();
    let mut ok: Vec<bool> = Vec::new();
    for control in spec.controls {
        let passed = rule_passes(features, control, values.get(control.key).copied().unwrap_or(control.default));
        if let Some(index) = names.iter().position(|name| *name == control.group) {
            ok[index] &= passed;
        } else {
            names.push(control.group);
            ok.push(passed);
        }
    }
    names.into_iter().zip(ok).collect()
}

pub fn poles(key: &str, feature: Option<Feat>) -> (&'static str, &'static str) {
    if key == "bonus" {
        return ("none", "boost");
    }
    if key.starts_with("pull_") {
        return ("none", "hard");
    }
    match feature {
        Some(Feat::BeatRegularity) => ("loose", "tight"),
        Some(Feat::OnsetCrest) => ("soft", "sharp"),
        Some(Feat::Swing) => ("straight", "swung"),
        Some(Feat::Syncopation) => ("on-beat", "offbeat"),
        Some(Feat::OnsetDensity) => ("sparse", "busy"),
        Some(Feat::SubRatio) => ("dry", "heavy"),
        Some(Feat::SubContinuity) => ("pulsed", "held"),
        Some(Feat::BassOffbeat) => ("on-bar", "off-bar"),
        Some(Feat::IoiEntropy) => ("clocked", "jagged"),
        Some(Feat::HighRatio) => ("dim", "bright"),
        Some(Feat::MidRatio) => ("body", "crack"),
        Some(Feat::PercussiveRatio) => ("tonal", "struck"),
        None => ("low", "high"),
    }
}

pub fn link_id(key: &str, feature: Option<Feat>) -> &'static str {
    if key == "filter_lo" || key == "filter_hi" {
        return "filter_edge";
    }
    match feature {
        Some(Feat::BeatRegularity) => "beat_regularity",
        Some(Feat::OnsetCrest) => "onset_crest",
        Some(Feat::Swing) => "swing",
        Some(Feat::Syncopation) => "syncopation",
        Some(Feat::OnsetDensity) => "onset_density",
        Some(Feat::SubRatio) => "sub_ratio",
        Some(Feat::SubContinuity) => "sub_continuity",
        Some(Feat::BassOffbeat) => "bass_offbeat",
        Some(Feat::IoiEntropy) => "ioi_entropy",
        Some(Feat::HighRatio) => "high_ratio",
        Some(Feat::MidRatio) => "mid_ratio",
        Some(Feat::PercussiveRatio) => "percussive_ratio",
        None => "",
    }
}

pub fn rule_passes(features: &Features, control: &Control, threshold: f64) -> bool {
    let measured = features.get(control.feature);
    match control.op {
        Op::Ge => measured >= threshold,
        Op::Gt => measured > threshold,
        Op::Le => measured <= threshold,
        Op::Lt => measured < threshold,
    }
}

pub fn listen_passes(features: &Features, spec: &RhythmSpec, values: &Values) -> bool {
    let Some(filter) = &spec.filter else {
        return true;
    };
    let level = values.get("filter_level").copied().unwrap_or(filter.level);
    match filter_share(features, values) {
        Some(share) => share >= level,
        None => legacy_filter(features, spec.name, level),
    }
}

fn legacy_filter(features: &Features, rhythm: &str, level: f64) -> bool {
    match rhythm {
        "broken" => features.high_ratio >= level && features.high_ratio >= features.mid_ratio,
        "percussive" => features.mid_ratio > features.high_ratio && features.mid_ratio >= level,
        _ => true,
    }
}

pub fn spectrum_edges() -> [f64; 17] {
    let log_lo = SPECTRUM_LO.ln();
    let log_hi = SPECTRUM_HI.ln();
    let mut edges = [0.0; 17];
    for index in 0..17 {
        edges[index] = (log_lo + (log_hi - log_lo) * index as f64 / 16.0).exp();
    }
    edges
}

fn filter_share(features: &Features, values: &Values) -> Option<f64> {
    let total: f64 = features.spec.iter().sum();
    if total <= 1e-8 {
        return None;
    }
    let (lo, hi) = filter_edges(values);
    let edges = spectrum_edges();
    let mut share = 0.0;
    for index in 0..16 {
        let start = edges[index];
        let end = edges[index + 1];
        let overlap = (end.min(hi) - start.max(lo)).max(0.0);
        let width = end - start;
        if overlap > 0.0 && width > 0.0 {
            share += features.spec[index] * (overlap / width);
        }
    }
    Some(share)
}

fn filter_edges(values: &Values) -> (f64, f64) {
    let kind = values.get("filter_type").copied().unwrap_or(1.0).round() as i32;
    let lo = values.get("filter_lo").copied().unwrap_or(2000.0);
    let hi = values.get("filter_hi").copied().unwrap_or(SPECTRUM_HI);
    if kind == 0 {
        return (SPECTRUM_LO, (SPECTRUM_LO + 1.0).max(lo));
    }
    if kind == 2 {
        let (start, end) = if lo <= hi { (lo, hi) } else { (hi, lo) };
        return (start, (start + 1.0).max(end));
    }
    (lo.min(SPECTRUM_HI - 1.0), SPECTRUM_HI)
}

macro_rules! c {
    ($key:literal, $group:literal, $label:literal, $help:literal, $feat:ident, $op:ident, $default:expr, $lo:expr, $hi:expr) => {
        Control {
            key: $key,
            group: $group,
            label: $label,
            help: $help,
            feature: Feat::$feat,
            op: Op::$op,
            default: $default,
            lo: $lo,
            hi: $hi,
        }
    };
}

const DRIVING: &[Control] = &[
    c!("regularity_min", "4/4 grid", "Grid lock", "How strictly the hits repeat on one tempo.", BeatRegularity, Ge, 0.55, 0.0, 1.0),
    c!("crest_min", "4/4 grid", "Defined peaks", "Peakiness of the attacks. Higher means each kick stands out.", OnsetCrest, Ge, 2.2, 1.0, 8.0),
    c!("swing_max", "4/4 grid", "Swing ceiling", "Above this, the long-short pattern is swing, not a straight grid.", Swing, Lt, 0.35, 0.0, 1.0),
    c!("sync_max", "4/4 grid", "Off-beat ceiling", "Share of attack energy that sits between the beats.", Syncopation, Le, 0.45, 0.0, 1.0),
    c!("density_min", "4/4 grid", "Fewest hits / second", "Below this the pattern is too empty to be a kick grid.", OnsetDensity, Ge, 1.0, 0.0, 12.0),
    c!("density_max", "4/4 grid", "Most hits / second", "Above this the slice is a drum roll, not a 4/4 kick.", OnsetDensity, Le, 5.5, 0.0, 12.0),
    c!("sub_min", "Kick bass", "Bass present", "Share of the spectrum in 20–120 Hz.", SubRatio, Ge, 0.10, 0.0, 1.0),
    c!("sub_max", "Kick bass", "Bass ceiling", "Above this the sub is the groove itself.", SubRatio, Lt, 0.40, 0.0, 1.0),
    c!("continuity_max", "Kick bass", "Roll ceiling", "How steadily the sub holds. A rolling sub stays above this.", SubContinuity, Lt, 0.82, 0.0, 1.0),
    c!("offbeat_max", "Kick bass", "Off-bar ceiling", "How much 20–200 Hz energy sits between the beats.", BassOffbeat, Le, 0.58, 0.0, 1.0),
];

const ROLLING: &[Control] = &[
    c!("sub_min", "Rolling sub", "Sub share", "How much of the spectrum sits in 20–120 Hz.", SubRatio, Ge, 0.18, 0.0, 1.0),
    c!("continuity_min", "Rolling sub", "Sub keeps rolling", "1 means the low end never lets go.", SubContinuity, Ge, 0.82, 0.0, 1.0),
    c!("regularity_min", "Rolling sub", "Still a groove", "The drums above the sub still repeat.", BeatRegularity, Ge, 0.60, 0.0, 1.0),
    c!("swing_max", "Rolling sub", "Swing ceiling", "A clearly swung bass is bouncy, not this roll.", Swing, Lt, 0.40, 0.0, 1.0),
    c!("offbeat_min", "Rolling sub", "Off the bar", "The low end sits between the beats.", BassOffbeat, Ge, 0.46, 0.0, 1.0),
];

const BOUNCY: &[Control] = &[
    c!("clear_sub_min", "Clear swing", "Bass present", "The bass is part of the bounce.", SubRatio, Ge, 0.12, 0.0, 1.0),
    c!("clear_regularity_min", "Clear swing", "Still repeats", "The pattern loops.", BeatRegularity, Ge, 0.35, 0.0, 1.0),
    c!("clear_swing_min", "Clear swing", "Swing amount", "Long-short pairs in the hits.", Swing, Ge, 0.40, 0.0, 1.0),
    c!("off_sub_min", "Off-bar bass", "Bass present", "The jump is in the low band.", SubRatio, Ge, 0.12, 0.0, 1.0),
    c!("off_regularity_min", "Off-bar bass", "Line repeats", "A trance bass keeps the same jump.", BeatRegularity, Ge, 0.40, 0.0, 1.0),
    c!("off_offbeat_min", "Off-bar bass", "Off the bar", "Share of 20–200 Hz energy between the beats.", BassOffbeat, Ge, 0.55, 0.0, 1.0),
    c!("off_continuity_max", "Off-bar bass", "Not a held sub", "A sub that never lets go is rolling.", SubContinuity, Lt, 0.88, 0.0, 1.0),
    c!("soft_sub_min", "Swing under hats", "Bass present", "Same bass requirement for the smaller swing.", SubRatio, Ge, 0.12, 0.0, 1.0),
    c!("soft_regularity_min", "Swing under hats", "Still repeats", "Even a loose funky grid still loops.", BeatRegularity, Ge, 0.35, 0.0, 1.0),
    c!("soft_swing_min", "Swing under hats", "Smallest swing", "The lower swing that still counts when the grid is loose.", Swing, Ge, 0.24, 0.0, 1.0),
    c!("soft_regularity_max", "Swing under hats", "Loose grid", "The grid has to be less strict than a straight 4/4.", BeatRegularity, Le, 0.63, 0.0, 1.0),
    c!("soft_density_min", "Swing under hats", "Hat bed", "Hits per second. A busy hat bed hides the swing.", OnsetDensity, Ge, 4.0, 0.0, 12.0),
];

const BROKEN: &[Control] = &[
    c!("amen_crest_min", "Off the grid", "Defined peaks", "The hits that leave the grid are still sharp.", OnsetCrest, Ge, 2.0, 1.0, 8.0),
    c!("amen_regularity_max", "Off the grid", "Grid ceiling", "Above this the pattern is too straight to be a break.", BeatRegularity, Le, 0.62, 0.0, 1.0),
    c!("amen_ioi_min", "Off the grid", "Uneven gaps", "How many different gaps sit between hits.", IoiEntropy, Ge, 0.45, 0.0, 1.0),
    c!("cell_crest_min", "Repeating cell", "Sharp cell", "The looped cell is made of defined peaks.", OnsetCrest, Ge, 3.95, 1.0, 8.0),
    c!("cell_regularity_min", "Repeating cell", "Cell repeats", "The same cell loops tightly.", BeatRegularity, Ge, 0.72, 0.0, 1.0),
    c!("cell_ioi_min", "Repeating cell", "Not a metronome", "The cell needs a little gap variety.", IoiEntropy, Ge, 0.18, 0.0, 1.0),
    c!("cell_ioi_max", "Repeating cell", "Gaps stay even", "Above this the gaps are too random for a repeating cell.", IoiEntropy, Le, 0.34, 0.0, 1.0),
    c!("cell_swing_min", "Repeating cell", "A little swing", "The cell is not perfectly straight.", Swing, Ge, 0.15, 0.0, 1.0),
    c!("cell_swing_max", "Repeating cell", "Swing ceiling", "More swing than this is bouncy, not a break cell.", Swing, Lt, 0.40, 0.0, 1.0),
];

const MINIMAL: &[Control] = &[
    c!("density_max", "Sparse hits", "Most hits / second", "Above this there is too much percussion to be minimal.", OnsetDensity, Le, 1.6, 0.0, 8.0),
    c!("crest_min", "Sparse hits", "Each hit is clear", "The few attacks have to stand out.", OnsetCrest, Ge, 2.0, 1.0, 8.0),
];

const PERCUSSIVE: &[Control] = &[
    c!("density_min", "Tropical mid band", "Dense hits", "Hits per second. Tribal and funk percussion stays busy.", OnsetDensity, Ge, 3.0, 0.0, 12.0),
    c!("percussive_min", "Tropical mid band", "Percussive share", "How much of the sound is attack rather than a held tone.", PercussiveRatio, Ge, 0.35, 0.0, 1.0),
];

const PULL_BOUNCY: &[Pull] = &[
    Pull { key: "pull_driving", help: "Points taken off driving when bounce matches.", default: 1.20 },
    Pull { key: "pull_rolling", help: "Points taken off rolling when bounce matches.", default: 0.80 },
];

const PULL_BROKEN: &[Pull] = &[
    Pull { key: "pull_driving", help: "Points taken off driving so a break does not stay a 4/4.", default: 1.00 },
    Pull { key: "pull_rolling", help: "Points taken off rolling.", default: 0.80 },
    Pull { key: "pull_percussive", help: "Points taken off percussive.", default: 0.60 },
];

const SPECS: &[RhythmSpec] = &[
    RhythmSpec {
        name: "driving",
        blurb: "A clear 4/4. The kicks have defined peaks and the bass sits on the bar.",
        match_any: false,
        bonus: 1.15,
        pulls: &[],
        controls: DRIVING,
        filter: None,
    },
    RhythmSpec {
        name: "rolling",
        blurb: "A heavy sub that keeps rolling, with the low end off the bar. Driving, bouncy, and broken take priority.",
        match_any: false,
        bonus: 2.20,
        pulls: &[],
        controls: ROLLING,
        filter: None,
    },
    RhythmSpec {
        name: "bouncy",
        blurb: "The low band jumps off the bar and then repeats, as in a trance two-note bass.",
        match_any: true,
        bonus: 2.20,
        pulls: PULL_BOUNCY,
        controls: BOUNCY,
        filter: None,
    },
    RhythmSpec {
        name: "broken",
        blurb: "Amen-style peaks that step off the 4/4, or a tight repeating cell. The filter picks the band.",
        match_any: true,
        bonus: 2.30,
        pulls: PULL_BROKEN,
        controls: BROKEN,
        filter: Some(FilterDefault {
            kind: 1,
            lo: 2000.0,
            hi: 8000.0,
            level: 0.08,
            help: "Where the break is allowed to live. 0 low pass, 1 high pass, 2 band pass.",
        }),
    },
    RhythmSpec {
        name: "minimal",
        blurb: "Few hits, and each one is clear.",
        match_any: false,
        bonus: 1.40,
        pulls: &[],
        controls: MINIMAL,
        filter: None,
    },
    RhythmSpec {
        name: "percussive",
        blurb: "Tribal, jungle color, Brazilian funk: dense hits inside the filter. A broken match takes priority.",
        match_any: false,
        bonus: 1.50,
        pulls: &[],
        controls: PERCUSSIVE,
        filter: Some(FilterDefault {
            kind: 2,
            lo: 200.0,
            hi: 2000.0,
            level: 0.22,
            help: "Where the percussion is allowed to live. 0 low pass, 1 high pass, 2 band pass.",
        }),
    },
];
