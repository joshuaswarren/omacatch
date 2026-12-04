//! Live Omarchy theme tokens: `colors.toml` becomes `@define-color` CSS, re-applied the moment
//! the theme file changes, and its `mode` drives libadwaita's light or dark scheme.

use std::collections::BTreeMap;
use std::path::PathBuf;

use gtk::{gdk, gio, prelude::*};
use omacatch_core::config::expand;

/// Tokyo Night dark: the fallback when no theme file exists, so the app never renders unstyled.
const FALLBACK: [(&str, &str); 20] = [
    ("mode", "dark"),
    ("background", "#1a1b26"),
    ("dark_background", "#16161e"),
    ("darker_background", "#101014"),
    ("lighter_background", "#24283b"),
    ("foreground", "#c0caf5"),
    ("dark_foreground", "#a9b1d6"),
    ("light_foreground", "#d5daf0"),
    ("bright_foreground", "#e0e6ff"),
    ("muted", "#565f89"),
    ("accent", "#7aa2f7"),
    ("selection", "#33467c"),
    ("red", "#f7768e"),
    ("green", "#9ece6a"),
    ("yellow", "#e0af68"),
    ("blue", "#7aa2f7"),
    ("magenta", "#bb9af7"),
    ("cyan", "#7dcfff"),
    ("orange", "#ff9e64"),
    ("brown", "#c0a182"),
];

const CSS: &str = "
window, .main { background: @background; color: @foreground; }
headerbar { background: @background; color: @foreground; border-bottom: 1px solid @darker_background; box-shadow: none; }
headerbar button { background: none; border: none; color: @muted; border-radius: 6px; padding: 4px 8px; }
headerbar button:hover { background: @lighter_background; color: @foreground; }
.text-column { background: @background; }
textview, textview text { background: none; color: @foreground; caret-color: @accent; }
textview text selection { background: @selection; color: @bright_foreground; }
.statusbar { background: @background; border-top: 1px solid @darker_background; padding: 2px 10px; }
.statusbar label { color: @muted; font-size: 9pt; }
.statusbar .accent { color: @accent; }
scrollbar { background: none; }
scrollbar slider { background: @darker_background; border-radius: 4px; }
scrollbar slider:hover { background: @muted; }
";

/// `OMACATCH_THEME_FILE`, else Omarchy's current theme (state dir, then the legacy config dir).
pub fn theme_path() -> PathBuf {
    if let Ok(p) = std::env::var("OMACATCH_THEME_FILE") {
        return expand(&p);
    }
    let state = expand("~/.local/state/omarchy/current/theme/colors.toml");
    if state.exists() { state } else { expand("~/.config/omarchy/current/theme/colors.toml") }
}

/// `name = "value"` lines of the known tokens; missing tokens fall back, so partial themes work.
pub fn load_colors() -> BTreeMap<String, String> {
    let mut colors: BTreeMap<String, String> = FALLBACK.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
    if let Ok(text) = std::fs::read_to_string(theme_path()) {
        for line in text.lines() {
            let Some((k, v)) = line.split_once('=') else { continue };
            let (k, v) = (k.trim(), v.split('#').next().unwrap_or("").trim());
            let v = v.trim_matches(|c| c == '"' || c == '\'');
            // a value is a color or the mode word: nothing that could break out of the CSS
            if colors.contains_key(k) && !v.is_empty() && v.chars().all(|c| c.is_ascii_alphanumeric() || c == '#' || c == '_') {
                colors.insert(k.to_string(), v.to_string());
            }
        }
    }
    colors
}

pub fn css(colors: &BTreeMap<String, String>, ui: &serde_json::Map<String, serde_json::Value>) -> String {
    let mut out = String::new();
    for (k, v) in colors.iter().filter(|(k, _)| *k != "mode") {
        out.push_str(&format!("@define-color {k} {v};\n"));
    }
    out.push_str(CSS);
    let family = ui.get("font_family").and_then(|v| v.as_str()).filter(|f| f.chars().all(|c| c.is_alphanumeric() || " -_".contains(c)));
    let size = ui.get("font_size").and_then(|v| v.as_f64()).filter(|s| (6.0..=72.0).contains(s));
    let height = ui.get("line_height").and_then(|v| v.as_f64()).filter(|h| (0.8..=3.0).contains(h));
    out.push_str(&format!(
        "textview.editor {{ font-family: \"{}\"; font-size: {}pt; line-height: {}; }}\n",
        family.unwrap_or("monospace"),
        size.unwrap_or(11.0),
        height.unwrap_or(1.4)
    ));
    out
}

/// Install the provider and keep it current. The returned monitors must stay alive.
pub fn install(display: &gdk::Display, ui: serde_json::Map<String, serde_json::Value>) -> (gtk::CssProvider, Vec<gio::FileMonitor>) {
    let provider = gtk::CssProvider::new();
    apply(&provider, &ui);
    gtk::style_context_add_provider_for_display(display, &provider, gtk::STYLE_PROVIDER_PRIORITY_APPLICATION);
    let path = theme_path();
    let mut monitors = Vec::new();
    let targets = [gio::File::for_path(&path), gio::File::for_path(path.parent().unwrap_or(&path))];
    for (i, f) in targets.iter().enumerate() {
        let m = if i == 0 { f.monitor_file(gio::FileMonitorFlags::NONE, gio::Cancellable::NONE) } else { f.monitor_directory(gio::FileMonitorFlags::NONE, gio::Cancellable::NONE) };
        if let Ok(m) = m {
            let p = provider.clone();
            let ui = ui.clone();
            m.connect_changed(move |_, _, _, _| apply(&p, &ui));
            monitors.push(m);
        }
    }
    (provider, monitors)
}

pub fn apply(provider: &gtk::CssProvider, ui: &serde_json::Map<String, serde_json::Value>) {
    let colors = load_colors();
    provider.load_from_string(&css(&colors, ui));
    let dark = colors.get("mode").is_none_or(|m| m != "light");
    adw::StyleManager::default().set_color_scheme(if dark { adw::ColorScheme::ForceDark } else { adw::ColorScheme::ForceLight });
}
