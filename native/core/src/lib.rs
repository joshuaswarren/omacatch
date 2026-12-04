//! Omacatch's note engine: notes in memory on one store thread, every change journaled and
//! fsynced in group commits, word-prefix search, and the omacatch-sync/1 tailnet client.

pub mod config;
pub mod engine;
pub mod fuzzy;
pub mod index;
pub mod journal;
pub mod launch;
pub mod markdown;
pub mod model;
pub mod net;
pub mod sync;
pub mod theme;
