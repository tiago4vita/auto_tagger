//! Window: library with compare, and a modulator for the rhythm gates.

mod calibrate;
mod preferences;

use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver};
use std::sync::Arc;
use std::time::Instant;

use eframe::egui::{self, Color32, RichText};

use crate::batch::{append_log, apply_one, collect_inputs, default_workers, run_parallel};
use crate::classify::classify_rhythm;
use crate::model::{Features, TrackResult, RHYTHMS, VIBES};
use crate::presets::{self, Presets};

const SELECT: Color32 = Color32::from_rgb(0x2c, 0x35, 0x48);
const COMPARED: Color32 = Color32::from_rgb(0x1b, 0x24, 0x33);
const ENERGY: Color32 = Color32::from_rgb(0xff, 0xb0, 0x80);
const TONE: Color32 = Color32::from_rgb(0xc4, 0xb5, 0xfd);
const GROOVE: Color32 = Color32::from_rgb(0x7e, 0xb6, 0xff);
const SCORES: Color32 = Color32::from_rgb(0x8e, 0xb6, 0xff);

pub fn launch(initial: Option<PathBuf>) {
    let viewport = egui::ViewportBuilder::default().with_inner_size([1180.0, 760.0]).with_title("Auto Tagger");
    let options = eframe::NativeOptions { viewport, ..Default::default() };
    let app = App::new(initial);
    let _ = eframe::run_native("Auto Tagger", options, Box::new(|_cc| Ok(Box::new(app))));
}

struct App {
    folder: String,
    inputs: Vec<PathBuf>,
    pending_drop: Vec<PathBuf>,
    workers: usize,
    rows: Vec<TrackResult>,
    selected: Option<usize>,
    compare: Vec<usize>,
    presets: Presets,
    preset_path: PathBuf,
    status: String,
    incoming: Option<Receiver<TrackResult>>,
    total: usize,
    finished: Arc<AtomicUsize>,
    started: Option<Instant>,
    running: bool,
    confirm: Option<usize>,
    page: Page,
    undo: Vec<Presets>,
    redo: Vec<Presets>,
    cal_rhythm: String,
    hover_link: String,
    lcd: String,
    dirty: bool,
    gesture: bool,
    look: preferences::Look,
    visual_path: PathBuf,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Page {
    Library,
    Calibrate,
    Preferences,
}

impl App {
    fn new(initial: Option<PathBuf>) -> Self {
        let preset_path = presets::find_preset_file();
        let visual_path = preferences::path_beside(&preset_path);
        let look = preferences::load(&visual_path);
        let presets = presets::load_presets(&preset_path);
        let folder = initial.map(|path| path.display().to_string()).unwrap_or_default();
        Self {
            folder,
            inputs: Vec::new(),
            pending_drop: Vec::new(),
            workers: default_workers(),
            rows: Vec::new(),
            selected: None,
            compare: Vec::new(),
            presets,
            preset_path,
            status: "Drop files or a folder, or browse. Ctrl+Z undoes a calibration move.".to_string(),
            incoming: None,
            total: 0,
            finished: Arc::new(AtomicUsize::new(0)),
            started: None,
            running: false,
            confirm: None,
            page: Page::Library,
            undo: Vec::new(),
            redo: Vec::new(),
            cal_rhythm: "driving".to_string(),
            hover_link: String::new(),
            lcd: String::new(),
            dirty: false,
            gesture: false,
            look,
            visual_path,
        }
    }

    fn poll(&mut self, ctx: &egui::Context) {
        let Some(rx) = &self.incoming else {
            return;
        };
        while let Ok(row) = rx.try_recv() {
            self.rows.push(row);
        }
        let done = self.finished.load(Ordering::Relaxed);
        if self.running {
            let elapsed = self.started.map(|start| start.elapsed().as_secs_f32()).unwrap_or(0.0);
            self.status = format!("{done} / {}   {:.1}s", self.total, elapsed);
            ctx.request_repaint();
            if done >= self.total {
                self.running = false;
                self.incoming = None;
                self.status = format!("Done. {} tracks in {:.1}s. Select one, then Compare adds the others.", self.rows.len(), elapsed);
            }
        }
    }

