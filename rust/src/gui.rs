//! Window: pick a folder, analyze in parallel, write a row when you confirm.

use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver};
use std::sync::Arc;
use std::time::Instant;

use eframe::egui::{self, Color32, RichText};

use crate::batch::{append_log, apply_one, collect_audio, default_workers, run_parallel};
use crate::model::TrackResult;
use crate::presets::{self, Presets};

pub fn launch(initial: Option<PathBuf>) {
    let viewport = egui::ViewportBuilder::default().with_inner_size([1100.0, 720.0]).with_title("Auto Tagger");
    let options = eframe::NativeOptions { viewport, ..Default::default() };
    let app = App::new(initial);
        let _ = eframe::run_native("Auto Tagger", options, Box::new(|_cc| Ok(Box::new(app))));
}

struct App {
    folder: String,
    workers: usize,
    rows: Vec<TrackResult>,
    selected: Option<usize>,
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
            workers: default_workers(),
            rows: Vec::new(),
            selected: None,
            presets,
            preset_path,
            status: "Drop a folder, or browse.".to_string(),
            incoming: None,
            total: 0,
            finished: Arc::new(AtomicUsize::new(0)),
            started: None,
            running: false,
            confirm: None,
            page: Page::Library,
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
                self.status = format!("Done. {} tracks in {:.1}s. Nothing was written yet.", self.rows.len(), elapsed);
            }
        }
    }

    fn start(&mut self) {
        if self.running {
            return;
        }
        let root = PathBuf::from(self.folder.trim());
        if !root.is_dir() {
            self.status = "Pick a folder first.".to_string();
            return;
        }
        let files = collect_audio(&root);
        if files.is_empty() {
            self.status = "No mp3, flac, wav, aiff, or m4a files in that folder.".to_string();
            return;
        }
        self.rows.clear();
        self.selected = None;
        self.total = files.len();
        let count = files.len();
        self.finished = Arc::new(AtomicUsize::new(0));
        let (tx, rx) = mpsc::channel();
        let presets = self.presets.clone();
        let workers = self.workers;
        let done = Arc::clone(&self.finished);
        append_log(&root, &format!("analyze {} files workers={workers}", files.len()));
        std::thread::spawn(move || {
            run_parallel(&files, presets, workers, tx, done);
        });
        self.incoming = Some(rx);
        self.started = Some(Instant::now());
        self.running = true;
        self.status = format!("Analyzing {count} tracks…");
    }

    fn dropped(&mut self, ctx: &egui::Context) {
        let dropped = ctx.input(|input| {
            input.raw.dropped_files.iter().filter_map(|file| file.path.clone()).next()
        });
        if let Some(path) = dropped {
            let folder = if path.is_dir() { path } else { path.parent().unwrap_or(&path).to_path_buf() };
            self.folder = folder.display().to_string();
            self.start();
        }
    }
}

impl eframe::App for App {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        theme(ctx);
        self.poll(ctx);
        self.dropped(ctx);
        egui::CentralPanel::default().show(ctx, |ui| {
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
            ui.separator();
            match self.page {
                Page::Library => self.library(ui),
                Page::Calibrate => self.calibrate(ui),
            }
        });
        self.confirm_dialog(ctx);
    }
}

