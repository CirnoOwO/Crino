//! Layer 1: Consumer / Channel Layer.
//!
//! Isolates IM-platform-specific protocols behind a clear boundary so multiple
//! channels (QQ OneBot v11, Telegram Bot API, etc.) can run independently or
//! concurrently in the same process without coupling to core orchestration or runtimes.

pub mod qq;
pub mod telegram;

use crate::core::config::AppConfig;
use std::future::Future;
use std::pin::Pin;

/// Supported IM channel backends selectable via `channel_backend` in `madoka.toml`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ChannelKind {
    /// QQ over OneBot v11 WebSocket (Kovi + SnowLuma / NapCat / Lagrange).
    QqOneBot,
    /// Telegram Bot API over long-polling (`getUpdates`).
    Telegram,
    /// Run both QQ OneBot v11 and Telegram Bot concurrently in one process.
    Both,
}

impl ChannelKind {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "" | "qq" | "qq_onebot" | "onebot" => Ok(Self::QqOneBot),
            "telegram" | "tg" => Ok(Self::Telegram),
            "both" | "all" | "qq+telegram" | "qq_telegram" => Ok(Self::Both),
            other => Err(format!(
                "unsupported channel_backend {other:?}; expected one of: qq_onebot, telegram, both"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::QqOneBot => "qq_onebot",
            Self::Telegram => "telegram",
            Self::Both => "both",
        }
    }
}

/// Platform-neutral conversation target identifier.
#[allow(dead_code)]
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum ChatScope {
    Private { peer_id: String },
    Group { group_id: String },
}

/// Trust tier resolved by the core config for an incoming sender.
#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SenderRole {
    Owner,
    FullAccess,
    Guest,
}

/// Normalized incoming message event produced by any `ChannelAdapter`.
#[allow(dead_code)]
#[derive(Debug, Clone)]
pub struct IncomingMessage {
    pub channel: ChannelKind,
    pub scope: ChatScope,
    pub sender_id: String,
    pub sender_label: String,
    pub role: SenderRole,
    pub text: String,
    pub is_at_bot: bool,
    pub is_reply_to_bot: bool,
}

/// Normalized outgoing bubble payload produced by the orchestration layer.
#[allow(dead_code)]
#[derive(Debug, Clone)]
pub struct OutgoingMessage {
    pub scope: ChatScope,
    pub bubbles: Vec<String>,
    pub reply_to_message_id: Option<String>,
}

/// Lifecycle contract implemented by every IM channel adapter.
pub trait ChannelAdapter: Send + Sync {
    fn kind(&self) -> ChannelKind;

    fn check_config(&self, cfg: &AppConfig) -> Result<(), String>;

    fn run<'a>(&'a self, cfg: AppConfig) -> Pin<Box<dyn Future<Output = ()> + 'a>>;
}