    fn keys(&mut self, ctx: &egui::Context) {
        let typing = ctx.memory(|memory| memory.has_focus(egui::Id::new("folder")));
        if typing {
            return;
        }
        let (undo, redo) = ctx.input(|input| {
            let command = input.modifiers.command;
            let undo = command && !input.modifiers.shift && input.key_pressed(egui::Key::Z);
            let redo = command && (input.key_pressed(egui::Key::Y) || (input.modifiers.shift && input.key_pressed(egui::Key::Z)));
            (undo, redo)
        });
        if undo {
            self.undo_edit();
        } else if redo {
            self.redo_edit();
        }
    }

    fn flush_save(&mut self, ctx: &egui::Context) {
        let released = !ctx.input(|input| input.pointer.any_down());
        if released && self.gesture {
            if self.undo.last().is_some_and(|snapshot| snapshot == &self.presets) {
                self.undo.pop();
            }
            self.gesture = false;
        }
        if self.dirty && released {
            if let Err(err) = presets::save_presets(&self.presets, &self.preset_path) {
                self.status = err;
            }
            self.dirty = false;
        }
    }

    fn push_undo(&mut self) {
        self.undo.push(self.presets.clone());
        if self.undo.len() > 40 {
            self.undo.remove(0);
        }
        self.redo.clear();
        self.gesture = true;
    }

    fn set_preset(&mut self, rhythm: &str, key: &str, value: f64, started: bool) {
        if started {
            self.push_undo();
        }
        let Some(values) = self.presets.get_mut(rhythm) else {
            return;
        };
        let Some(slot) = values.get_mut(key) else {
            return;
        };
        if (*slot - value).abs() <= 1e-4 {
            return;
        }
        *slot = value;
        self.dirty = true;
        self.reclassify();
    }

    fn reclassify(&mut self) {
        let presets = self.presets.clone();
        for row in &mut self.rows {
            let Some(features) = row.features.clone() else {
                continue;
            };
            let (rhythm, scores) = classify_rhythm(&features, &presets);
            row.rhythm = rhythm;
            row.rhythm_scores = scores;
        }
    }

    fn undo_edit(&mut self) {
        let Some(previous) = self.undo.pop() else {
            return;
        };
        self.redo.push(self.presets.clone());
        self.presets = previous;
        self.reclassify();
        self.dirty = true;
        self.status = "Undid the last calibration move.".to_string();
    }

    fn redo_edit(&mut self) {
        let Some(next) = self.redo.pop() else {
            return;
        };
        self.undo.push(self.presets.clone());
        self.presets = next;
        self.reclassify();
        self.dirty = true;
        self.status = "Redid the calibration move.".to_string();
    }

    fn start(&mut self) {
        let paths = if self.inputs.is_empty() {
            let text = self.folder.trim().trim_matches('"');
            if text.is_empty() {
                self.status = "Drop audio files or pick a folder first.".to_string();
                return;
            }
            vec![PathBuf::from(text)]
        } else {
            self.inputs.clone()
        };
        self.launch_paths(paths);
    }

    fn launch_paths(&mut self, paths: Vec<PathBuf>) {
        if self.running {
            return;
        }
        let files = collect_inputs(&paths);
        if files.is_empty() {
            self.status = "No mp3, flac, wav, aiff, or m4a files in that drop.".to_string();
            return;
        }
        let log_root = files
            .first()
            .and_then(|path| path.parent())
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        self.rows.clear();
        self.selected = None;
        self.compare.clear();
        self.total = files.len();
        let count = files.len();
        self.finished = Arc::new(AtomicUsize::new(0));
        let (tx, rx) = mpsc::channel();
        let presets = self.presets.clone();
        let workers = self.workers;
        let done = Arc::clone(&self.finished);
        append_log(&log_root, &format!("analyze {} files workers={workers}", files.len()));
        std::thread::spawn(move || {
            run_parallel(&files, presets, workers, tx, done);
        });
        self.incoming = Some(rx);
        self.started = Some(Instant::now());
        self.running = true;
        self.status = format!("Analyzing {count} tracks…");
    }

    fn dropped(&mut self, ctx: &egui::Context) {
        let fresh: Vec<PathBuf> = ctx.input(|input| input.raw.dropped_files.iter().filter_map(|file| file.path.clone()).collect());
        if !fresh.is_empty() {
            self.pending_drop.extend(fresh);
            ctx.request_repaint();
            return;
        }
        if self.pending_drop.is_empty() {
            return;
        }
        let paths = std::mem::take(&mut self.pending_drop);
        if self.running {
            self.status = "Wait for this run to finish, then drop the files again.".to_string();
            return;
        }
        self.inputs = paths.clone();
        self.folder = drop_label(&paths);
        self.launch_paths(paths);
    }

