//! One rhythm at a time, drawn as a small modulator. The selected song lights the strips it matches.

use eframe::egui::{self, Color32, Id, Pos2, Rect, RichText, Sense, Stroke, Vec2};

use crate::model::Features;
use crate::model::Feat;
use crate::presets::{self, Control};

use super::{rhythm_color, App};

#[derive(Clone, Copy, PartialEq, Eq)]
enum ModKind {
    Knob,
    Fader,
    Rocker,
}

pub(super) fn show(app: &mut App, ui: &mut egui::Ui) {
    let song = app.selected.and_then(|index| app.rows.get(index).and_then(|row| row.features.clone()));
    let song_label = app.selected.and_then(|index| app.rows.get(index).map(|row| row.track.clone()));
    let song_rhythm = app.selected.and_then(|index| app.rows.get(index).map(|row| row.rhythm.clone()));

    ui.horizontal(|ui| {
        for spec in presets::specs() {
            let on = app.cal_rhythm == spec.name;
            let text = RichText::new(spec.name).color(rhythm_color(spec.name));
            if ui.selectable_label(on, text).on_hover_text(spec.blurb).clicked() {
                app.cal_rhythm = spec.name.to_string();
            }
        }
        if ui.button("reset").on_hover_text("Put this rhythm back to the numbers it shipped with.").clicked() {
            app.push_undo();
            let defaults = presets::default_presets();
            if let Some(values) = defaults.get(&app.cal_rhythm) {
                app.presets.insert(app.cal_rhythm.clone(), values.clone());
                app.dirty = true;
                app.reclassify();
            }
        }
        ui.label(RichText::new("Ctrl+Z undoes a move").color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
    });

    let rhythm_name = app.cal_rhythm.clone();
    let Some(spec) = presets::specs().iter().find(|spec| spec.name == rhythm_name) else {
        return;
    };
    ui.label(RichText::new(spec.blurb).color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
    if let Some(name) = &song_label {
        let rhythm = song_rhythm.unwrap_or_default();
        ui.horizontal(|ui| {
            ui.label("Song");
            ui.label(RichText::new(name).strong());
            ui.colored_label(rhythm_color(&rhythm), &rhythm);
        });
    } else {
        ui.label(RichText::new("Select a track in Library. Its measurements light the strips below.").color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
    }

    let values = app.presets.get(&rhythm_name).cloned().unwrap_or_default();
    if let Some(filter) = spec.filter {
        let passed = song.as_ref().map(|features| presets::listen_passes(features, spec, &values));
        led_title(ui, "listen", rhythm_color(spec.name), passed, filter.help);
        let kind = values.get("filter_type").copied().unwrap_or(filter.kind as f64).round() as i32;
        ui.horizontal(|ui| {
            for (value, label) in [(0, "low pass"), (1, "high pass"), (2, "band pass")] {
                if ui.selectable_label(kind == value, label).on_hover_text(filter.help).clicked() {
                    app.set_preset(&rhythm_name, "filter_type", value as f64, true);
                }
            }
        });
        let share = song.as_ref().and_then(|features| presets::listen_share(features, &values));
        ui.horizontal(|ui| {
            let low_label = if kind == 2 { "low" } else { "cutoff" };
            knob_row(app, ui, &rhythm_name, "filter_lo", low_label, "Low edge of a band pass, or the cutoff of a low pass or high pass.", 40.0, 8000.0, ModKind::Knob, true, 0, None, None, None);
            if kind == 2 {
                knob_row(app, ui, &rhythm_name, "filter_hi", "high", "Top of the band pass.", 40.0, 8000.0, ModKind::Knob, true, 0, None, None, None);
            }
            let level = values.get("filter_level").copied().unwrap_or(filter.level);
            let level_ok = share.map(|heard| heard >= level);
            knob_row(app, ui, &rhythm_name, "filter_level", "amount", "Share of the 20 Hz–8 kHz energy that has to sit inside the filter.", 0.0, 1.0, ModKind::Fader, false, 2, None, share, level_ok);
        });
        if let Some(heard) = share {
            ui.label(RichText::new(format!("song inside the filter  {heard:.2}")).color(Color32::from_rgb(0xed, 0xf1, 0xf7)));
        }
    }

    draw_groups(app, ui, spec, song.as_ref(), &values);

    ui.separator();
    ui.label(RichText::new("OUTPUT").color(rhythm_color(spec.name)).strong());
    ui.horizontal(|ui| {
        knob_row(app, ui, spec.name, "bonus", "boost", "Points added when the definition matches.", 0.0, 4.0, ModKind::Fader, false, 2, None, None, None);
        for pull in spec.pulls {
            let label = pull.key.trim_start_matches("pull_");
            knob_row(app, ui, spec.name, pull.key, label, pull.help, 0.0, 3.0, ModKind::Fader, false, 2, None, None, None);
        }
    });

    ui.add_space(6.0);
    ui.label(RichText::new(&app.lcd).monospace().color(Color32::from_rgb(0xed, 0xf1, 0xf7)));
}

fn draw_groups(app: &mut App, ui: &mut egui::Ui, spec: &presets::RhythmSpec, song: Option<&Features>, values: &presets::Values) {
    let groups = song.map(|features| presets::group_matches(features, spec, values));
    let mut index = 0;
    while index < spec.controls.len() {
        let group = spec.controls[index].group;
        let start = index;
        while index < spec.controls.len() && spec.controls[index].group == group {
            index += 1;
        }
        let passed = groups.as_ref().and_then(|rows| rows.iter().find(|(name, _)| *name == group).map(|(_, ok)| *ok));
        let help = if spec.match_any {
            "Either path can match. This strip is one path."
        } else {
            "Every control in this strip has to match."
        };
        led_title(ui, group, rhythm_color(spec.name), passed, help);
        ui.horizontal(|ui| {
            for control in &spec.controls[start..index] {
                let threshold = values.get(control.key).copied().unwrap_or(control.default);
                let measured = song.map(|features| features.get(control.feature));
                let rule_ok = song.map(|features| presets::rule_passes(features, control, threshold));
                knob_row(
                    app,
                    ui,
                    spec.name,
                    control.key,
                    control.label,
                    control.help,
                    control.lo,
                    control.hi,
                    mod_kind(control),
                    false,
                    if control.feature == Feat::OnsetDensity { 1 } else { 2 },
                    Some(control.feature),
                    measured,
                    rule_ok,
                );
            }
        });
    }
}

fn mod_kind(control: &Control) -> ModKind {
    match control.feature {
        Feat::OnsetDensity | Feat::OnsetCrest => ModKind::Fader,
        Feat::Swing | Feat::Syncopation | Feat::BassOffbeat => ModKind::Rocker,
        _ => ModKind::Knob,
    }
}

fn led_title(ui: &mut egui::Ui, title: &str, color: Color32, passed: Option<bool>, help: &str) {
    ui.horizontal(|ui| {
        let (rect, _) = ui.allocate_exact_size(Vec2::splat(8.0), Sense::hover());
        let led = match passed {
            Some(true) => Color32::from_rgb(0x3e, 0xcf, 0x8e),
            Some(false) => Color32::from_rgb(0xff, 0x6b, 0x6b),
            None => Color32::from_rgb(0x31, 0x38, 0x4a),
        };
        ui.painter().circle_filled(rect.center(), 4.0, led);
        ui.label(RichText::new(title.to_uppercase()).color(color).strong()).on_hover_text(help);
    });
}

fn knob_row(
    app: &mut App,
    ui: &mut egui::Ui,
    rhythm: &str,
    key: &str,
    label: &str,
    help: &str,
    lo: f64,
    hi: f64,
    kind: ModKind,
    log: bool,
    digits: usize,
    feature: Option<Feat>,
    song: Option<f64>,
    rule_ok: Option<bool>,
) {
    let current = app.presets.get(rhythm).and_then(|values| values.get(key)).copied().unwrap_or(lo);
    let link = presets::link_id(key, feature);
    let linked = !link.is_empty() && app.hover_link == link;
    let (low_word, high_word) = if log { ("low", "high") } else { presets::poles(key, feature) };
    let id = ui.make_persistent_id((rhythm, key));
    let edited = modulator(ui, id, label, help, current, lo, hi, kind, log, digits, low_word, high_word, link_color(link), linked && !link.is_empty(), song, rule_ok);
    if let Some((value, started, hovered, line)) = edited {
        if hovered {
            app.hover_link = link.to_string();
            app.lcd = line;
        }
        if started || (value - current).abs() > 1e-4 {
            app.set_preset(rhythm, key, value, started);
        }
    }
}

fn modulator(
    ui: &mut egui::Ui,
    _id: Id,
    label: &str,
    help: &str,
    value: f64,
    lo: f64,
    hi: f64,
    kind: ModKind,
    log: bool,
    digits: usize,
    low_word: &str,
    high_word: &str,
    link: Color32,
    linked: bool,
    song: Option<f64>,
    rule_ok: Option<bool>,
) -> Option<(f64, bool, bool, String)> {
    let mut next = value;
    let mut started = false;
    let edited = ui.vertical(|ui| {
        ui.set_width(92.0);
        ui.label(RichText::new(label).size(11.0)).on_hover_text(help);
        let (rect, response) = ui.allocate_exact_size(Vec2::new(86.0, 58.0), Sense::click_and_drag());
        if response.drag_started() {
            started = true;
        }
        if response.dragged() {
            let delta = response.drag_delta();
            let travel = match kind {
                ModKind::Rocker => -delta.x / 70.0,
                _ => -delta.y / 70.0,
            };
            let unit = to_unit(next, lo, hi, log) + travel;
            next = from_unit(unit, lo, hi, log);
        }
        if response.hovered() {
            let wheel = ui.input(|input| input.smooth_scroll_delta.y);
            if wheel.abs() > 0.0 {
                started = started || (next - value).abs() < 1e-9;
                let unit = to_unit(next, lo, hi, log) + wheel / 600.0;
                next = from_unit(unit, lo, hi, log);
            }
        }
        paint_mod(ui, rect, to_unit(next, lo, hi, log), song.map(|heard| to_unit(heard, lo, hi, log)), kind, link, linked);
        ui.horizontal(|ui| {
            ui.label(RichText::new(low_word).size(9.0).color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                ui.label(RichText::new(high_word).size(9.0).color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
            });
        });
        let shown = if log { format!("{next:.0} Hz") } else { format!("{next:.digits$}") };
        let color = match rule_ok {
            Some(true) => Color32::from_rgb(0x3e, 0xcf, 0x8e),
            Some(false) => Color32::from_rgb(0xff, 0x6b, 0x6b),
            None => Color32::from_rgb(0xff, 0x8a, 0x3d),
        };
        ui.label(RichText::new(shown).monospace().color(color));
        if let Some(heard) = song {
            let heard_text = if log { format!("song {heard:.0}") } else { format!("song {heard:.digits$}") };
            ui.label(RichText::new(heard_text).size(10.0).color(Color32::from_rgb(0x93, 0xa0, 0xb5)));
        }
        let hovered = response.hovered() || response.dragged();
        let line = if let Some(heard) = song {
            format!("{label}. {help}  Song measures {heard:.3}.")
        } else {
            format!("{label}. {help}")
        };
        (next, started, hovered, line)
    });
    Some(edited.inner)
}

fn paint_mod(ui: &egui::Ui, rect: Rect, unit: f32, song: Option<f32>, kind: ModKind, link: Color32, linked: bool) {
    let painter = ui.painter();
    let unit = unit.clamp(0.0, 1.0);
    match kind {
        ModKind::Knob => {
            let center = rect.center();
            let radius = 20.0;
            painter.circle_filled(center, radius, Color32::from_rgb(0x21, 0x28, 0x36));
            let width = if linked { 2.5_f32 } else { 1.2_f32 };
            painter.circle_stroke(center, radius + 3.0, Stroke::new(width, link));
            let start = 120_f32.to_radians();
            let sweep = 300_f32.to_radians();
            let angle = start + unit * sweep;
            let tip = center + Vec2::new(angle.cos(), angle.sin()) * (radius - 4.0);
            painter.line_segment([center, tip], Stroke::new(2.0_f32, Color32::from_rgb(0xff, 0x8a, 0x3d)));
            painter.circle_filled(center, 3.0, Color32::from_rgb(0xed, 0xf1, 0xf7));
            if let Some(song_unit) = song {
                let song_angle = start + song_unit.clamp(0.0, 1.0) * sweep;
                let dot = center + Vec2::new(song_angle.cos(), song_angle.sin()) * (radius - 2.0);
                painter.circle_filled(dot, 2.5, Color32::WHITE);
            }
        }
        ModKind::Fader => {
            let track = Rect::from_center_size(rect.center(), Vec2::new(8.0, 48.0));
            painter.rect_filled(track, 3.0, Color32::from_rgb(0x21, 0x28, 0x36));
            if linked {
                painter.rect_stroke(track.expand(3.0), 3.0, Stroke::new(1.5_f32, link), egui::StrokeKind::Outside);
            }
            let y = track.bottom() - unit * track.height();
            let handle = Rect::from_center_size(Pos2::new(track.center().x, y), Vec2::new(16.0, 6.0));
            painter.rect_filled(handle, 2.0, Color32::from_rgb(0xff, 0x8a, 0x3d));
            if let Some(song_unit) = song {
                let tick_y = track.bottom() - song_unit.clamp(0.0, 1.0) * track.height();
                painter.line_segment(
                    [Pos2::new(track.left() - 4.0, tick_y), Pos2::new(track.right() + 4.0, tick_y)],
                    Stroke::new(1.5_f32, Color32::WHITE),
                );
            }
        }
        ModKind::Rocker => {
            let center = rect.center();
            painter.circle_filled(center, 4.0, Color32::from_rgb(0xed, 0xf1, 0xf7));
            let tilt = (unit - 0.5) * 50_f32.to_radians();
            let arm = Vec2::new(tilt.cos(), tilt.sin()) * 28.0;
            painter.line_segment([center - arm, center + arm], Stroke::new(3.0_f32, Color32::from_rgb(0xff, 0x8a, 0x3d)));
            if linked {
                painter.circle_stroke(center, 24.0, Stroke::new(1.5_f32, link));
            }
            if let Some(song_unit) = song {
                let song_tilt = (song_unit.clamp(0.0, 1.0) - 0.5) * 50_f32.to_radians();
                let song_arm = Vec2::new(song_tilt.cos(), song_tilt.sin()) * 18.0;
                painter.circle_filled(center + song_arm, 2.5, Color32::WHITE);
            }
        }
    }
}

fn to_unit(value: f64, lo: f64, hi: f64, log: bool) -> f32 {
    if hi <= lo {
        return 0.0;
    }
    let unit = if log && lo > 0.0 && hi > 0.0 && value > 0.0 {
        (value.ln() - lo.ln()) / (hi.ln() - lo.ln())
    } else {
        (value - lo) / (hi - lo)
    };
    unit.clamp(0.0, 1.0) as f32
}

fn from_unit(unit: f32, lo: f64, hi: f64, log: bool) -> f64 {
    let unit = (unit as f64).clamp(0.0, 1.0);
    if log && lo > 0.0 && hi > 0.0 {
        (lo.ln() + unit * (hi.ln() - lo.ln())).exp()
    } else {
        lo + unit * (hi - lo)
    }
}

fn link_color(id: &str) -> Color32 {
    match id {
        "beat_regularity" | "ioi_entropy" => Color32::from_rgb(0x7e, 0xb6, 0xff),
        "sub_ratio" | "sub_continuity" | "bass_offbeat" => Color32::from_rgb(0xe7, 0xc1, 0x5a),
        "swing" | "syncopation" => Color32::from_rgb(0xe7, 0xa0, 0xe0),
        "onset_crest" | "onset_density" | "percussive_ratio" => Color32::from_rgb(0x3e, 0xcf, 0x8e),
        "filter_edge" => Color32::from_rgb(0xff, 0x8a, 0x3d),
        _ => Color32::from_rgb(0x31, 0x38, 0x4a),
    }
}
