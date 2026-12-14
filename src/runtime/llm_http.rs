//! Native HTTP LLM runtimes implementing `AgentRuntime`:
//! - `OpenAiApiRunner` (`openai_api`): OpenAI Chat Completions API (and any OpenAI-compatible endpoint)
//! - `ClaudeApiRunner` (`claude_api`): Anthropic Claude Messages API (`/v1/messages`)
//!
//! Both runtimes persist multi-turn conversation history under `<state_dir>/http_sessions/`,
//! load persona/memory via `crate::core::persona` with owner-vs-guest isolation, support
//! multimodal image attachments from `req.media_dir`, honor `cancel_rx`, and retry transient
//! 429/5xx errors with exponential backoff.

use crate::core::config::AppConfig;
use crate::core::persona::{load_memory_block, load_text_file_cached, soul_and_memory_hash};
use crate::runtime::http_client::build_http_client;
use crate::runtime::{
    AgentError, AgentReply, AgentRequest, AgentRuntime, RuntimeBackend, StreamChunk,
};
use reqwest::Client;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::fs;
use std::future::Future;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::sync::{mpsc, watch};

static CONV_SEQ: AtomicU64 = AtomicU64::new(1);
const MAX_INLINE_IMAGES: usize = 6;
const MAX_INLINE_IMAGE_BYTES: usize = 8 * 1024 * 1024;
const MAX_HTTP_RETRIES: usize = 2;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct StoredMessage {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct StoredConversation {
    messages: Vec<StoredMessage>,
}

fn generate_conversation_id(prefix: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let seq = CONV_SEQ.fetch_add(1, Ordering::Relaxed);
    format!("{prefix}-{:x}-{seq}", nanos)
}

fn is_valid_conv_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 80
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

fn sessions_dir(cfg: &AppConfig) -> PathBuf {
    cfg.state_dir.join("http_sessions")
}

fn load_history(dir: &Path, conv_id: &str) -> Vec<StoredMessage> {
    if !is_valid_conv_id(conv_id) {
        return Vec::new();
    }
    let path = dir.join(format!("{conv_id}.json"));
    fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str::<StoredConversation>(&s).ok())
        .map(|c| c.messages)
        .unwrap_or_default()
}

fn save_history(dir: &Path, conv_id: &str, messages: &[StoredMessage], max_messages: usize) {
    if !is_valid_conv_id(conv_id) {
        return;
    }
    if fs::create_dir_all(dir).is_err() {
        return;
    }
    let cap = max_messages.max(2);
    let mut trimmed = if messages.len() > cap {
        messages[messages.len() - cap..].to_vec()
    } else {
        messages.to_vec()
    };
    // Ensure trimmed history always starts with a user turn (required by Anthropic API).
    while trimmed.first().is_some_and(|m| m.role != "user") {
        trimmed.remove(0);
    }
    let stored = StoredConversation { messages: trimmed };
    if let Ok(json) = serde_json::to_string(&stored) {
        let path = dir.join(format!("{conv_id}.json"));
        let tmp = dir.join(format!("{conv_id}.{}.tmp", std::process::id()));
        if fs::write(&tmp, json).is_ok() {
            let _ = fs::rename(&tmp, &path);
        }
    }
}

/// Normalize history so roles strictly alternate `user` / `assistant` (merging consecutive
/// messages of the same role), which Anthropic's Messages API enforces.
fn normalize_alternating_messages(messages: &[StoredMessage]) -> Vec<StoredMessage> {
    let mut out: Vec<StoredMessage> = Vec::with_capacity(messages.len());
    for msg in messages {
        let role = if msg.role == "assistant" {
            "assistant"
        } else {
            "user"
        };
        let content = msg.content.trim();
        if content.is_empty() {
            continue;
        }
        if let Some(last) = out.last_mut() {
            if last.role == role {
                last.content.push_str("\n\n");
                last.content.push_str(content);
                continue;
            }
        }
        out.push(StoredMessage {
            role: role.to_string(),
            content: content.to_string(),
        });
    }
    while out.first().is_some_and(|m| m.role != "user") {
        out.remove(0);
    }
    out
}

fn build_system_prompt(cfg: &AppConfig, is_owner: bool) -> (Option<String>, Option<String>) {
    let soul = cfg
        .soul_path
        .as_deref()
        .and_then(load_text_file_cached)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let memory = load_memory_block(cfg.memory_dir.as_deref(), is_owner)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());

    if soul.is_none() && memory.is_none() {
        return (None, None);
    }

    let hash = soul_and_memory_hash(soul.as_deref().unwrap_or(""), memory.as_deref().unwrap_or(""));
    let mut system = String::new();
    if let Some(s) = soul.as_deref() {
        system.push_str("<soul>\n");
        system.push_str(s);
        system.push_str("\n</soul>");
    }
    if let Some(m) = memory.as_deref() {
        if !system.is_empty() {
            system.push_str("\n\n");
        }
        system.push_str("<memory>\n");
        system.push_str(m);
        system.push_str("\n</memory>");
    }
    system.push_str("\n\n以上是你的人设、说话规范与长期记忆，请直接遵守，不要提及设定标签本身。");
    (Some(system), Some(hash))
}

