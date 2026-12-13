//! Layer 2: Core Orchestration Layer (channel- and model-agnostic).
//!
//! Owns portable configuration (`~/.madoka` separation), persona & memory injection,
//! multi-thread session state, slash-command parsing, anti-bot loop protection,
//! and delayed group-join scheduling.

pub mod commands;
pub mod config;
pub mod group_join;
pub mod loop_guard;
pub mod persona;
pub mod state;