    fn select(&mut self, index: usize) {
        self.compare.retain(|item| *item != index);
        self.selected = Some(index);
        if let Some(rhythm) = self.rows.get(index).map(|row| primary(&row.rhythm).to_string()) {
            if RHYTHMS.contains(&rhythm.as_str()) {
                self.cal_rhythm = rhythm;
            }
        }
    }

    fn toggle_compare(&mut self, index: usize) {
        if self.running || self.selected.is_none() || self.selected == Some(index) {
            return;
        }
        if let Some(pos) = self.compare.iter().position(|item| *item == index) {
            self.compare.remove(pos);
        } else {
            self.compare.push(index);
        }
    }

    fn compared(&self) -> Vec<usize> {
        let mut keys = Vec::new();
        if let Some(selected) = self.selected {
            if selected < self.rows.len() {
                keys.push(selected);
            }
        }
        for index in &self.compare {
            if *index < self.rows.len() && !keys.contains(index) {
                keys.push(*index);
            }
        }
        keys
    }
}

impl eframe::App for App {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        preferences::apply(ctx, &self.look);
        self.poll(ctx);
        self.keys(ctx);
        self.flush_save(ctx);
        self.dropped(ctx);
        egui::TopBottomPanel::top("bar").show(ctx, |ui| {
            ui.horizontal(|ui| {
                ui.heading(RichText::new("Auto Tagger").color(self.look.text()));
                ui.separator();
                if ui.selectable_label(self.page == Page::Library, "Library").clicked() {
                    self.page = Page::Library;
                }
                if ui.selectable_label(self.page == Page::Calibrate, "Calibrate").clicked() {
                    self.page = Page::Calibrate;
                }
                if ui.selectable_label(self.page == Page::Preferences, "Preferences").clicked() {
                    self.page = Page::Preferences;
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    ui.label(RichText::new(&self.status).color(self.look.muted()));
                });
            });
        });
        if self.page == Page::Library {
            egui::TopBottomPanel::bottom("details")
                .resizable(true)
                .default_height(240.0)
                .min_height(120.0)
                .frame(egui::Frame::new().inner_margin(egui::Margin::symmetric(6, 2)).fill(self.look.background()))
                .show(ctx, |ui| {
                    self.details(ui);
                });
        }
        egui::CentralPanel::default().show(ctx, |ui| match self.page {
            Page::Library => self.library(ui),
            Page::Calibrate => {
                egui::ScrollArea::vertical().show(ui, |ui| calibrate::show(self, ui));
            }
            Page::Preferences => {
                egui::ScrollArea::vertical().show(ui, |ui| {
                    if preferences::show(ui, &mut self.look) {
                        preferences::save(&self.visual_path, &self.look);
                    }
                });
            }
        });
        self.confirm_dialog(ctx);
    }
}