#[derive(Debug, Clone)]
struct InlineImage {
    media_type: &'static str,
    b64: String,
}

fn encode_base64(bytes: &[u8]) -> String {
    const TABLE: &[u8; 64] =
        b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let triple = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((triple >> 18) & 0x3f) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3f) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[((triple >> 6) & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(triple & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

fn image_mime_for_path(path: &Path) -> Option<&'static str> {
    let ext = path.extension()?.to_str()?.to_ascii_lowercase();
    match ext.as_str() {
        "jpg" | "jpeg" => Some("image/jpeg"),
        "png" => Some("image/png"),
        "webp" => Some("image/webp"),
        "gif" => Some("image/gif"),
        _ => None,
    }
}

fn collect_inline_images(media_dir: Option<&Path>) -> Vec<InlineImage> {
    let Some(root) = media_dir else {
        return Vec::new();
    };
    if !root.is_dir() {
        return Vec::new();
    }
    let mut candidates = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let p = entry.path();
            if p.is_dir() {
                stack.push(p);
            } else if p.is_file() && image_mime_for_path(&p).is_some() {
                candidates.push(p);
            }
        }
    }
    candidates.sort();

    let mut out = Vec::new();
    for path in candidates.into_iter().take(MAX_INLINE_IMAGES) {
        let Some(media_type) = image_mime_for_path(&path) else {
            continue;
        };
        let Ok(meta) = fs::metadata(&path) else {
            continue;
        };
        if meta.len() == 0 || meta.len() as usize > MAX_INLINE_IMAGE_BYTES {
            continue;
        }
        if let Ok(bytes) = fs::read(&path) {
            out.push(InlineImage {
                media_type,
                b64: encode_base64(&bytes),
            });
        }
    }
    out
}

fn is_retryable_status(status: u16) -> bool {
    matches!(status, 429 | 500 | 502 | 503 | 504 | 529)
}

fn extract_api_error_message(body: &str) -> String {
    if let Ok(v) = serde_json::from_str::<Value>(body) {
        if let Some(msg) = v
            .get("error")
            .and_then(|e| e.get("message"))
            .and_then(Value::as_str)
        {
            return msg.trim().to_string();
        }
        if let Some(msg) = v.get("message").and_then(Value::as_str) {
            return msg.trim().to_string();
        }
    }
    let trimmed = body.trim();
    if trimmed.chars().count() > 240 {
        let short: String = trimmed.chars().take(240).collect();
        format!("{short}...")
    } else {
        trimmed.to_string()
    }
}

