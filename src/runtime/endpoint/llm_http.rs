//! Native HTTP LLM runtimes implementing `AgentRuntime`:
//! - `HttpApi::OpenAi` (`openai_api`): OpenAI Chat Completions API (and any OpenAI-compatible endpoint)
//! - `HttpApi::Claude` (`claude_api`): Anthropic Claude Messages API (`/v1/messages`)
//!
//! Both runtimes persist multi-turn conversation history under `<state_dir>/http_sessions/`,
//! load persona/memory via `crate::core::persona` with owner-vs-guest isolation, support
//! multimodal image attachments from `req.media_dir`, honor `cancel_rx`, and retry transient
//! 429/5xx errors with exponential backoff.

mod history;
mod transport;

use crate::core::config::AppConfig;
use crate::core::persona::{
    append_persona_prefix, load_memory_block, load_text_file_cached, soul_and_memory_hash,
};
use crate::runtime::common::{http_client::build_http_client, is_cancelled, media::inline_images};
use crate::runtime::{
    AgentError, AgentFuture, AgentReply, AgentRequest, AgentRuntime, RuntimeBackend,
};
use history::*;
use reqwest::{Client, RequestBuilder};
use serde_json::{Value, json};
use tokio::sync::watch;
use transport::{extract_api_error_message, read_body, read_sse, send};