impl App {
    fn library(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            ui.label("Folder");
            let folder_width = (ui.available_width() - 460.0).max(240.0);
            let edited = ui.add(egui::TextEdit::singleline(&mut self.folder).id(egui::Id::new("folder")).desired_width(folder_width));
            if edited.changed() {
                self.inputs.clear();
            }
            if ui.button("Browse").clicked() {
                if let Some(path) = rfd::FileDialog::new().pick_folder() {
                    self.inputs.clear();
                    self.folder = path.display().to_string();
                }
            }
            ui.add(egui::Slider::new(&mut self.workers, 1..=8).text("workers"));
            if ui.add_enabled(!self.running, egui::Button::new("Analyze")).clicked() {
                self.start();
            }
        });
        ui.label(
            RichText::new("Select a track to unlock Compare. Each block below is one field, and each song is a shade of that field.")
                .color(self.look.muted()),
        );
        let mut select = None;
        let mut compare = None;
        let mut write_at = None;
        egui::ScrollArea::vertical().auto_shrink([false, false]).show(ui, |ui| {
            let row_width = ui.available_width();
            for (index, row) in self.rows.iter().enumerate() {
                let selected = self.selected == Some(index);
                let added = self.compare.contains(&index);
                let bg = if selected {
                    SELECT
                } else if added {
                    COMPARED
                } else if index % 2 == 0 {
                    self.look.surface()
                } else {
                    mix(self.look.surface(), self.look.text(), 0.06)
                };
                egui::Frame::new().fill(bg).inner_margin(6.0).show(ui, |ui| {
                    ui.set_min_width(row_width - 12.0);
                    ui.horizontal(|ui| {
                        ui.set_min_width(ui.available_width());
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if let Some(err) = &row.error {
                                ui.colored_label(Color32::from_rgb(0xff, 0x6b, 0x6b), err);
                            } else if ui.button(if row.existing_vibe.is_empty() && row.existing_rhythm.is_empty() { "Write" } else { "Rewrite" }).clicked() {
                                write_at = Some(index);
                            }
                            let unlocked = self.selected.is_some() && !self.running && row.error.is_none();
                            let compare_label = if selected {
                                "Base"
                            } else if added {
                                "Added"
                            } else {
                                "Compare"
                            };
                            if ui.add_enabled(unlocked, egui::Button::new(compare_label)).clicked() && !selected {
                                compare = Some(index);
                            }
                            if !row.existing_vibe.is_empty() || !row.existing_rhythm.is_empty() {
                                ui.label(RichText::new(format!("was {} / {}", row.existing_vibe, row.existing_rhythm)).color(self.look.muted()));
                            }
                            ui.colored_label(rhythm_color(&row.rhythm), &row.rhythm);
                            ui.colored_label(vibe_color(&row.vibe), &row.vibe);
                            ui.label(format!("{:.0}", row.bpm));
                            let name_width = ui.available_width();
                            ui.with_layout(egui::Layout::left_to_right(egui::Align::Center), |ui| {
                                ui.set_min_width(name_width);
                                ui.set_max_width(name_width);
                                let response = ui.add(
                                    egui::Label::new(RichText::new(&row.track))
                                        .wrap_mode(egui::TextWrapMode::Wrap)
                                        .sense(egui::Sense::click()),
                                );
                                if response.clicked() {
                                    select = Some(index);
                                }
                            });
                        });
                    });
                });
            }
        });
        if let Some(index) = select {
            self.select(index);
        }
        if let Some(index) = compare {
            self.toggle_compare(index);
        }
        if let Some(index) = write_at {
            self.confirm = Some(index);
        }
    }

    fn details(&mut self, ui: &mut egui::Ui) {
        let keys = self.compared();
        if keys.is_empty() {
            ui.label(RichText::new("Select a track to see the scores and the measurements behind the labels.").color(self.look.muted()));
            return;
        }
        let show_name = keys.len() > 1;
        egui::ScrollArea::vertical().auto_shrink([false, false]).show(ui, |ui| {
            ui.spacing_mut().item_spacing.y = 0.0;
            ui.spacing_mut().item_spacing.x = 0.0;
            let width = ui.available_width();
            ui.set_min_width(width);
            if !show_name {
                if let Some(row) = keys.first().and_then(|key| self.rows.get(*key)) {
                    ui.add(egui::Label::new(RichText::new(&row.track).strong()).truncate());
                }
            }
            let chosen_labels = ["vibe", "rhythm", "was"];
            section_title(ui, "Chosen", SCORES);
            grid_row(ui, width, None, &header_slots(&chosen_labels, show_name, &self.look), self.look.text_size);
            for (index, key) in keys.iter().enumerate() {
                let Some(row) = self.rows.get(*key) else { continue };
                let was = if row.existing_vibe.is_empty() && row.existing_rhythm.is_empty() {
                    "—".to_string()
                } else {
                    format!("{} / {}", blank(&row.existing_vibe), blank(&row.existing_rhythm))
                };
                let mut slots = Vec::new();
                if show_name {
                    let (fg, _) = field_shade(SCORES, index);
                    slots.push(name_slot(&row.track, fg));
                }
                slots.push(Slot { text: RichText::new(blank(&row.vibe)).color(vibe_color(&row.vibe)).monospace(), tip: field_tip("vibe").to_string() });
                slots.push(Slot { text: RichText::new(blank(&row.rhythm)).color(rhythm_color(&row.rhythm)).monospace(), tip: field_tip("rhythm").to_string() });
                slots.push(Slot { text: RichText::new(was).color(self.look.muted()).monospace(), tip: field_tip("was").to_string() });
                let (_, bg) = field_shade(SCORES, index);
                grid_row(ui, width, Some(bg), &slots, self.look.text_size);
            }
            measure_block(ui, width, "Energy", ENERGY, &keys, &self.rows, show_name, &[("BPM", "bpm", 1), ("RMS", "rms_mean", 3), ("slope", "rel_slope", 3), ("dyn", "dynamic_range_db", 1)], &self.look);
            measure_block(ui, width, "Tone", TONE, &keys, &self.rows, show_name, &[("cent", "centroid", 0), ("flat", "flatness", 3), ("harm", "harmonic_ratio", 2), ("maj", "majorness", 2), ("min", "minorness", 2)], &self.look);
            measure_block(
                ui,
                width,
                "Groove",
                GROOVE,
                &keys,
                &self.rows,
                show_name,
                &[
                    ("onsets", "onset_density", 2),
                    ("crest", "onset_crest", 2),
                    ("sub", "sub_ratio", 2),
                    ("hold", "sub_continuity", 2),
                    ("off", "bass_offbeat", 2),
                    ("grid", "beat_regularity", 2),
                    ("swing", "swing", 2),
                    ("phrase", "phrase_volatility", 2),
                    ("pitch", "pitch_volatility", 2),
                ],
                &self.look,
            );
            score_block(ui, width, "Vibe scores", SCORES, &keys, &self.rows, &VIBES, show_name, &self.look);
            score_block(ui, width, "Rhythm scores", Color32::from_rgb(0xff, 0x8a, 0x3d), &keys, &self.rows, &RHYTHMS, show_name, &self.look);
        });
    }

    fn confirm_dialog(&mut self, ctx: &egui::Context) {
        let Some(index) = self.confirm else {
            return;
        };
        let track = self.rows.get(index).map(|row| row.track.clone()).unwrap_or_default();
        let mut open = true;
        egui::Window::new("Write tags").collapsible(false).resizable(false).open(&mut open).show(ctx, |ui| {
            ui.label(format!("Replace Comment and Grouping on {track}?"));
            ui.horizontal(|ui| {
                if ui.button("Write").clicked() {
                    if let Some(row) = self.rows.get(index) {
                        match apply_one(row) {
                            Ok(()) => {
                                self.status = format!("Wrote {} / {} on {}", row.vibe, row.rhythm, row.track);
                                if let Some(row) = self.rows.get_mut(index) {
                                    row.existing_vibe = row.vibe.clone();
                                    row.existing_rhythm = row.rhythm.clone();
                                }
                            }
                            Err(err) => self.status = err,
                        }
                    }
                    self.confirm = None;
                }
                if ui.button("Cancel").clicked() {
                    self.confirm = None;
                }
            });
        });
        if !open {
            self.confirm = None;
        }
    }
}

