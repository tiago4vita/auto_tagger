//! Window: library with compare, and a modulator for the rhythm gates.

mod calibrate;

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
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Page {
    Library,
    Calibrate,
}

impl App {
    fn new(initial: Option<PathBuf>) -> Self {
        let preset_path = presets::find_preset_file();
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
        theme(ctx);
        self.poll(ctx);
        self.keys(ctx);
        self.flush_save(ctx);
        self.dropped(ctx);
        egui::TopBottomPanel::top("bar").show(ctx, |ui| {
            ui.horizontal(|ui| {
                ui.heading(RichText::new("Auto Tagger").color(Color32::from_rgb(0xed, 0xf1, 0xf7)));
                ui.separator();
                if ui.selectable_label(self.page == Page::Library, "Library").clicked() {
                    self.page = Page::Library;
                }
                if ui.selectable_label(self.page == Page::Calibrate, "Calibrate").clicked() {
                    self.page = Page::Calibrate;
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    ui.label(RichText::new(&self.status).color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
                });
            });
        });
        if self.page == Page::Library {
            egui::TopBottomPanel::bottom("details").resizable(true).default_height(240.0).min_height(120.0).show(ctx, |ui| {
                self.details(ui);
            });
        }
        egui::CentralPanel::default().show(ctx, |ui| match self.page {
            Page::Library => self.library(ui),
            Page::Calibrate => {
                egui::ScrollArea::vertical().show(ui, |ui| calibrate::show(self, ui));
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
                .color(Color32::from_rgb(0x93, 0xa0, 0xb5)),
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
                    Color32::from_rgb(0x18, 0x1d, 0x27)
                } else {
                    Color32::from_rgb(0x21, 0x28, 0x36)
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
                                ui.label(RichText::new(format!("was {} / {}", row.existing_vibe, row.existing_rhythm)).color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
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
            ui.label(RichText::new("Select a track to see the scores and the measurements behind the labels.").color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
            return;
        }
        egui::ScrollArea::both().auto_shrink([false, false]).show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            section_title(ui, "Chosen", SCORES);
            let chosen_name = name_width(ui, 160.0 + 140.0 + 220.0);
            header_row(ui, &["", "vibe", "rhythm", "was"], chosen_name, &[160.0, 140.0, 220.0]);
            for (index, key) in keys.iter().enumerate() {
                let Some(row) = self.rows.get(*key) else { continue };
                let was = if row.existing_vibe.is_empty() && row.existing_rhythm.is_empty() {
                    "—".to_string()
                } else {
                    format!("{} / {}", blank(&row.existing_vibe), blank(&row.existing_rhythm))
                };
                shade_row(
                    ui,
                    index,
                    SCORES,
                    &[
                        RichText::new(&row.track).monospace(),
                        RichText::new(blank(&row.vibe)).color(vibe_color(&row.vibe)).monospace(),
                        RichText::new(blank(&row.rhythm)).color(rhythm_color(&row.rhythm)).monospace(),
                        RichText::new(was).monospace(),
                    ],
                    chosen_name,
                    &[160.0, 140.0, 220.0],
                );
            }
            measure_block(ui, "Energy", ENERGY, &keys, &self.rows, &[("BPM", "bpm", 1), ("RMS", "rms_mean", 3), ("slope", "rel_slope", 3), ("dyn", "dynamic_range_db", 1)]);
            measure_block(ui, "Tone", TONE, &keys, &self.rows, &[("cent", "centroid", 0), ("flat", "flatness", 3), ("harm", "harmonic_ratio", 2), ("maj", "majorness", 2), ("min", "minorness", 2)]);
            measure_block(
                ui,
                "Groove",
                GROOVE,
                &keys,
                &self.rows,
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
            );
            score_block(ui, "Vibe scores", SCORES, &keys, &self.rows, &VIBES, true);
            score_block(ui, "Rhythm scores", Color32::from_rgb(0xff, 0x8a, 0x3d), &keys, &self.rows, &RHYTHMS, false);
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

fn measure_block(ui: &mut egui::Ui, title: &str, color: Color32, keys: &[usize], rows: &[TrackResult], fields: &[(&str, &str, usize)]) {
    ui.add_space(8.0);
    section_title(ui, title, color);
    let mut headers = vec![""];
    headers.extend(fields.iter().map(|(label, _, _)| *label));
    let widths: Vec<f32> = fields.iter().map(|_| 72.0).collect();
    let name = name_width(ui, 72.0 * fields.len() as f32);
    header_row(ui, &headers, name, &widths);
    for (index, key) in keys.iter().enumerate() {
        let Some(row) = rows.get(*key) else { continue };
        let mut cells = vec![RichText::new(&row.track).monospace()];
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
                cells.push(RichText::new(text).monospace());
            }
        } else {
            cells.push(RichText::new(row.error.clone().unwrap_or_else(|| "no measurements".to_string())).monospace());
        }
        shade_row(ui, index, color, &cells, name, &widths);
    }
}

fn score_block(ui: &mut egui::Ui, title: &str, color: Color32, keys: &[usize], rows: &[TrackResult], names: &[&str], vibe: bool) {
    ui.add_space(8.0);
    section_title(ui, title, color);
    let mut headers = vec![""];
    headers.extend(names.iter().copied());
    let column = if vibe { 72.0 } else { 92.0 };
    let widths: Vec<f32> = names.iter().map(|_| column).collect();
    let name = name_width(ui, column * names.len() as f32);
    header_row(ui, &headers, name, &widths);
    for (index, key) in keys.iter().enumerate() {
        let Some(row) = rows.get(*key) else { continue };
        let scores = if vibe { &row.vibe_scores } else { &row.rhythm_scores };
        let mut cells = vec![RichText::new(&row.track).monospace()];
        for name in names {
            let value = scores.iter().find(|(label, _)| label == name).map(|(_, value)| *value).unwrap_or(0.0);
            let tone = if vibe { vibe_color(name) } else { rhythm_color(name) };
            cells.push(RichText::new(format!("{value:.2}")).color(tone).monospace());
        }
        shade_row(ui, index, color, &cells, name, &widths);
    }
}

fn section_title(ui: &mut egui::Ui, title: &str, color: Color32) {
    ui.label(RichText::new(title).color(color).strong());
}

fn name_width(ui: &egui::Ui, reserved: f32) -> f32 {
    (ui.available_width() - reserved - 16.0).max(160.0)
}

fn header_row(ui: &mut egui::Ui, labels: &[&str], name_width: f32, widths: &[f32]) {
    ui.set_min_width(ui.available_width());
    ui.horizontal(|ui| {
        for (index, label) in labels.iter().enumerate() {
            let width = if index == 0 { name_width } else { widths.get(index - 1).copied().unwrap_or(72.0) };
            ui.add_sized([width, 16.0], egui::Label::new(RichText::new(*label).size(11.0).color(Color32::from_rgb(0x93, 0xa0, 0xb5)).monospace()));
        }
    });
}

fn shade_row(ui: &mut egui::Ui, index: usize, base: Color32, cells: &[RichText], name_width: f32, widths: &[f32]) {
    let (fg, bg) = field_shade(base, index);
    egui::Frame::new().fill(bg).inner_margin(4.0).show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.horizontal(|ui| {
            for (cell_index, cell) in cells.iter().enumerate() {
                let width = if cell_index == 0 { name_width } else { widths.get(cell_index - 1).copied().unwrap_or(72.0) };
                let text = if cell_index == 0 { cell.clone().color(fg) } else { cell.clone() };
                if cell_index == 0 {
                    ui.scope(|ui| {
                        ui.set_min_width(width);
                        ui.set_max_width(width);
                        ui.add(egui::Label::new(text).wrap_mode(egui::TextWrapMode::Wrap));
                    });
                } else {
                    ui.add_sized([width, 16.0], egui::Label::new(text));
                }
            }
        });
    });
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

fn theme(ctx: &egui::Context) {
    let mut visuals = egui::Visuals::dark();
    visuals.window_fill = Color32::from_rgb(0x10, 0x13, 0x18);
    visuals.panel_fill = Color32::from_rgb(0x10, 0x13, 0x18);
    visuals.extreme_bg_color = Color32::from_rgb(0x18, 0x1d, 0x27);
    visuals.faint_bg_color = Color32::from_rgb(0x21, 0x28, 0x36);
    visuals.override_text_color = Some(Color32::from_rgb(0xed, 0xf1, 0xf7));
    visuals.widgets.noninteractive.bg_fill = Color32::from_rgb(0x18, 0x1d, 0x27);
    visuals.widgets.inactive.bg_fill = Color32::from_rgb(0x21, 0x28, 0x36);
    visuals.selection.bg_fill = Color32::from_rgb(0xff, 0x8a, 0x3d);
    ctx.set_visuals(visuals);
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