impl App {
    fn library(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            ui.label("Folder");
            ui.add(egui::TextEdit::singleline(&mut self.folder).desired_width(520.0));
            if ui.button("Browse").clicked() {
                if let Some(path) = rfd::FileDialog::new().pick_folder() {
                    self.folder = path.display().to_string();
                }
            }
            ui.add(egui::Slider::new(&mut self.workers, 1..=8).text("workers"));
            let analyze = ui.add_enabled(!self.running, egui::Button::new("Analyze"));
            if analyze.clicked() {
                self.start();
            }
        });
        ui.label(
            RichText::new("One minute from 35% of each track. Analyze does not write tags. Write asks before it replaces a label.")
                .color(Color32::from_rgb(0x93, 0xa0, 0xb5)),
        );
        ui.add_space(6.0);
        let mut write_at = None;
        egui::ScrollArea::vertical().show(ui, |ui| {
            for (index, row) in self.rows.iter().enumerate() {
                let selected = self.selected == Some(index);
                let bg = if selected {
                    Color32::from_rgb(0x2c, 0x35, 0x48)
                } else if index % 2 == 0 {
                    Color32::from_rgb(0x18, 0x1d, 0x27)
                } else {
                    Color32::from_rgb(0x21, 0x28, 0x36)
                };
                egui::Frame::new().fill(bg).inner_margin(6.0).show(ui, |ui| {
                    ui.horizontal(|ui| {
                        if ui.selectable_label(selected, &row.track).clicked() {
                            self.selected = Some(index);
                        }
                        ui.label(format!("{:.0}", row.bpm));
                        ui.colored_label(vibe_color(&row.vibe), &row.vibe);
                        ui.colored_label(rhythm_color(&row.rhythm), &row.rhythm);
                        if !row.existing_vibe.is_empty() || !row.existing_rhythm.is_empty() {
                            ui.label(
                                RichText::new(format!("was {} / {}", row.existing_vibe, row.existing_rhythm))
                                    .color(Color32::from_rgb(0x93, 0xa0, 0xb5)),
                            );
                        }
                        if let Some(err) = &row.error {
                            ui.colored_label(Color32::from_rgb(0xff, 0x6b, 0x6b), err);
                        } else if ui.button(if row.existing_vibe.is_empty() && row.existing_rhythm.is_empty() { "Write" } else { "Rewrite" }).clicked()
                        {
                            write_at = Some(index);
                        }
                    });
                });
            }
            if let Some(index) = self.selected {
                if let Some(row) = self.rows.get(index) {
                    ui.separator();
                    ui.label(RichText::new(&row.details).monospace());
                }
            }
        });
        if let Some(index) = write_at {
            self.confirm = Some(index);
        }
    }

    fn confirm_dialog(&mut self, ctx: &egui::Context) {
        let Some(index) = self.confirm else {
            return;
        };
        let track = self.rows.get(index).map(|row| row.track.clone()).unwrap_or_default();
        let mut open = true;
        egui::Window::new("Write tags")
            .collapsible(false)
            .resizable(false)
            .open(&mut open)
            .show(ctx, |ui| {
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

    fn calibrate(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            ui.label(format!("Preset file: {}", self.preset_path.display()));
            if ui.button("Save").clicked() {
                match presets::save_presets(&self.presets, &self.preset_path) {
                    Ok(()) => self.status = format!("Saved {}", self.preset_path.display()),
                    Err(err) => self.status = err,
                }
            }
            if ui.button("Reset all").clicked() {
                self.presets = presets::default_presets();
                self.status = "Defaults restored in memory. Save to write the file.".to_string();
            }
        });
        ui.label(
            RichText::new("These are the same gates the analyzer uses. A match adds the bonus and can pull points off another rhythm.")
                .color(Color32::from_rgb(0x93, 0xa0, 0xb5)),
        );
        egui::ScrollArea::vertical().show(ui, |ui| {
            for spec in presets::specs() {
                egui::CollapsingHeader::new(spec.name).default_open(false).show(ui, |ui| {
                    ui.label(spec.blurb);
                    slider(ui, &mut self.presets, spec.name, "bonus", "Bonus", "Points added when the definition matches.", 0.0, 4.0);
                    for pull in spec.pulls {
                        slider(ui, &mut self.presets, spec.name, pull.key, pull.key, pull.help, 0.0, 3.0);
                    }
                    if let Some(filter) = spec.filter {
                        slider(ui, &mut self.presets, spec.name, "filter_type", "Filter 0 LP / 1 HP / 2 BP", filter.help, 0.0, 2.0);
                        slider(ui, &mut self.presets, spec.name, "filter_lo", "Low Hz", filter.help, 20.0, 8000.0);
                        slider(ui, &mut self.presets, spec.name, "filter_hi", "High Hz", filter.help, 20.0, 8000.0);
                        slider(ui, &mut self.presets, spec.name, "filter_level", "Amount", filter.help, 0.0, 1.0);
                    }
                    let mut last_group = "";
                    for control in spec.controls {
                        if control.group != last_group {
                            ui.label(RichText::new(control.group).strong());
                            last_group = control.group;
                        }
                        slider(ui, &mut self.presets, spec.name, control.key, control.label, control.help, control.lo, control.hi);
                    }
                });
            }
        });
    }
}

fn slider(ui: &mut egui::Ui, presets: &mut Presets, rhythm: &str, key: &str, label: &str, help: &str, lo: f64, hi: f64) {
    let Some(values) = presets.get_mut(rhythm) else {
        return;
    };
    let Some(slot) = values.get_mut(key) else {
        return;
    };
    let mut value = *slot as f32;
    ui.add(egui::Slider::new(&mut value, lo as f32..=hi as f32).text(label)).on_hover_text(help);
    *slot = value as f64;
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

fn vibe_color(label: &str) -> Color32 {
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

fn rhythm_color(label: &str) -> Color32 {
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