fn measure_block(ui: &mut egui::Ui, width: f32, title: &str, color: Color32, keys: &[usize], rows: &[TrackResult], show_name: bool, fields: &[(&str, &str, usize)], look: &preferences::Look) {
    ui.add_space(6.0);
    section_title(ui, title, color);
    grid_row(ui, width, None, &header_slots(&fields.iter().map(|(label, _, _)| *label).collect::<Vec<_>>(), show_name, look), look.text_size);
    for (index, key) in keys.iter().enumerate() {
        let Some(row) = rows.get(*key) else { continue };
        let mut slots = Vec::new();
        if show_name {
            let (fg, _) = field_shade(color, index);
            slots.push(name_slot(&row.track, fg));
        }
        if let Some(features) = &row.features {
            for (_, field, digits) in fields {
                let number = read_feature(features, field);
                let text = if *field == "rel_slope" {
                    format!("{number:+.3}")
                } else {
                    match *digits {
                        0 => format!("{number:.0}"),
                        1 => format!("{number:.1}"),
                        3 => format!("{number:.3}"),
                        _ => format!("{number:.2}"),
                    }
                };
                let (low, high) = feature_span(field);
                slots.push(Slot { text: RichText::new(text).color(heat_color(number, low, high)).monospace(), tip: field_tip(field).to_string() });
            }
        } else {
            slots.push(Slot {
                text: RichText::new(row.error.clone().unwrap_or_else(|| "no measurements".to_string())).color(Color32::from_rgb(0xff, 0x6b, 0x6b)).monospace(),
                tip: String::new(),
            });
        }
        let (_, bg) = field_shade(color, index);
        grid_row(ui, width, Some(bg), &slots, look.text_size);
    }
}

