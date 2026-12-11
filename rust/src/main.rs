mod audio;
mod batch;
mod classify;
mod dsp;
mod gui;
mod model;
mod presets;
mod tags;

use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;

use crate::batch::{append_log, apply_one, collect_audio, default_workers, write_preview};
use crate::model::SLICE_SECONDS;
use crate::presets::Presets;

#[derive(Parser)]
#[command(
    name = "auto_tagger",
    about = "Analyze a music folder and write a Vibe (Comment) and a Rhythm (Grouping and Comment 2)."
)]
struct Cli {
    /// Music folder to scan, including subfolders.
    #[arg(long)]
    path: Option<PathBuf>,
    /// Analyze and write tag_preview.csv without modifying audio files.
    #[arg(long)]
    dry_run: bool,
    /// Replace Comment and Grouping even when both are already filled in.
    #[arg(long)]
    overwrite: bool,
    /// How many tracks to analyze at once. Default is the CPU count, capped at 8.
    #[arg(long)]
    workers: Option<usize>,
    /// Open the window.
    #[arg(long)]
    gui: bool,
}

fn main() -> ExitCode {
    let args = Cli::parse();
    if args.gui || args.path.is_none() {
        gui::launch(args.path);
        return ExitCode::SUCCESS;
    }
    match run_cli(&args) {
        Ok(code) => code,
        Err(err) => {
            eprintln!("{err}");
            ExitCode::from(2)
        }
    }
}

fn run_cli(args: &Cli) -> Result<ExitCode, String> {
    let root = args.path.clone().unwrap();
    if !root.exists() {
        return Err(format!("Path not found: {}", root.display()));
    }
    let files = collect_audio(&root);
    if files.is_empty() {
        println!("No audio files under {}", root.display());
        return Ok(ExitCode::SUCCESS);
    }
    let workers = args.workers.unwrap_or_else(default_workers).clamp(1, 8);
    let preset_path = presets::find_preset_file();
    let presets = presets::load_presets(&preset_path);
    let mode = if args.dry_run { "Preview" } else { "Tagging" };
    println!("{mode} {} file(s) with {workers} worker(s)", files.len());
    println!("Window: up to {SLICE_SECONDS:.0}s from 35% of each longer track");
    println!("Presets: {}", preset_path.display());
    append_log(&root, &format!("{mode} {} files workers={workers}", files.len()));
    let started = std::time::Instant::now();
    let results = analyze_all(&files, &presets, workers);
    let elapsed = started.elapsed().as_secs_f32();
    let mut wrote = 0usize;
    let mut failed = 0usize;
    for result in &results {
        if let Some(err) = &result.error {
            failed += 1;
            println!("error  {}  {err}", result.track);
            continue;
        }
        let filled = !result.existing_vibe.is_empty() && !result.existing_rhythm.is_empty();
        let action = if args.dry_run {
            "preview"
        } else if filled && !args.overwrite {
            "kept"
        } else {
            match apply_one(result) {
                Ok(()) => {
                    wrote += 1;
                    "wrote"
                }
                Err(err) => {
                    failed += 1;
                    println!("error  {}  {err}", result.track);
                    continue;
                }
            }
        };
        println!("{action}  {bpm:.0}  {vibe} / {rhythm}  {track}", bpm = result.bpm, vibe = result.vibe, rhythm = result.rhythm, track = result.track);
    }
    if args.dry_run {
        let csv = write_preview(&root, &results)?;
        println!("Preview: {}", csv.display());
    }
    println!("Finished in {elapsed:.1}s. wrote={wrote} failed={failed}");
    Ok(ExitCode::SUCCESS)
}

fn analyze_all(files: &[PathBuf], presets: &Presets, workers: usize) -> Vec<crate::model::TrackResult> {
    let (tx, rx) = std::sync::mpsc::channel();
    let done = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
    let presets = presets.clone();
    let files = files.to_vec();
    std::thread::spawn(move || {
        batch::run_parallel(&files, presets, workers, tx, done);
    })
    .join()
    .ok();
    let mut results: Vec<_> = rx.try_iter().collect();
    results.sort_by(|a, b| a.path.cmp(&b.path));
    results
}
