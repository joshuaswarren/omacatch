//! Paths and `~/.config/omacatch/config.json`, read and merged exactly as `paths.py` does.
//! Unknown keys survive a save (the map keeps insertion order).

use std::path::PathBuf;

use serde_json::{Map, Value};

fn home() -> PathBuf {
    std::env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/"))
}

pub fn expand(path: &str) -> PathBuf {
    match path.strip_prefix("~/") {
        Some(rest) => home().join(rest),
        None if path == "~" => home(),
        None => PathBuf::from(path),
    }
}

pub fn state_dir() -> PathBuf {
    expand(&std::env::var("OMACATCH_STATE_DIR").unwrap_or_else(|_| "~/.local/state/omacatch".into()))
}

pub fn config_dir() -> PathBuf {
    expand(&std::env::var("OMACATCH_CONFIG_DIR").unwrap_or_else(|_| "~/.config/omacatch".into()))
}

pub fn db_path() -> PathBuf {
    state_dir().join("omacatch.db")
}

/// The whole config object; `{}` when the file is absent or unreadable.
pub fn load() -> Map<String, Value> {
    std::fs::read(config_dir().join("config.json"))
        .ok()
        .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
        .and_then(|v| match v {
            Value::Object(m) => Some(m),
            _ => None,
        })
        .unwrap_or_default()
}

/// Live sync settings; `None` disables background sync (both `url` and `token_file` are required).
#[derive(Debug, Clone, PartialEq)]
pub struct SyncConfig {
    pub url: String,
    pub token_file: PathBuf,
}

pub fn sync_config(cfg: &Map<String, Value>) -> Option<SyncConfig> {
    let s = cfg.get("sync")?.as_object()?;
    let url = s.get("url")?.as_str().filter(|u| !u.is_empty())?;
    let token = s.get("token_file")?.as_str().filter(|t| !t.is_empty())?;
    Some(SyncConfig { url: url.trim_end_matches('/').to_string(), token_file: expand(token) })
}

/// Merge `update` into the stored config (one level deep for object sections) and write it
/// atomically (tmp + rename), as `paths.save_config`.
pub fn save(update: Map<String, Value>) -> std::io::Result<Map<String, Value>> {
    let dir = config_dir();
    std::fs::create_dir_all(&dir)?;
    let mut cfg = load();
    for (k, v) in update {
        match (cfg.get_mut(&k), v) {
            (Some(Value::Object(old)), Value::Object(new)) => old.extend(new),
            (_, v) => {
                cfg.insert(k, v);
            }
        }
    }
    let tmp = dir.join("config.tmp");
    std::fs::write(&tmp, serde_json::to_string_pretty(&cfg)? + "\n")?;
    std::fs::rename(tmp, dir.join("config.json"))?;
    Ok(cfg)
}

/// `$XDG_RUNTIME_DIR/omacatch`: the resident app's socket and instance lock.
pub fn runtime_dir() -> PathBuf {
    let base = std::env::var_os("XDG_RUNTIME_DIR").map(PathBuf::from).unwrap_or_else(std::env::temp_dir);
    base.join("omacatch")
}

pub fn socket_path() -> PathBuf {
    runtime_dir().join("omacatch.sock")
}

/// Where the native engine keeps its snapshot and journal.
pub fn store_dir() -> PathBuf {
    state_dir().join("store")
}

/// Unix time in nanoseconds, as text: the launcher stamps requests so the app can time them.
pub fn stamp_ns() -> u128 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0)
}