fn score_block(ui: &mut egui::Ui, width: f32, title: &str, color: Color32, keys: &[usize], rows: &[TrackResult], names: &[&str], show_name: bool, look: &preferences::Look) {
    ui.add_space(6.0);
    section_title(ui, title, color);
    grid_row(ui, width, None, &header_slots(names, show_name, look), look.text_size);
    for (index, key) in keys.iter().enumerate() {
        let Some(row) = rows.get(*key) else { continue };
        let scores = if title.starts_with("Vibe") { &row.vibe_scores } else { &row.rhythm_scores };
        let mut slots = Vec::new();
        if show_name {
            let (fg, _) = field_shade(color, index);
            slots.push(name_slot(&row.track, fg));
        }
        for name in names {
            let value = scores.iter().find(|(label, _)| label == name).map(|(_, value)| *value).unwrap_or(0.0);
            let tip = format!("{}\nHigher is a stronger match.", field_tip(name));
            slots.push(Slot { text: RichText::new(format!("{value:.2}")).color(heat_color(value, 0.0, 2.0)).monospace(), tip });
        }
        let (_, bg) = field_shade(color, index);
        grid_row(ui, width, Some(bg), &slots, look.text_size);
    }
}

fn section_title(ui: &mut egui::Ui, title: &str, color: Color32) {
    ui.label(RichText::new(title).color(color).strong());
}

struct Slot {
    text: RichText,
    tip: String,
}

fn name_slot(track: &str, color: Color32) -> Slot {
    Slot { text: RichText::new(track).color(color).monospace(), tip: track.to_string() }
}

fn header_slots(labels: &[&str], show_name: bool, look: &preferences::Look) -> Vec<Slot> {
    let muted = look.muted();
    let mut slots = Vec::new();
    if show_name {
        slots.push(Slot { text: RichText::new("track").color(muted).monospace(), tip: "File name. The tail is cut when the values need the width.".to_string() });
    }
    for label in labels {
        let key = header_key(label);
        slots.push(Slot {
            text: RichText::new(*label).color(muted).monospace(),
            tip: field_tip(key).to_string(),
        });
    }
    slots
}

fn header_key(label: &str) -> &str {
    match label {
        "BPM" => "bpm",
        "RMS" => "rms_mean",
        "slope" => "rel_slope",
        "dyn" => "dynamic_range_db",
        "cent" => "centroid",
        "flat" => "flatness",
        "harm" => "harmonic_ratio",
        "maj" => "majorness",
        "min" => "minorness",
        "onsets" => "onset_density",
        "crest" => "onset_crest",
        "sub" => "sub_ratio",
        "hold" => "sub_continuity",
        "off" => "bass_offbeat",
        "grid" => "beat_regularity",
        "swing" => "swing",
        "phrase" => "phrase_volatility",
        "pitch" => "pitch_volatility",
        _ => label,
    }
}

fn grid_row(ui: &mut egui::Ui, width: f32, bg: Option<Color32>, slots: &[Slot], text_size: f32) {
    let height = text_size + 6.0;
    let count = slots.len().max(1);
    let (rect, _) = ui.allocate_exact_size(egui::vec2(width, height), egui::Sense::hover());
    if let Some(bg) = bg {
        ui.painter().rect_filled(rect, 0.0, bg);
    }
    let pointer = ui.input(|input| input.pointer.hover_pos());
    let mut x = rect.left();
    for (index, slot) in slots.iter().enumerate() {
        let slot_width = if index + 1 == count { (rect.right() - x).max(1.0) } else { width / count as f32 };
        let cell = egui::Rect::from_min_size(egui::pos2(x, rect.top()), egui::vec2(slot_width, height));
        x += slot_width;
        paint_slot(ui, cell, slot);
        if slot.tip.is_empty() {
            continue;
        }
        if pointer.is_some_and(|pos| cell.contains(pos)) {
            let id = ui.id().with(("field-tip", index, rect.top().to_bits()));
            egui::show_tooltip_at_pointer(ui.ctx(), ui.layer_id(), id, |ui| {
                ui.label(&slot.tip);
            });
        }
    }
}