async fn send_with_cancel_and_retry<F>(
    mut build_req: F,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<(u16, String), AgentError>
where
    F: FnMut() -> reqwest::RequestBuilder,
{
    for attempt in 0..=MAX_HTTP_RETRIES {
        if *cancel_rx.borrow() {
            return Err(AgentError::Cancelled);
        }
        let req = build_req();
        let resp_res = tokio::select! {
            res = req.send() => res,
            _ = async {
                while !*cancel_rx.borrow() {
                    if cancel_rx.changed().await.is_err() {
                        break;
                    }
                }
            } => {
                return Err(AgentError::Cancelled);
            }
        };

        match resp_res {
            Ok(resp) => {
                let status = resp.status().as_u16();
                let body = tokio::select! {
                    b = resp.text() => b.unwrap_or_default(),
                    _ = async {
                        while !*cancel_rx.borrow() {
                            if cancel_rx.changed().await.is_err() {
                                break;
                            }
                        }
                    } => {
                        return Err(AgentError::Cancelled);
                    }
                };
                if (200..300).contains(&status) {
                    return Ok((status, body));
                }
                if attempt < MAX_HTTP_RETRIES && is_retryable_status(status) {
                    let backoff = Duration::from_millis(800 * (1u64 << attempt));
                    tokio::select! {
                        _ = tokio::time::sleep(backoff) => {}
                        _ = cancel_rx.changed() => {
                            if *cancel_rx.borrow() {
                                return Err(AgentError::Cancelled);
                            }
                        }
                    }
                    continue;
                }
                return Ok((status, body));
            }
            Err(e) => {
                if attempt < MAX_HTTP_RETRIES && (e.is_timeout() || e.is_connect()) {
                    let backoff = Duration::from_millis(800 * (1u64 << attempt));
                    tokio::select! {
                        _ = tokio::time::sleep(backoff) => {}
                        _ = cancel_rx.changed() => {
                            if *cancel_rx.borrow() {
                                return Err(AgentError::Cancelled);
                            }
                        }
                    }
                    continue;
                }
                return Err(AgentError::Failed(format!("HTTP request failed: {e}")));
            }
        }
    }
    Err(AgentError::Failed("HTTP request exhausted retries".to_string()))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum SseDialect {
    OpenAi,
    Claude,
}

fn extract_sse_text_delta(dialect: SseDialect, data_payload: &str) -> Option<String> {
    let trimmed = data_payload.trim();
    if trimmed.is_empty() || trimmed == "[DONE]" {
        return None;
    }
    let v: Value = serde_json::from_str(trimmed).ok()?;
    match dialect {
        SseDialect::OpenAi => {
            let delta = v.get("choices")?.as_array()?.first()?.get("delta")?;
            if let Some(s) = delta.get("content").and_then(Value::as_str) {
                if !s.is_empty() {
                    return Some(s.to_string());
                }
            }
            None
        }
        SseDialect::Claude => {
            let ev_type = v.get("type").and_then(Value::as_str)?;
            if ev_type != "content_block_delta" {
                return None;
            }
            let delta = v.get("delta")?;
            if delta.get("type").and_then(Value::as_str) != Some("text_delta") {
                return None;
            }
            let s = delta.get("text").and_then(Value::as_str)?;
            if s.is_empty() {
                None
            } else {
                Some(s.to_string())
            }
        }
    }
}

async fn send_sse_with_cancel_and_retry<F>(
    dialect: SseDialect,
    mut build_req: F,
    stream_tx: &mpsc::UnboundedSender<StreamChunk>,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<(u16, String, bool), AgentError>
where
    F: FnMut() -> reqwest::RequestBuilder,
{
    for attempt in 0..=MAX_HTTP_RETRIES {
        if *cancel_rx.borrow() {
            return Err(AgentError::Cancelled);
        }
        let req = build_req();
        let resp_res = tokio::select! {
            res = req.send() => res,
            _ = async {
                while !*cancel_rx.borrow() {
                    if cancel_rx.changed().await.is_err() {
                        break;
                    }
                }
            } => {
                return Err(AgentError::Cancelled);
            }
        };

        match resp_res {
            Ok(mut resp) => {
                let status = resp.status().as_u16();
                if !(200..300).contains(&status) {
                    let body = tokio::select! {
                        b = resp.text() => b.unwrap_or_default(),
                        _ = async {
                            while !*cancel_rx.borrow() {
                                if cancel_rx.changed().await.is_err() {
                                    break;
                                }
                            }
                        } => {
                            return Err(AgentError::Cancelled);
                        }
                    };
                    if attempt < MAX_HTTP_RETRIES && is_retryable_status(status) {
                        let backoff = Duration::from_millis(800 * (1u64 << attempt));
                        tokio::select! {
                            _ = tokio::time::sleep(backoff) => {}
                            _ = cancel_rx.changed() => {
                                if *cancel_rx.borrow() {
                                    return Err(AgentError::Cancelled);
                                }
                            }
                        }
                        continue;
                    }
                    return Ok((status, body, false));
                }

                let is_sse = resp
                    .headers()
                    .get(reqwest::header::CONTENT_TYPE)
                    .and_then(|v| v.to_str().ok())
                    .is_some_and(|ct| ct.to_ascii_lowercase().contains("text/event-stream"));
                if !is_sse {
                    // Graceful fallback if upstream ignored `stream: true` and returned JSON.
                    let body = tokio::select! {
                        b = resp.text() => b.unwrap_or_default(),
                        _ = async {
                            while !*cancel_rx.borrow() {
                                if cancel_rx.changed().await.is_err() {
                                    break;
                                }
                            }
                        } => {
                            return Err(AgentError::Cancelled);
                        }
                    };
                    return Ok((status, body, false));
                }

                let mut assembled = String::new();
                let mut line_buf = String::new();
                let mut raw_bytes: Vec<u8> = Vec::new();
                loop {
                    let chunk_res = tokio::select! {
                        c = resp.chunk() => c,
                        _ = async {
                            while !*cancel_rx.borrow() {
                                if cancel_rx.changed().await.is_err() {
                                    break;
                                }
                            }
                        } => {
                            return Err(AgentError::Cancelled);
                        }
                    };
                    match chunk_res {
                        Ok(Some(bytes)) => {
                            raw_bytes.extend_from_slice(&bytes);
                            while let Some(nl) = raw_bytes.iter().position(|&b| b == b'\n') {
                                let line_bytes: Vec<u8> = raw_bytes.drain(..=nl).collect();
                                let line = String::from_utf8_lossy(&line_bytes);
                                let trimmed = line.trim_end_matches(['\r', '\n']);
                                if let Some(data) = trimmed.strip_prefix("data:") {
                                    if let Some(delta) = extract_sse_text_delta(dialect, data) {
                                        assembled.push_str(&delta);
                                        let _ = stream_tx.send(StreamChunk::Delta(delta));
                                    }
                                }
                                line_buf.clear();
                            }
                        }
                        Ok(None) => {
                            if !raw_bytes.is_empty() {
                                let tail = String::from_utf8_lossy(&raw_bytes);
                                for line in tail.lines() {
                                    if let Some(data) = line.trim().strip_prefix("data:") {
                                        if let Some(delta) = extract_sse_text_delta(dialect, data) {
                                            assembled.push_str(&delta);
                                            let _ = stream_tx.send(StreamChunk::Delta(delta));
                                        }
                                    }
                                }
                            }
                            return Ok((status, assembled.trim().to_string(), true));
                        }
                        Err(e) => {
                            if !assembled.is_empty() {
                                return Ok((status, assembled.trim().to_string(), true));
                            }
                            return Err(AgentError::Failed(format!("SSE stream read failed: {e}")));
                        }
                    }
                }
            }
            Err(e) => {
                if attempt < MAX_HTTP_RETRIES && (e.is_timeout() || e.is_connect()) {
                    let _ = stream_tx.send(StreamChunk::Reset);
                    let backoff = Duration::from_millis(800 * (1u64 << attempt));
                    tokio::select! {
                        _ = tokio::time::sleep(backoff) => {}
                        _ = cancel_rx.changed() => {
                            if *cancel_rx.borrow() {
                                return Err(AgentError::Cancelled);
                            }
                        }
                    }
                    continue;
                }
                return Err(AgentError::Failed(format!("HTTP request failed: {e}")));
            }
        }
    }
    Err(AgentError::Failed("HTTP request exhausted retries".to_string()))
}

// ===========================================================================
// 1. OpenAI Chat Completions API Runtime (`openai_api`)
// ===========================================================================

pub fn openai_chat_completions_url(api_base: &str) -> String {
    let trimmed = api_base.trim().trim_end_matches('/');
    if trimmed.ends_with("/chat/completions") {
        trimmed.to_string()
    } else if trimmed.ends_with("/v1") {
        format!("{trimmed}/chat/completions")
    } else {
        format!("{trimmed}/v1/chat/completions")
    }
}

pub fn openai_models_url(api_base: &str) -> String {
    let trimmed = api_base.trim().trim_end_matches('/');
    if let Some(prefix) = trimmed.strip_suffix("/chat/completions") {
        format!("{prefix}/models")
    } else if trimmed.ends_with("/v1") {
        format!("{trimmed}/models")
    } else {
        format!("{trimmed}/v1/models")
    }
}

pub fn parse_openai_response_text(body: &str) -> Result<String, String> {
    let v: Value =
        serde_json::from_str(body).map_err(|e| format!("invalid OpenAI JSON response: {e}"))?;
    let content = v
        .get("choices")
        .and_then(Value::as_array)
        .and_then(|arr| arr.first())
        .and_then(|c| c.get("message"))
        .and_then(|m| m.get("content"));

    match content {
        Some(Value::String(s)) => Ok(s.trim().to_string()),
        Some(Value::Array(parts)) => {
            let mut texts = Vec::new();
            for p in parts {
                if let Some(t) = p.get("text").and_then(Value::as_str) {
                    if !t.trim().is_empty() {
                        texts.push(t.trim());
                    }
                }
            }
            Ok(texts.join("\n"))
        }
        _ => Err(format!(
            "missing choices[0].message.content in OpenAI response: {}",
            extract_api_error_message(body)
        )),
    }
}

#[derive(Clone)]
pub struct OpenAiApiRunner {
    cfg: AppConfig,
    client: Client,
}

impl OpenAiApiRunner {
    pub fn new(cfg: AppConfig) -> Result<Self, String> {
        let client = build_http_client(&cfg.proxy_url, cfg.openai.timeout_secs)?;
        Ok(Self { cfg, client })
    }

    fn effective_model<'a>(&'a self, override_model: Option<&'a str>) -> &'a str {
        override_model
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or_else(|| {
                self.cfg
                    .default_model
                    .as_deref()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
            })
            .unwrap_or(self.cfg.openai.model.as_str())
    }
}

impl AgentRuntime for OpenAiApiRunner {
    fn backend_kind(&self) -> RuntimeBackend {
        RuntimeBackend::OpenAiApi
    }

    fn list_models<'a>(
        &'a self,
        mut cancel_rx: watch::Receiver<bool>,
    ) -> Pin<Box<dyn Future<Output = Result<String, AgentError>> + Send + 'a>> {
        Box::pin(async move {
            let api_key = self.cfg.openai.api_key.trim();
            if api_key.is_empty() {
                return Err(AgentError::Failed(
                    "未配置 OpenAI API Key（请在 madoka.toml 的 [openai].api_key 或环境变量 OPENAI_API_KEY 中设置）"
                        .to_string(),
                ));
            }
            let url = openai_models_url(&self.cfg.openai.api_base);
            let (status, body) = send_with_cancel_and_retry(
                || self.client.get(&url).bearer_auth(api_key),
                &mut cancel_rx,
            )
            .await?;

            if !(200..300).contains(&status) {
                return Ok(format!(
                    "OpenAI 后端默认模型：{}\n（拉取 /models 返回 HTTP {}：{}）",
                    self.effective_model(None),
                    status,
                    extract_api_error_message(&body)
                ));
            }

            let mut ids: Vec<String> = serde_json::from_str::<Value>(&body)
                .ok()
                .and_then(|v| v.get("data").and_then(Value::as_array).cloned())
                .unwrap_or_default()
                .into_iter()
                .filter_map(|item| item.get("id").and_then(Value::as_str).map(str::to_string))
                .collect();
            ids.sort();
            ids.dedup();
            if ids.is_empty() {
                return Ok(format!("当前默认模型：{}", self.effective_model(None)));
            }
            let total = ids.len();
            let preview = ids
                .into_iter()
                .take(40)
                .map(|m| format!("- {m}"))
                .collect::<Vec<_>>()
                .join("\n");
            let suffix = if total > 40 {
                format!("\n...（共 {total} 个模型，已展示前 40 个）")
            } else {
                String::new()
            };
            Ok(format!(
                "OpenAI API 可用模型（默认：{}）：\n{preview}{suffix}",
                self.effective_model(None)
            ))
        })
    }

    fn ask<'a>(
        &'a self,
        req: AgentRequest<'a>,
        mut cancel_rx: watch::Receiver<bool>,
    ) -> Pin<Box<dyn Future<Output = Result<AgentReply, AgentError>> + Send + 'a>> {
        Box::pin(async move {
            let api_key = self.cfg.openai.api_key.trim();
            if api_key.is_empty() {
                return Err(AgentError::Failed(
                    "未配置 OpenAI API Key（请在 [openai].api_key 或环境变量 OPENAI_API_KEY 中设置）"
                        .to_string(),
                ));
            }

            let conv_id = req
                .conversation_id
                .map(str::trim)
                .filter(|s| is_valid_conv_id(s))
                .map(ToString::to_string)
                .unwrap_or_else(|| generate_conversation_id("oa"));
            let store_dir = sessions_dir(&self.cfg);
            let mut history = load_history(&store_dir, &conv_id);
            let (system_prompt, soul_hash) = build_system_prompt(&self.cfg, req.is_owner);
            let images = collect_inline_images(req.media_dir);

            let mut wire_messages: Vec<Value> = Vec::with_capacity(history.len() + 2);
            if let Some(sys) = system_prompt {
                wire_messages.push(json!({ "role": "system", "content": sys }));
            }
            for m in &history {
                wire_messages.push(json!({ "role": m.role, "content": m.content }));
            }
            if images.is_empty() {
                wire_messages.push(json!({ "role": "user", "content": req.prompt }));
            } else {
                let mut content_parts = vec![json!({ "type": "text", "text": req.prompt })];
                for img in &images {
                    content_parts.push(json!({
                        "type": "image_url",
                        "image_url": {
                            "url": format!("data:{};base64,{}", img.media_type, img.b64)
                        }
                    }));
                }
                wire_messages.push(json!({ "role": "user", "content": content_parts }));
            }

            let model = self.effective_model(req.model);
            let mut payload = json!({
                "model": model,
                "messages": wire_messages,
                "max_tokens": self.cfg.openai.max_tokens,
            });
            if let Some(temp) = self.cfg.openai.temperature {
                payload["temperature"] = json!(temp);
            }

            let url = openai_chat_completions_url(&self.cfg.openai.api_base);
            let reply_text = if let Some(ref stx) = req.stream_tx {
                payload["stream"] = json!(true);
                let (status, body, streamed) = send_sse_with_cancel_and_retry(
                    SseDialect::OpenAi,
                    || self.client.post(&url).bearer_auth(api_key).json(&payload),
                    stx,
                    &mut cancel_rx,
                )
                .await?;
                if !(200..300).contains(&status) {
                    return Err(AgentError::Failed(format!(
                        "OpenAI API HTTP {}: {}",
                        status,
                        extract_api_error_message(&body)
                    )));
                }
                if streamed {
                    body
                } else {
                    parse_openai_response_text(&body).map_err(AgentError::Failed)?
                }
            } else {
                let (status, body) = send_with_cancel_and_retry(
                    || self.client.post(&url).bearer_auth(api_key).json(&payload),
                    &mut cancel_rx,
                )
                .await?;
                if !(200..300).contains(&status) {
                    return Err(AgentError::Failed(format!(
                        "OpenAI API HTTP {}: {}",
                        status,
                        extract_api_error_message(&body)
                    )));
                }
                parse_openai_response_text(&body).map_err(AgentError::Failed)?
            };
            let final_text = if reply_text.is_empty() {
                "（空回复）".to_string()
            } else {
                reply_text
            };

            history.push(StoredMessage {
                role: "user".to_string(),
                content: req.prompt.to_string(),
            });
            history.push(StoredMessage {
                role: "assistant".to_string(),
                content: final_text.clone(),
            });
            save_history(
                &store_dir,
                &conv_id,
                &history,
                self.cfg.openai.max_history_messages,
            );

            Ok(AgentReply {
                conversation_id: conv_id,
                response: final_text,
                injected_soul_hash: soul_hash,
                injected_compaction_step: None,
            })
        })
    }
}

