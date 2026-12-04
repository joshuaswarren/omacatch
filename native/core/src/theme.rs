//! Omarchy theme tokens from `colors.toml`, without a TOML dependency: `name = "value"` lines.

use std::collections::BTreeMap;

/// Tokyo Night dark: the fallback when no theme file exists, so the app never renders unstyled.
pub const FALLBACK: [(&str, &str); 20] = [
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

/// The known tokens in `text`; missing tokens keep their fallback, so partial themes work.
/// Only colors and plain words are accepted, so nothing can break out of the generated CSS.
pub fn parse_colors(text: &str) -> BTreeMap<String, String> {
    let mut colors: BTreeMap<String, String> = FALLBACK.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
    for line in text.lines() {
        let Some((k, raw)) = line.split_once('=') else { continue };
        let k = k.trim();
        let Some(v) = value(raw) else { continue };
        if colors.contains_key(k) && !v.is_empty() && v.chars().all(|c| c.is_ascii_alphanumeric() || c == '#' || c == '_') {
            colors.insert(k.to_string(), v.to_string());
        }
    }
    colors
}

/// A TOML scalar: the inside of a quoted string (where `#` is a character, not a comment), or
/// a bare value up to a `#` comment.
fn value(raw: &str) -> Option<&str> {
    let raw = raw.trim();
    match raw.chars().next()? {
        q @ ('"' | '\'') => {
            let rest = &raw[1..];
            rest.find(q).map(|end| &rest[..end])
        }
        _ => Some(raw.split('#').next().unwrap_or("").trim()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quoted_hex_colors_are_read_and_comments_ignored() {
        let c = parse_colors(
            "background = \"#1d2021\"  # gruvbox\naccent = '#d79921'\nmode = \"light\"\nnot_a_token = \"#000\"\nforeground = \"red; } window { color: x\"\n",
        );
        assert_eq!(c["background"], "#1d2021");
        assert_eq!(c["accent"], "#d79921");
        assert_eq!(c["mode"], "light");
        assert!(!c.contains_key("not_a_token"));
        assert_eq!(c["foreground"], "#c0caf5", "a value that could inject CSS keeps the fallback");
        assert_eq!(c["red"], "#f7768e", "missing tokens fall back");
    }
}