fn paint_slot(ui: &egui::Ui, cell: egui::Rect, slot: &Slot) {
    let text: egui::WidgetText = slot.text.clone().into();
    let mut job = text.into_layout_job(ui.style(), egui::FontSelection::Default, egui::Align::Center);
    job.wrap.max_width = (cell.width() - 8.0).max(4.0);
    job.wrap.max_rows = 1;
    job.wrap.break_anywhere = true;
    let galley = ui.fonts(|fonts| fonts.layout_job(job));
    let pos = egui::pos2(cell.left() + 4.0, cell.center().y - galley.size().y * 0.5);
    ui.painter().galley(pos, galley, egui::Color32::PLACEHOLDER);
}

fn heat_color(value: f64, low: f64, high: f64) -> Color32 {
    let t = if high <= low { 0.0 } else { ((value - low) / (high - low)).clamp(0.0, 1.0) as f32 };
    let green = [0x3e_u8, 0xcf, 0x8e];
    let yellow = [0xff_u8, 0xd1, 0x66];
    let red = [0xff_u8, 0x5c, 0x5c];
    let (from, to, blend) = if t < 0.5 { (green, yellow, t * 2.0) } else { (yellow, red, (t - 0.5) * 2.0) };
    let channel = |index: usize| (from[index] as f32 + (to[index] as f32 - from[index] as f32) * blend).round() as u8;
    Color32::from_rgb(channel(0), channel(1), channel(2))
}

fn field_tip(field: &str) -> &'static str {
    match field {
        "bpm" => "Tempo of this minute, in beats per minute.",
        "rms_mean" => "Average loudness. Higher is louder.",
        "rel_slope" => "Loudness change per second. Rising builds tension. Falling lets it go.",
        "dynamic_range_db" => "Gap between the loud and quiet moments, in decibels.",
        "centroid" => "Brightness, in hertz. Higher is a brighter mix.",
        "flatness" => "How noisy the spectrum is. Low is tonal. High is hiss or distortion.",
        "harmonic_ratio" => "Share of the sound in stable tones rather than drums.",
        "majorness" => "How well the harmony fits a major scale. Higher leans warm.",
        "minorness" => "How well the harmony fits a minor scale. Higher leans dark.",
        "onset_density" => "Drum hits per second.",
        "onset_crest" => "How sharp the hits are against the bed. High means each hit is defined.",
        "sub_ratio" => "Share of energy in the sub, from 20 to 120 Hz.",
        "sub_continuity" => "How steadily the sub holds. High is a sub that does not let go.",
        "bass_offbeat" => "How much of the low end lands between the beats instead of on them.",
        "beat_regularity" => "How close the kicks sit to a straight grid.",
        "swing" => "How far the off-beats lean late.",
        "phrase_volatility" => "How much loudness jumps between phrases. Low is even. High is a drop or a lift.",
        "pitch_volatility" => "How much the mid-band pitch moves between phrases. Melody and filter movement live here.",
        "vibe" => "Emotion written to the Comment tag.",
        "rhythm" => "Drum and bass pattern written to Grouping.",
        "was" => "Vibe and rhythm already stored on the file.",
        "warm" => "Uplift and space. Full, even, and more major than dark. Low phrase movement.",
        "chill" => "Low tension and an even minute. A busy groove can still be chill if nothing is climbing.",
        "hypnotic" => "A repeating line that still moves, such as an acid filter, without becoming a drop.",
        "dark" => "Pressure and a dull, noisy, or minor spectrum. Not the same thing as quiet.",
        "peak" => "Impact. Phrases do not match each other, as in a drop.",
        "release" => "Tension letting go. The minute slopes down, or it falls after a crest.",
        "driving" => "Kicks and bass on the bar, with clear peaks and a sub that does not hold between the kicks.",
        "bouncy" => "The low note sits off the bar and jumps, then repeats. Trance two-note bass lives here.",
        "rolling" => "The sub holds under the drums, and the low end sits off the bar.",
        "broken" => "Hits that leave a straight 4/4, or a repeating cell in the bright band.",
        "minimal" => "Few hits, each one clear.",
        "percussive" => "Dense mid-band drums: tribal, funk, cumbia, phonk.",
        _ => "Measured on the one-minute slice.",
    }
}

