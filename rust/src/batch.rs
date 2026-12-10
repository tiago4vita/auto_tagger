//! Scan a folder and analyze tracks in parallel.

use std::collections::HashSet;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::Sender;
use std::sync::Arc;

use rayon::prelude::*;

use crate::audio::load_slice;
use crate::classify::{classify_rhythm, classify_vibe};
use crate::dsp::analyze_samples;
use crate::model::{describe, TrackResult};
use crate::presets::Presets;
use crate::tags::{read_labels, write_labels};

const EXTENSIONS: &[&str] = &["mp3", "flac", "wav", "aiff", "aif", "m4a"];

pub fn collect_audio(root: &Path) -> Vec<PathBuf> {
    let mut files = Vec::new();
    walk(root, &mut files);
    files.sort();
    files
}

/// Audio files named directly, plus every audio file under a dropped folder.
pub fn collect_inputs(paths: &[PathBuf]) -> Vec<PathBuf> {
    let mut files = Vec::new();
    let mut seen = HashSet::new();
    for item in paths {
        if item.is_dir() {
            for path in collect_audio(item) {
                push_unique(&mut files, &mut seen, path);
            }
        } else if is_audio(item) {
            push_unique(&mut files, &mut seen, item.clone());
        }
    }
    files.sort();
    files
}

fn push_unique(files: &mut Vec<PathBuf>, seen: &mut HashSet<String>, path: PathBuf) {
    let key = path.to_string_lossy().to_lowercase();
    if seen.insert(key) {
        files.push(path);
    }
}

fn walk(dir: &Path, files: &mut Vec<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            walk(&path, files);
        } else if is_audio(&path) {
            files.push(path);
        }
    }
}

fn is_audio(path: &Path) -> bool {
    path.extension()
        .and_then(|ext| ext.to_str())
        .map(|ext| EXTENSIONS.iter().any(|name| ext.eq_ignore_ascii_case(name)))
        .unwrap_or(false)
}

pub fn default_workers() -> usize {
    std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4).clamp(1, 8)
}

pub fn analyze_path(path: &Path, presets: &Presets) -> TrackResult {
    let track = path.file_name().and_then(|name| name.to_str()).unwrap_or("track").to_string();
    let (existing_vibe, existing_rhythm) = read_labels(path);
    match load_slice(path) {
        Ok(samples) => {
            let features = analyze_samples(&samples);
            let (vibe, vibe_scores) = classify_vibe(&features);
            let (rhythm, rhythm_scores) = classify_rhythm(&features, presets);
            let details = describe(&features, &vibe, &rhythm, &vibe_scores, &rhythm_scores);
            TrackResult {
                path: path.display().to_string(),
                track,
                bpm: features.bpm,
                vibe,
                rhythm,
                existing_vibe,
                existing_rhythm,
                details,
                error: None,
                features: Some(features),
                vibe_scores,
                rhythm_scores,
            }
        }
        Err(err) => TrackResult {
            path: path.display().to_string(),
            track,
            bpm: 0.0,
            vibe: String::new(),
            rhythm: String::new(),
            existing_vibe,
            existing_rhythm,
            details: String::new(),
            error: Some(err),
            features: None,
            vibe_scores: Vec::new(),
            rhythm_scores: Vec::new(),
        },
    }
}

pub fn run_parallel(
    files: &[PathBuf],
    presets: Presets,
    workers: usize,
    tx: Sender<TrackResult>,
    done: Arc<AtomicUsize>,
) {
    let pool = rayon::ThreadPoolBuilder::new().num_threads(workers.max(1)).build();
    let Ok(pool) = pool else {
        for path in files {
            let _ = tx.send(analyze_path(path, &presets));
            done.fetch_add(1, Ordering::Relaxed);
        }
        return;
    };
    pool.install(|| {
        files.par_iter().for_each(|path| {
            let result = analyze_path(path, &presets);
            let _ = tx.send(result);
            done.fetch_add(1, Ordering::Relaxed);
        });
    });
}

pub fn write_preview(root: &Path, results: &[TrackResult]) -> Result<PathBuf, String> {
    let path = root.join("tag_preview.csv");
    let mut file = fs::File::create(&path).map_err(|err| err.to_string())?;
    writeln!(file, "path,bpm,vibe,rhythm,existing_vibe,existing_rhythm,error").map_err(|err| err.to_string())?;
    for result in results {
        writeln!(
            file,
            "{},{:.1},{},{},{},{},{}",
            csv(&result.path),
            result.bpm,
            csv(&result.vibe),
            csv(&result.rhythm),
            csv(&result.existing_vibe),
            csv(&result.existing_rhythm),
            csv(result.error.as_deref().unwrap_or(""))
        )
        .map_err(|err| err.to_string())?;
    }
    Ok(path)
}

fn csv(value: &str) -> String {
    if value.contains([',', '"', '\n']) {
        format!("\"{}\"", value.replace('"', "\"\""))
    } else {
        value.to_string()
    }
}

pub fn append_log(root: &Path, line: &str) {
    let path = root.join("auto_tagger.log");
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{line}");
    }
}

pub fn apply_one(result: &TrackResult) -> Result<(), String> {
    if result.error.is_some() || result.vibe.is_empty() {
        return Err(result.error.clone().unwrap_or_else(|| "Nothing to write".to_string()));
    }
    write_labels(Path::new(&result.path), &result.vibe, &result.rhythm)
}