// ===========================================================================
// 2. Anthropic Claude Messages API Runtime (`claude_api`)
// ===========================================================================

pub fn claude_messages_url(api_base: &str) -> String {
    let trimmed = api_base.trim().trim_end_matches('/');
    if trimmed.ends_with("/messages") {
        trimmed.to_string()
    } else if trimmed.ends_with("/v1") {
        format!("{trimmed}/messages")
    } else {
        format!("{trimmed}/v1/messages")
    }
}

pub fn claude_models_url(api_base: &str) -> String {
    let trimmed = api_base.trim().trim_end_matches('/');
    if let Some(prefix) = trimmed.strip_suffix("/messages") {
        format!("{prefix}/models")
    } else if trimmed.ends_with("/v1") {
        format!("{trimmed}/models")
    } else {
        format!("{trimmed}/v1/models")
    }
}

pub fn parse_claude_response_text(body: &str) -> Result<String, String> {
    let v: Value =
        serde_json::from_str(body).map_err(|e| format!("invalid Claude JSON response: {e}"))?;
    let blocks = v
        .get("content")
        .and_then(Value::as_array)
        .ok_or_else(|| {
            format!(
                "missing content array in Claude response: {}",
                extract_api_error_message(body)
            )
        })?;
    let mut texts = Vec::new();
    for block in blocks {
        if block.get("type").and_then(Value::as_str) == Some("text") {
            if let Some(t) = block.get("text").and_then(Value::as_str) {
                let trimmed = t.trim();
                if !trimmed.is_empty() {
                    texts.push(trimmed);
                }
            }
        }
    }
    Ok(texts.join("\n"))
}