fn feature_span(field: &str) -> (f64, f64) {
    match field {
        "bpm" => (70.0, 180.0),
        "rms_mean" => (0.015, 0.18),
        "rel_slope" => (-0.05, 0.05),
        "dynamic_range_db" => (3.0, 20.0),
        "centroid" => (400.0, 4500.0),
        "flatness" => (0.001, 0.25),
        "harmonic_ratio" => (0.2, 0.95),
        "majorness" | "minorness" => (0.0, 1.0),
        "onset_density" => (0.3, 8.0),
        "onset_crest" => (1.2, 5.5),
        "sub_ratio" => (0.0, 0.5),
        "sub_continuity" | "bass_offbeat" | "beat_regularity" => (0.0, 1.0),
        "swing" => (0.0, 0.5),
        "phrase_volatility" | "pitch_volatility" => (0.0, 0.4),
        _ => (0.0, 1.0),
    }
}

fn field_shade(base: Color32, index: usize) -> (Color32, Color32) {
    let step = (index % 6) as f32;
    let bg = mix(Color32::from_rgb(0x12, 0x16, 0x1e), base, 0.16 + step * 0.08);
    let fg = mix(base, Color32::WHITE, 0.42 + step * 0.08);
    (fg, bg)
}

fn mix(a: Color32, b: Color32, t: f32) -> Color32 {
    let t = t.clamp(0.0, 1.0);
    let channel = |left: u8, right: u8| (left as f32 + (right as f32 - left as f32) * t).round() as u8;
    Color32::from_rgb(channel(a.r(), b.r()), channel(a.g(), b.g()), channel(a.b(), b.b()))
}

fn read_feature(features: &Features, field: &str) -> f64 {
    match field {
        "bpm" => features.bpm,
        "rms_mean" => features.rms_mean,
        "rel_slope" => features.rel_slope,
        "dynamic_range_db" => features.dynamic_range_db,
        "centroid" => features.centroid,
        "flatness" => features.flatness,
        "harmonic_ratio" => features.harmonic_ratio,
        "majorness" => features.majorness,
        "minorness" => features.minorness,
        "onset_density" => features.onset_density,
        "onset_crest" => features.onset_crest,
        "sub_ratio" => features.sub_ratio,
        "sub_continuity" => features.sub_continuity,
        "bass_offbeat" => features.bass_offbeat,
        "beat_regularity" => features.beat_regularity,
        "swing" => features.swing,
        "phrase_volatility" => features.phrase_volatility,
        "pitch_volatility" => features.pitch_volatility,
        _ => 0.0,
    }
}

fn drop_label(paths: &[PathBuf]) -> String {
    if paths.len() == 1 {
        return paths[0].display().to_string();
    }
    let parents: Vec<PathBuf> = paths
        .iter()
        .map(|path| if path.is_dir() { path.clone() } else { path.parent().unwrap_or(path).to_path_buf() })
        .collect();
    if parents.iter().all(|path| path == &parents[0]) {
        format!("{}  ({} dropped)", parents[0].display(), paths.len())
    } else {
        format!("{} dropped files", paths.len())
    }
}

fn blank(value: &str) -> &str {
    if value.is_empty() { "—" } else { value }
}

fn primary(label: &str) -> &str {
    label.split('/').next().unwrap_or(label)
}

pub(super) fn vibe_color(label: &str) -> Color32 {
    match primary(label) {
        "chill" => Color32::from_rgb(0x7e, 0xb6, 0xff),
        "release" => Color32::from_rgb(0x8e, 0xb6, 0xff),
        "hypnotic" => Color32::from_rgb(0xc4, 0xb5, 0xfd),
        "dark" => Color32::from_rgb(0xa7, 0x8b, 0xfa),
        "warm" => Color32::from_rgb(0xff, 0xb0, 0x80),
        "peak" => Color32::from_rgb(0xff, 0x6b, 0x4a),
        _ => Color32::from_rgb(0xed, 0xf1, 0xf7),
    }
}

pub(super) fn rhythm_color(label: &str) -> Color32 {
    match primary(label) {
        "minimal" => Color32::from_rgb(0x93, 0xa0, 0xb5),
        "rolling" => Color32::from_rgb(0x6a, 0xa6, 0xff),
        "bouncy" => Color32::from_rgb(0xe7, 0xc1, 0x5a),
        "broken" => Color32::from_rgb(0xe7, 0xa0, 0xe0),
        "driving" => Color32::from_rgb(0xff, 0x8a, 0x3d),
        "percussive" => Color32::from_rgb(0xff, 0x5d, 0x73),
        _ => Color32::from_rgb(0xed, 0xf1, 0xf7),
    }
}
