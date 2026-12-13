//! Layer 3: Model / Agent Runtime Layer.
//!
//! Decouples agent execution backends from the core orchestration layer and IM channels.
//! The built-in default implementation is `agy::AgyRunner` (Antigravity CLI ACP / stream-json).
//! Additional backends (such as Claude Code ACP, OpenAI Codex ACP, or direct OpenAI-compatible
//! HTTP APIs) can implement `AgentRuntime` without modifying `src/core/` or `src/channel/`.

pub mod agy;
pub mod router;

use std::future::Future;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use tokio::sync::watch;

/// Supported model/agent runtime backends selectable via `model_backend` in `madoka.toml`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RuntimeBackend {
    /// Antigravity CLI (`agy`) over stream-json / ACP.
    AgyAcp,
    /// Reserved extension point for Claude Code ACP / CLI backend.
    ClaudeCodeAcp,
    /// Reserved extension point for OpenAI / Codex ACP backend.
    OpenAiAcp,
    /// Reserved extension point for direct OpenAI-compatible HTTP chat completions.
    OpenAiHttp,
}

impl RuntimeBackend {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "" | "agy" | "agy_acp" | "antigravity" => Ok(Self::AgyAcp),
            "claude" | "claude_acp" | "claude_code_acp" => Ok(Self::ClaudeCodeAcp),
            "openai_acp" | "codex_acp" => Ok(Self::OpenAiAcp),
            "openai_http" | "http" => Ok(Self::OpenAiHttp),
            other => Err(format!(
                "unsupported model_backend {other:?}; expected one of: agy_acp, claude_code_acp, openai_acp, openai_http"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::AgyAcp => "agy_acp",
            Self::ClaudeCodeAcp => "claude_code_acp",
            Self::OpenAiAcp => "openai_acp",
            Self::OpenAiHttp => "openai_http",
        }
    }
}

/// Scoped target passed to guest sandboxes so read-only channel tools cannot escape
/// the active chat room or private conversation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GuestScope {
    Group(i64),
    Private(i64),
}

impl GuestScope {
    pub fn as_arg(self) -> String {
        match self {
            Self::Group(gid) => format!("group:{gid}"),
            Self::Private(uid) => format!("private:{uid}"),
        }
    }

    pub fn is_group(self) -> bool {
        matches!(self, Self::Group(_))
    }
}

/// Resolved filesystem paths to scoped helper binaries used by the runtime layer.
#[allow(dead_code)]
#[derive(Debug, Clone)]
pub struct RuntimeToolPaths {
    pub qqscope_bin: PathBuf,
    pub reposcope_bin: PathBuf,
    pub webscope_bin: PathBuf,
    pub biliscope_bin: PathBuf,
    pub net_recover_bin: PathBuf,
}

#[derive(Debug, Clone)]
pub struct AgentReply {
    pub conversation_id: String,
    pub response: String,
    pub injected_soul_hash: Option<String>,
    pub injected_compaction_step: Option<u64>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AgentError {
    Cancelled,
    Failed(String),
}

/// Request envelope passed from the orchestration/channel layer to an `AgentRuntime`.
#[allow(dead_code)]
pub struct AgentRequest<'a> {
    pub is_owner: bool,
    pub prompt: &'a str,
    pub conversation_id: Option<&'a str>,
    pub model: Option<&'a str>,
    pub last_soul_hash: Option<&'a str>,
    pub turns_since_soul: u64,
    pub last_compaction_step: Option<u64>,
    pub media_dir: Option<&'a Path>,
    pub guest_scope: Option<GuestScope>,
    pub repo_ids: &'a [&'a str],
    pub progress_file: Option<&'a Path>,
}

/// Backend-agnostic contract for plugging different LLM/Agent runtimes into Madoka.
#[allow(dead_code)]
pub trait AgentRuntime: Send + Sync {
    fn backend_kind(&self) -> RuntimeBackend;

    fn list_models<'a>(
        &'a self,
        cancel_rx: watch::Receiver<bool>,
    ) -> Pin<Box<dyn Future<Output = Result<String, AgentError>> + Send + 'a>>;

    fn ask<'a>(
        &'a self,
        req: AgentRequest<'a>,
        cancel_rx: watch::Receiver<bool>,
    ) -> Pin<Box<dyn Future<Output = Result<AgentReply, AgentError>> + Send + 'a>>;
}

pub type AgyReply = AgentReply;
pub type AgyError = AgentError;
