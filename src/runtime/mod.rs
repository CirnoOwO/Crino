//! Layer 3: Model / Agent Runtime Layer.
//!
//! Decouples agent execution backends from the core orchestration layer and IM channels:
//! - `agy::AgyRunner` (`agy_acp`): Antigravity CLI over stream-json / ACP
//! - `llm_http::OpenAiApiRunner` (`openai_api`): OpenAI Chat Completions API & compatible endpoints
//! - `llm_http::ClaudeApiRunner` (`claude_api`): Anthropic Claude Messages API (`/v1/messages`)

pub mod agy;
pub mod http_client;
pub mod llm_http;
pub mod router;

use crate::core::config::AppConfig;
use std::future::Future;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::sync::Arc;
use tokio::sync::{mpsc, watch};

/// Supported model/agent runtime backends selectable via `model_backend` in `madoka.toml`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RuntimeBackend {
    /// Antigravity CLI (`agy`) over stream-json / ACP.
    AgyAcp,
    /// OpenAI Chat Completions API (and any OpenAI-compatible HTTP endpoint).
    OpenAiApi,
    /// Anthropic Claude Messages API (`/v1/messages`).
    ClaudeApi,
}

impl RuntimeBackend {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "" | "agy" | "agy_acp" | "antigravity" => Ok(Self::AgyAcp),
            "openai" | "openai_api" | "openai_http" | "openai_compat" | "http" => {
                Ok(Self::OpenAiApi)
            }
            "claude" | "claude_api" | "anthropic" | "anthropic_api" => Ok(Self::ClaudeApi),
            other => Err(format!(
                "unsupported model_backend {other:?}; expected one of: agy_acp, openai_api, claude_api"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::AgyAcp => "agy_acp",
            Self::OpenAiApi => "openai_api",
            Self::ClaudeApi => "claude_api",
        }
    }
}

/// Build the configured `AgentRuntime` backend from `AppConfig`.
pub fn build_runtime(cfg: AppConfig) -> Result<Arc<dyn AgentRuntime>, String> {
    match cfg.model_backend {
        RuntimeBackend::AgyAcp => Ok(Arc::new(agy::AgyRunner::new(cfg))),
        RuntimeBackend::OpenAiApi => Ok(Arc::new(llm_http::OpenAiApiRunner::new(cfg)?)),
        RuntimeBackend::ClaudeApi => Ok(Arc::new(llm_http::ClaudeApiRunner::new(cfg)?)),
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
    pub htmlscope_bin: PathBuf,
    pub xhsscope_bin: PathBuf,
    pub linuxdoscope_bin: PathBuf,
    pub guest_skills_dir: Option<PathBuf>,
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

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StreamChunk {
    /// Incremental text delta belonging to the current assistant message.
    Delta(String),
    /// Reset the visible draft buffer (e.g., an intermediate tool call started
    /// after narration, or the runtime retried after a transient network error).
    Reset,
}

/// Request envelope passed from the orchestration/channel layer to an `AgentRuntime`.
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
    pub stream_tx: Option<mpsc::UnboundedSender<StreamChunk>>,
}

/// Backend-agnostic contract for plugging different LLM/Agent runtimes into Madoka.
pub trait AgentRuntime: Send + Sync {
    #[allow(dead_code)]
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
