//! Launch-to-type: reopen the last note inside the New-Note-After window, else a fresh one.
//! Same rules and stored values as `launch.py`.

/// `None` is "Never" (always reopen the last note); `Some(0)` makes every activation a fresh note.
pub type Timeout = Option<u64>;

pub const DEFAULT_TIMEOUT: u64 = 60;
pub const CHOICES: [(&str, Timeout); 7] =
    [("0s", Some(0)), ("30s", Some(30)), ("60s", Some(60)), ("5m", Some(300)), ("15m", Some(900)), ("1h", Some(3600)), ("Never", None)];

/// `ui.new_note_after_seconds` as stored: a number of seconds, -1 or "never" for Never; anything
/// else (absent, null, bool, junk) is the 60 s default.
pub fn timeout_from_config(value: Option<&serde_json::Value>) -> Timeout {
    use serde_json::Value;
    match value {
        Some(Value::String(s)) if s == "never" => None,
        Some(Value::Number(n)) => match n.as_f64() {
            Some(v) if v == -1.0 => None,
            Some(v) => Some(v.max(0.0) as u64),
            None => Some(DEFAULT_TIMEOUT),
        },
        _ => Some(DEFAULT_TIMEOUT),
    }
}

/// True when the last note (touched `age` seconds ago, `None` if there is none) should reopen.
pub fn should_reuse(timeout: Timeout, age: Option<f64>) -> bool {
    match (timeout, age) {
        (_, None) => false,
        (None, Some(_)) => true,
        (Some(0), Some(_)) => false,
        (Some(t), Some(a)) => a <= t as f64,
    }
}

/// A note that never received a keystroke: empty or whitespace only.
pub fn is_untyped(content: &str) -> bool {
    content.trim().is_empty()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn stored_values_parse_like_launch_py() {
        assert_eq!(timeout_from_config(None), Some(60));
        assert_eq!(timeout_from_config(Some(&json!(null))), Some(60));
        assert_eq!(timeout_from_config(Some(&json!(true))), Some(60));
        assert_eq!(timeout_from_config(Some(&json!(-1))), None);
        assert_eq!(timeout_from_config(Some(&json!("never"))), None);
        assert_eq!(timeout_from_config(Some(&json!(300))), Some(300));
        assert_eq!(timeout_from_config(Some(&json!(-5))), Some(0));
        assert_eq!(timeout_from_config(Some(&json!("soon"))), Some(60));
    }

    #[test]
    fn reuse_rules() {
        assert!(!should_reuse(Some(60), None));
        assert!(should_reuse(None, Some(1e9)));
        assert!(!should_reuse(Some(0), Some(0.0)));
        assert!(should_reuse(Some(60), Some(60.0)));
        assert!(!should_reuse(Some(60), Some(60.001)));
        assert!(is_untyped(" \n\t") && !is_untyped(" a "));
    }
}