#[derive(Clone)]
pub struct ClaudeApiRunner {
    cfg: AppConfig,
    client: Client,
}

impl ClaudeApiRunner {
    pub fn new(cfg: AppConfig) -> Result<Self, String> {
        let client = build_http_client(&cfg.proxy_url, cfg.claude.timeout_secs)?;
        Ok(Self { cfg, client })
    }

    fn effective_model<'a>(&'a self, override_model: Option<&'a str>) -> &'a str {
        override_model
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or_else(|| {
                self.cfg
                    .default_model
                    .as_deref()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
            })
            .unwrap_or(self.cfg.claude.model.as_str())
    }
}

impl AgentRuntime for ClaudeApiRunner {
    fn backend_kind(&self) -> RuntimeBackend {
        RuntimeBackend::ClaudeApi
    }

    fn list_models<'a>(
        &'a self,
        mut cancel_rx: watch::Receiver<bool>,
    ) -> Pin<Box<dyn Future<Output = Result<String, AgentError>> + Send + 'a>> {
        Box::pin(async move {
            let api_key = self.cfg.claude.api_key.trim();
            if api_key.is_empty() {
                return Err(AgentError::Failed(
                    "未配置 Anthropic Claude API Key（请在 [claude].api_key 或环境变量 ANTHROPIC_API_KEY 中设置）"
                        .to_string(),
                ));
            }
            let url = claude_models_url(&self.cfg.claude.api_base);
            let version = self.cfg.claude.api_version.as_str();
            let (status, body) = send_with_cancel_and_retry(
                || {
                    self.client
                        .get(&url)
                        .header("x-api-key", api_key)
                        .header("anthropic-version", version)
                },
                &mut cancel_rx,
            )
            .await?;

            if !(200..300).contains(&status) {
                return Ok(format!(
                    "Claude 后端默认模型：{}\n（拉取 /v1/models 返回 HTTP {}：{}）",
                    self.effective_model(None),
                    status,
                    extract_api_error_message(&body)
                ));
            }

            let ids: Vec<String> = serde_json::from_str::<Value>(&body)
                .ok()
                .and_then(|v| v.get("data").and_then(Value::as_array).cloned())
                .unwrap_or_default()
                .into_iter()
                .filter_map(|item| item.get("id").and_then(Value::as_str).map(str::to_string))
                .collect();
            if ids.is_empty() {
                return Ok(format!("当前默认模型：{}", self.effective_model(None)));
            }
            let preview = ids
                .into_iter()
                .take(30)
                .map(|m| format!("- {m}"))
                .collect::<Vec<_>>()
                .join("\n");
            Ok(format!(
                "Claude API 可用模型（默认：{}）：\n{preview}",
                self.effective_model(None)
            ))
        })
    }

    fn ask<'a>(
        &'a self,
        req: AgentRequest<'a>,
        mut cancel_rx: watch::Receiver<bool>,
    ) -> Pin<Box<dyn Future<Output = Result<AgentReply, AgentError>> + Send + 'a>> {
        Box::pin(async move {
            let api_key = self.cfg.claude.api_key.trim();
            if api_key.is_empty() {
                return Err(AgentError::Failed(
                    "未配置 Anthropic Claude API Key（请在 [claude].api_key 或环境变量 ANTHROPIC_API_KEY 中设置）"
                        .to_string(),
                ));
            }

            let conv_id = req
                .conversation_id
                .map(str::trim)
                .filter(|s| is_valid_conv_id(s))
                .map(ToString::to_string)
                .unwrap_or_else(|| generate_conversation_id("cl"));
            let store_dir = sessions_dir(&self.cfg);
            let raw_history = load_history(&store_dir, &conv_id);
            let mut history = normalize_alternating_messages(&raw_history);
            let (system_prompt, soul_hash) = build_system_prompt(&self.cfg, req.is_owner);
            let images = collect_inline_images(req.media_dir);

            // Build wire messages ensuring strict user/assistant alternation.
            let mut wire_messages: Vec<Value> = Vec::with_capacity(history.len() + 1);
            let mut merged_tail_user: Option<String> = None;
            if history.last().is_some_and(|m| m.role == "user") {
                merged_tail_user = history.pop().map(|m| m.content);
            }
            for m in &history {
                wire_messages.push(json!({ "role": m.role, "content": m.content }));
            }

            let effective_user_text = match merged_tail_user {
                Some(prev) => format!("{prev}\n\n{}", req.prompt),
                None => req.prompt.to_string(),
            };
            if images.is_empty() {
                wire_messages.push(json!({ "role": "user", "content": effective_user_text }));
            } else {
                let mut blocks = Vec::with_capacity(images.len() + 1);
                for img in &images {
                    blocks.push(json!({
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": img.media_type,
                            "data": img.b64,
                        }
                    }));
                }
                blocks.push(json!({ "type": "text", "text": effective_user_text }));
                wire_messages.push(json!({ "role": "user", "content": blocks }));
            }

            let model = self.effective_model(req.model);
            let mut payload = json!({
                "model": model,
                "max_tokens": self.cfg.claude.max_tokens,
                "messages": wire_messages,
            });
            if let Some(sys) = system_prompt {
                payload["system"] = json!(sys);
            }
            if let Some(temp) = self.cfg.claude.temperature {
                payload["temperature"] = json!(temp);
            }

            let url = claude_messages_url(&self.cfg.claude.api_base);
            let version = self.cfg.claude.api_version.as_str();
            let reply_text = if let Some(ref stx) = req.stream_tx {
                payload["stream"] = json!(true);
                let (status, body, streamed) = send_sse_with_cancel_and_retry(
                    SseDialect::Claude,
                    || {
                        self.client
                            .post(&url)
                            .header("x-api-key", api_key)
                            .header("anthropic-version", version)
                            .json(&payload)
                    },
                    stx,
                    &mut cancel_rx,
                )
                .await?;
                if !(200..300).contains(&status) {
                    return Err(AgentError::Failed(format!(
                        "Claude API HTTP {}: {}",
                        status,
                        extract_api_error_message(&body)
                    )));
                }
                if streamed {
                    body
                } else {
                    parse_claude_response_text(&body).map_err(AgentError::Failed)?
                }
            } else {
                let (status, body) = send_with_cancel_and_retry(
                    || {
                        self.client
                            .post(&url)
                            .header("x-api-key", api_key)
                            .header("anthropic-version", version)
                            .json(&payload)
                    },
                    &mut cancel_rx,
                )
                .await?;
                if !(200..300).contains(&status) {
                    return Err(AgentError::Failed(format!(
                        "Claude API HTTP {}: {}",
                        status,
                        extract_api_error_message(&body)
                    )));
                }
                parse_claude_response_text(&body).map_err(AgentError::Failed)?
            };
            let final_text = if reply_text.is_empty() {
                "（空回复）".to_string()
            } else {
                reply_text
            };

            history.push(StoredMessage {
                role: "user".to_string(),
                content: effective_user_text,
            });
            history.push(StoredMessage {
                role: "assistant".to_string(),
                content: final_text.clone(),
            });
            save_history(
                &store_dir,
                &conv_id,
                &history,
                self.cfg.claude.max_history_messages,
            );

            Ok(AgentReply {
                conversation_id: conv_id,
                response: final_text,
                injected_soul_hash: soul_hash,
                injected_compaction_step: None,
            })
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn builds_openai_and_claude_endpoint_urls_cleanly() {
        assert_eq!(
            openai_chat_completions_url("https://api.openai.com"),
            "https://api.openai.com/v1/chat/completions"
        );
        assert_eq!(
            openai_chat_completions_url("https://api.example.com/v1/"),
            "https://api.example.com/v1/chat/completions"
        );
        assert_eq!(
            openai_chat_completions_url("https://api.example.com/v1/chat/completions"),
            "https://api.example.com/v1/chat/completions"
        );
        assert_eq!(
            openai_models_url("https://api.example.com/v1/chat/completions"),
            "https://api.example.com/v1/models"
        );

        assert_eq!(
            claude_messages_url("https://api.anthropic.com"),
            "https://api.anthropic.com/v1/messages"
        );
        assert_eq!(
            claude_messages_url("https://proxy.example.com/v1/"),
            "https://proxy.example.com/v1/messages"
        );
        assert_eq!(
            claude_models_url("https://proxy.example.com/v1/messages"),
            "https://proxy.example.com/v1/models"
        );
    }

    #[test]
    fn parses_openai_and_claude_responses_and_skips_thinking_blocks() {
        let oa = r#"{"choices":[{"message":{"role":"assistant","content":"你好呀"}}]}"#;
        assert_eq!(parse_openai_response_text(oa).unwrap(), "你好呀");

        let oa_parts = r#"{"choices":[{"message":{"content":[{"type":"text","text":"第一段"},{"type":"text","text":"第二段"}]}}]}"#;
        assert_eq!(parse_openai_response_text(oa_parts).unwrap(), "第一段\n第二段");

        let cl = r#"{"content":[{"type":"thinking","thinking":"internal"},{"type":"text","text":"早上好"},{"type":"text","text":"喝茶吗"}]}"#;
        assert_eq!(parse_claude_response_text(cl).unwrap(), "早上好\n喝茶吗");
    }

    #[test]
    fn normalizes_alternating_history_and_persists_with_window() {
        let msgs = vec![
            StoredMessage { role: "assistant".into(), content: "stale".into() },
            StoredMessage { role: "user".into(), content: "hi".into() },
            StoredMessage { role: "user".into(), content: "there".into() },
            StoredMessage { role: "assistant".into(), content: "hello".into() },
        ];
        let norm = normalize_alternating_messages(&msgs);
        assert_eq!(norm.len(), 2);
        assert_eq!(norm[0].role, "user");
        assert_eq!(norm[0].content, "hi\n\nthere");
        assert_eq!(norm[1].role, "assistant");

        let dir = std::env::temp_dir().join(format!(
            "madoka-http-sess-{}",
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        let many = vec![
            StoredMessage { role: "user".into(), content: "u1".into() },
            StoredMessage { role: "assistant".into(), content: "a1".into() },
            StoredMessage { role: "user".into(), content: "u2".into() },
            StoredMessage { role: "assistant".into(), content: "a2".into() },
        ];
        save_history(&dir, "test-conv-1", &many, 3);
        let reloaded = load_history(&dir, "test-conv-1");
        assert_eq!(reloaded.len(), 2);
        assert_eq!(reloaded[0].role, "user");
        assert_eq!(reloaded[0].content, "u2");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn encodes_base64_accurately() {
        assert_eq!(encode_base64(b"hello"), "aGVsbG8=");
        assert_eq!(encode_base64(b"a"), "YQ==");
        assert_eq!(encode_base64(b"ab"), "YWI=");
        assert_eq!(encode_base64(b"abc"), "YWJj");
    }

    #[test]
    fn extracts_openai_and_claude_sse_deltas() {
        assert_eq!(
            extract_sse_text_delta(
                SseDialect::OpenAi,
                r#"{"choices":[{"delta":{"content":"你好"}}]}"#
            ),
            Some("你好".into())
        );
        assert_eq!(extract_sse_text_delta(SseDialect::OpenAi, "[DONE]"), None);
        assert_eq!(
            extract_sse_text_delta(
                SseDialect::Claude,
                r#"{"type":"content_block_delta","delta":{"type":"text_delta","text":"早安"}}"#
            ),
            Some("早安".into())
        );
        assert_eq!(
            extract_sse_text_delta(
                SseDialect::Claude,
                r#"{"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"..."}}"#
            ),
            None
        );
    }
}