fn build_system_prompt(cfg: &AppConfig, is_owner: bool) -> (Option<String>, Option<String>) {
    let soul = cfg.soul_path.as_deref().and_then(load_text_file_cached);
    let memory = load_memory_block(cfg.memory_dir.as_deref(), is_owner);
    let soul = soul.as_deref().map(str::trim).filter(|s| !s.is_empty());
    let memory = memory.as_deref().map(str::trim).filter(|s| !s.is_empty());

    if soul.is_none() && memory.is_none() {
        return (None, None);
    }

    let hash = soul_and_memory_hash(soul.unwrap_or(""), memory.unwrap_or(""));
    let mut system =
        String::with_capacity(soul.map_or(0, str::len) + memory.map_or(0, str::len) + 160);
    append_persona_prefix(&mut system, soul, memory);
    (Some(system), Some(hash))
}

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
                if let Some(t) = p.get("text").and_then(Value::as_str)
                    && !t.trim().is_empty()
                {
                    texts.push(t.trim());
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
    let blocks = v.get("content").and_then(Value::as_array).ok_or_else(|| {
        format!(
            "missing content array in Claude response: {}",
            extract_api_error_message(body)
        )
    })?;
    let mut texts = Vec::new();
    for block in blocks {
        if block.get("type").and_then(Value::as_str) == Some("text")
            && let Some(t) = block.get("text").and_then(Value::as_str)
        {
            let trimmed = t.trim();
            if !trimmed.is_empty() {
                texts.push(trimmed);
            }
        }
    }
    Ok(texts.join("\n"))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HttpApi {
    OpenAi,
    Claude,
}

pub struct HttpRunner {
    cfg: AppConfig,
    client: Client,
    api: HttpApi,
}

impl HttpRunner {
    pub fn new(cfg: AppConfig, api: HttpApi) -> Result<Self, String> {
        let timeout = match api {
            HttpApi::OpenAi => cfg.openai.timeout_secs,
            HttpApi::Claude => cfg.claude.timeout_secs,
        };
        let client = build_http_client(&cfg.proxy_url, timeout)?;
        Ok(Self { cfg, client, api })
    }

    fn authorize(&self, req: RequestBuilder) -> Result<RequestBuilder, AgentError> {
        match self.api {
            HttpApi::OpenAi => {
                let key = self.cfg.openai.api_key.trim();
                if key.is_empty() {
                    return Err(AgentError::Failed(
                        "未配置 OpenAI API Key（请设置 [openai].api_key 或 OPENAI_API_KEY）".into(),
                    ));
                }
                Ok(req.bearer_auth(key))
            }
            HttpApi::Claude => {
                let key = self.cfg.claude.api_key.trim();
                if key.is_empty() {
                    return Err(AgentError::Failed("未配置 Anthropic Claude API Key（请设置 [claude].api_key 或 ANTHROPIC_API_KEY）".into()));
                }
                Ok(req
                    .header("x-api-key", key)
                    .header("anthropic-version", &self.cfg.claude.api_version))
            }
        }
    }

    fn model<'a>(&'a self, requested: Option<&'a str>) -> &'a str {
        requested
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or_else(|| self.cfg.runtime_model(self.backend_kind()))
            .unwrap_or_default()
    }

    fn payload(
        &self,
        req: &AgentRequest<'_>,
        history: &[StoredMessage],
        user: &str,
        system: Option<String>,
    ) -> Value {
        let (max_tokens, temp) = match self.api {
            HttpApi::OpenAi => (self.cfg.openai.max_tokens, self.cfg.openai.temperature),
            HttpApi::Claude => (self.cfg.claude.max_tokens, self.cfg.claude.temperature),
        };
        let mut payload = json!({"model":self.model(req.model),"max_tokens":max_tokens});
        if let Some(temp) = temp {
            payload["temperature"] = json!(temp);
        }
        if req.stream_tx.is_some() {
            payload["stream"] = json!(true);
        }
        let mut messages = Vec::with_capacity(history.len() + 2);
        if let Some(system) = system {
            match self.api {
                HttpApi::OpenAi => messages.push(json!({"role":"system","content":system})),
                HttpApi::Claude if self.cfg.claude.prompt_cache => {
                    // Stable persona + memory only. User messages and images stay outside the breakpoint.
                    payload["system"] =
                        json!([{"type":"text","text":system,"cache_control":{"type":"ephemeral"}}]);
                }
                HttpApi::Claude => payload["system"] = Value::String(system),
            }
        }
        messages.extend(
            history
                .iter()
                .map(|m| json!({"role":m.role,"content":m.content})),
        );
        let mut images = inline_images(req.media_dir).peekable();
        let mut message = json!({"role":"user"});
        message["content"] = if images.peek().is_none() {
            Value::String(user.to_owned())
        } else {
            let mut blocks = Vec::new();
            if self.api == HttpApi::OpenAi {
                blocks.push(json!({"type":"text","text":user}));
            }
            for (mime, data) in images {
                let block = match self.api {
                    HttpApi::OpenAi => {
                        let mut image = json!({"type":"image_url","image_url":{}});
                        image["image_url"]["url"] =
                            Value::String(format!("data:{mime};base64,{data}"));
                        image
                    }
                    HttpApi::Claude => {
                        let mut image =
                            json!({"type":"image","source":{"type":"base64","media_type":mime}});
                        image["source"]["data"] = Value::String(data);
                        image
                    }
                };
                blocks.push(block);
            }
            if self.api == HttpApi::Claude {
                blocks.push(json!({"type":"text","text":user}));
            }
            Value::Array(blocks)
        };
        messages.push(message);
        payload["messages"] = Value::Array(messages);
        payload
    }
}

impl AgentRuntime for HttpRunner {
    fn backend_kind(&self) -> RuntimeBackend {
        match self.api {
            HttpApi::OpenAi => RuntimeBackend::OpenAiApi,
            HttpApi::Claude => RuntimeBackend::ClaudeApi,
        }
    }

    fn list_models<'a>(&'a self, mut cancel_rx: watch::Receiver<bool>) -> AgentFuture<'a, String> {
        Box::pin(async move {
            let (label, url, limit) = match self.api {
                HttpApi::OpenAi => ("OpenAI", openai_models_url(&self.cfg.openai.api_base), 40),
                HttpApi::Claude => ("Claude", claude_models_url(&self.cfg.claude.api_base), 30),
            };
            let resp = send(self.authorize(self.client.get(url))?, &mut cancel_rx).await?;
            let status = resp.status();
            let body = read_body(resp, &mut cancel_rx).await?;
            let model = self.model(None);
            if !status.is_success() {
                return Ok(format!(
                    "{label} 后端默认模型：{model}\n（拉取 /models 返回 HTTP {}：{}）",
                    status.as_u16(),
                    extract_api_error_message(&body)
                ));
            }
            let data = serde_json::from_str::<Value>(&body).unwrap_or_default();
            let mut ids: Vec<&str> = data["data"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|m| m["id"].as_str())
                .collect();
            if self.api == HttpApi::OpenAi {
                ids.sort_unstable();
                ids.dedup();
            }
            if ids.is_empty() {
                return Ok(format!("当前默认模型：{model}"));
            }
            let mut text = format!("{label} API 可用模型（默认：{model}）：");
            for id in ids.iter().take(limit) {
                text.push_str("\n- ");
                text.push_str(id);
            }
            if ids.len() > limit {
                text.push_str(&format!(
                    "\n...（共 {} 个模型，已展示前 {limit} 个）",
                    ids.len()
                ));
            }
            Ok(text)
        })
    }

    fn ask<'a>(
        &'a self,
        req: AgentRequest<'a>,
        mut cancel_rx: watch::Receiver<bool>,
    ) -> AgentFuture<'a, AgentReply> {
        Box::pin(async move {
            if is_cancelled(&cancel_rx) {
                return Err(AgentError::Cancelled);
            }
            let (prefix, url, limit) = match self.api {
                HttpApi::OpenAi => (
                    "oa",
                    openai_chat_completions_url(&self.cfg.openai.api_base),
                    self.cfg.openai.max_history_messages,
                ),
                HttpApi::Claude => (
                    "cl",
                    claude_messages_url(&self.cfg.claude.api_base),
                    self.cfg.claude.max_history_messages,
                ),
            };
            let request = self.authorize(self.client.post(url))?;
            let conv_id = req
                .conversation_id
                .map(str::trim)
                .filter(|s| is_valid_conv_id(s))
                .map(str::to_owned)
                .unwrap_or_else(|| generate_conversation_id(prefix));
            let dir = self.cfg.state_dir.join("http_sessions");
            let mut history = load_history(&dir, &conv_id);
            let mut user = req.prompt.to_owned();
            crate::runtime::restore_qq(&mut user,history.is_empty());
            if self.api == HttpApi::Claude {
                history = normalize_alternating_messages(&history);
                if let Some(last) = history.pop_if(|m| m.role == "user") {
                    user = format!("{}\n\n{user}", last.content);
                }
            }
            let (system, injected_soul_hash) =
                build_system_prompt(&self.cfg, req.uses_owner_storage());
            // Apply the window on read as well, e.g. immediately after reducing the limit.
            let request =
                request.json(&self.payload(&req, history_window(&history, limit), &user, system));
            let resp = send(request, &mut cancel_rx).await?;
            if !resp.status().is_success() {
                let status = resp.status().as_u16();
                let body = read_body(resp, &mut cancel_rx).await?;
                return Err(AgentError::Failed(format!(
                    "{} HTTP {status}: {}",
                    self.backend_kind().as_str(),
                    extract_api_error_message(&body)
                )));
            }
            let is_sse = resp
                .headers()
                .get(reqwest::header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok())
                .is_some_and(|s| s.to_ascii_lowercase().contains("text/event-stream"));
            let mut response = match req.stream_tx.as_ref() {
                Some(tx) if is_sse => read_sse(self.api, resp, tx, &mut cancel_rx).await?,
                _ => {
                    let body = read_body(resp, &mut cancel_rx).await?;
                    match self.api {
                        HttpApi::OpenAi => parse_openai_response_text(&body),
                        HttpApi::Claude => parse_claude_response_text(&body),
                    }
                    .map_err(AgentError::Failed)?
                }
            };
            if is_cancelled(&cancel_rx) {
                return Err(AgentError::Cancelled);
            }
            if response.is_empty() {
                response = "（空回复）".into();
            }
            history.push(StoredMessage {
                role: "user".into(),
                content: user,
            });
            history.push(StoredMessage {
                role: "assistant".into(),
                content: response.clone(),
            });
            save_history(&dir, &conv_id, &history, limit);
            Ok(AgentReply {
                quota_notice: None,
                conversation_id: conv_id,
                response,
                injected_soul_hash,
                injected_compaction_step: None,
            })
        })
    }
}

#[cfg(test)]
mod tests;
