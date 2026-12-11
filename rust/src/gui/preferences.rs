//! Visual preferences: type size and the colors of the window.

use std::fs;
use std::path::{Path, PathBuf};

use eframe::egui::{self, Color32, FontFamily, FontId, RichText, TextStyle};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub(super) struct Look {
    pub text_size: f32,
    pub background: [u8; 3],
    pub surface: [u8; 3],
    pub text: [u8; 3],
    pub muted: [u8; 3],
    pub accent: [u8; 3],
}

impl Default for Look {
    fn default() -> Self {
        Self {
            text_size: 12.5,
            background: [0x10, 0x13, 0x18],
            surface: [0x18, 0x1d, 0x27],
            text: [0xed, 0xf1, 0xf7],
            muted: [0x93, 0xa0, 0xb5],
            accent: [0xff, 0x8a, 0x3d],
        }
    }
}

impl Look {
    pub(super) fn background(&self) -> Color32 {
        rgb(self.background)
    }

    pub(super) fn surface(&self) -> Color32 {
        rgb(self.surface)
    }

    pub(super) fn text(&self) -> Color32 {
        rgb(self.text)
    }

    pub(super) fn muted(&self) -> Color32 {
        rgb(self.muted)
    }

    pub(super) fn accent(&self) -> Color32 {
        rgb(self.accent)
    }
}

pub(super) fn path_beside(preset: &Path) -> PathBuf {
    preset.parent().unwrap_or_else(|| Path::new(".")).join("visual.json")
}

pub(super) fn load(path: &Path) -> Look {
    let Ok(bytes) = fs::read(path) else {
        return Look::default();
    };
    serde_json::from_slice(&bytes).unwrap_or_default()
}

pub(super) fn save(path: &Path, look: &Look) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(bytes) = serde_json::to_vec_pretty(look) {
        let _ = fs::write(path, bytes);
    }
}

pub(super) fn apply(ctx: &egui::Context, look: &Look) {
    let background = look.background();
    let surface = look.surface();
    let text = look.text();
    let accent = look.accent();
    let mut visuals = egui::Visuals::dark();
    visuals.window_fill = background;
    visuals.panel_fill = background;
    visuals.extreme_bg_color = surface;
    visuals.faint_bg_color = surface;
    visuals.override_text_color = Some(text);
    visuals.widgets.noninteractive.bg_fill = surface;
    visuals.widgets.noninteractive.fg_stroke.color = text;
    visuals.widgets.inactive.bg_fill = surface;
    visuals.widgets.inactive.fg_stroke.color = text;
    visuals.widgets.hovered.fg_stroke.color = text;
    visuals.widgets.active.fg_stroke.color = text;
    visuals.selection.bg_fill = accent;
    visuals.selection.stroke.color = text;
    visuals.hyperlink_color = accent;
    ctx.set_visuals(visuals);
    let body = look.text_size.clamp(10.0, 22.0);
    ctx.style_mut(|style| {
        style.text_styles.insert(TextStyle::Small, FontId::new(body * 9.0 / 12.5, FontFamily::Proportional));
        style.text_styles.insert(TextStyle::Body, FontId::new(body, FontFamily::Proportional));
        style.text_styles.insert(TextStyle::Button, FontId::new(body, FontFamily::Proportional));
        style.text_styles.insert(TextStyle::Heading, FontId::new(body * 18.0 / 12.5, FontFamily::Proportional));
        style.text_styles.insert(TextStyle::Monospace, FontId::new(body * 12.0 / 12.5, FontFamily::Monospace));
    });
}

pub(super) fn show(ui: &mut egui::Ui, look: &mut Look) -> bool {
    let mut changed = false;
    ui.heading("Preferences");
    ui.label(RichText::new("These change the window. The vibe and rhythm colors stay tied to the labels.").color(look.muted()));
    ui.add_space(8.0);
    ui.label("Text size");
    changed |= ui.add(egui::Slider::new(&mut look.text_size, 10.0..=22.0).fixed_decimals(1)).changed();
    ui.add_space(8.0);
    changed |= color_row(ui, "Background", &mut look.background);
    changed |= color_row(ui, "Surface", &mut look.surface);
    changed |= color_row(ui, "Text", &mut look.text);
    changed |= color_row(ui, "Muted", &mut look.muted);
    changed |= color_row(ui, "Accent", &mut look.accent);
    ui.add_space(12.0);
    if ui.button("Reset").clicked() {
        *look = Look::default();
        changed = true;
    }
    changed
}

fn color_row(ui: &mut egui::Ui, label: &str, rgb: &mut [u8; 3]) -> bool {
    ui.horizontal(|ui| {
        let changed = ui.color_edit_button_srgb(rgb).changed();
        ui.label(label);
        changed
    })
    .inner
}

fn rgb(channels: [u8; 3]) -> Color32 {
    Color32::from_rgb(channels[0], channels[1], channels[2])
}
