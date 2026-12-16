//! OpenAI Codex App Server (`codex app-server`) runtime implementing `AgentRuntime`.
//!
//! Communicates with `codex app-server` over bidirectional newline-delimited JSON-RPC 2.0 on stdio:
//! - Handshake: `initialize` -> `initialized`
//! - Session lifecycle: `thread/start` / `thread/resume` (with automatic fallback to `thread/start`)
//! - Turn execution: `turn/start` with text + `localImage` attachments, streaming `item/agentMessage/delta`
//! - Tool approvals: server-initiated `item/commandExecution/requestApproval` and
//!   `item/fileChange/requestApproval` gated by Madoka's `GuestPolicy`
//! - Cancellation: sends `turn/interrupt` before terminating the child process
//! - Model discovery: `model/list`

mod approvals;

use crate::core::config::AppConfig;
use crate::runtime::common::media::collect_media_image_paths;
use crate::runtime::common::{
    guest_policy::GuestPolicy,
    is_cancelled,
    rpc_stdio::{RpcEvent, RpcReadError, StdioRpcProcess},
    rpc_turn::{RpcTurn, TurnInput, TurnText},
    truncate_diag,
};
use crate::runtime::{
    AgentError, AgentFuture, AgentReply, AgentRequest, AgentRuntime, RuntimeBackend, StreamChunk,
};
use approvals::handle_server_request;
use serde_json::{Value, json};
use std::collections::HashSet;
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, watch};

const HANDSHAKE_TIMEOUT_SECS: u64 = 30;
const MODEL_LIST_TIMEOUT_SECS: u64 = 25;

#[derive(Clone)]
pub struct CodexAppServerRunner {
    cfg: AppConfig,
}

impl CodexAppServerRunner {
    pub fn new(cfg: AppConfig) -> Self {
        Self { cfg }
    }

    async fn handshake(
        rpc: &mut StdioRpcProcess,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<(), AgentError> {
        let init_id = rpc
            .send_request(
                "initialize",
                json!({
                    "clientInfo": {
                        "name": "madoka",
                        "title": "Madoka",
                        "version": env!("CARGO_PKG_VERSION"),
                    },
                    "capabilities": {
                        "experimentalApi": true,
                    }
                }),
            )
            .await?;

        let deadline = Some(Instant::now() + Duration::from_secs(HANDSHAKE_TIMEOUT_SECS));
        let _ = rpc
            .wait_for_response(init_id, deadline, cancel_rx, None)
            .await?;
        rpc.send_notification("initialized", json!({})).await?;
        Ok(())
    }

    async fn run_turn(
        cfg: &AppConfig,
        input: TurnInput<'_>,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<AgentReply, AgentError> {
        if is_cancelled(cancel_rx) {
            return Err(AgentError::Cancelled);
        }
        let endpoint = &cfg.codex;
        let opts = RpcTurn::new(
            cfg,
            input,
            cfg.runtime_model(RuntimeBackend::CodexAppServer),
            endpoint.timeout_secs,
            endpoint.idle_timeout_secs,
        );
        let mut rpc = StdioRpcProcess::spawn(
            cfg,
            input.request(),
            opts.cwd,
            &endpoint.bin,
            &endpoint.args,
            "codex app-server",
        )?;

        let (approval, sandbox) = match input {
            TurnInput::Router(_) => ("on-request", "read-only"),
            TurnInput::Chat(req) if req.is_owner => (
                endpoint.owner_approval_policy.as_str(),
                endpoint.owner_sandbox.as_str(),
            ),
            TurnInput::Chat(_) => (
                endpoint.guest_approval_policy.as_str(),
                endpoint.guest_sandbox.as_str(),
            ),
        };
        let result = run_turn_session(&mut rpc, opts, approval, sandbox, cancel_rx).await;

        rpc.shutdown().await;
        result
    }

    pub async fn run_router_prompt(
        cfg: &AppConfig,
        prompt: &str,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<String, AgentError> {
        Self::run_turn(cfg, TurnInput::Router(prompt), cancel_rx)
            .await
            .map(|reply| reply.response)
    }
}
impl AgentRuntime for CodexAppServerRunner {
    fn backend_kind(&self) -> RuntimeBackend {
        RuntimeBackend::CodexAppServer
    }

    fn list_models<'a>(&'a self, mut cancel_rx: watch::Receiver<bool>) -> AgentFuture<'a, String> {
        Box::pin(async move {
            if is_cancelled(&cancel_rx) {
                return Err(AgentError::Cancelled);
            }
            let cwd = &self.cfg.guest_cwd;

            let endpoint = &self.cfg.codex;
            let mut rpc = StdioRpcProcess::spawn(
                &self.cfg,
                None,
                cwd,
                &endpoint.bin,
                &endpoint.args,
                "codex app-server",
            )?;
            let default_model = self.cfg.runtime_model(RuntimeBackend::CodexAppServer);
            let result = async {
                Self::handshake(&mut rpc, &mut cancel_rx).await?;
                let req_id = rpc.send_request("model/list", json!({})).await?;
                let deadline = Some(Instant::now() + Duration::from_secs(MODEL_LIST_TIMEOUT_SECS));
                let payload = rpc
                    .wait_for_response(req_id, deadline, &mut cancel_rx, None)
                    .await?;
                Ok::<String, AgentError>(format_model_list(&payload, default_model))
            }
            .await;
            rpc.shutdown().await;
            result
        })
    }

    fn ask<'a>(
        &'a self,
        req: AgentRequest<'a>,
        mut cancel_rx: watch::Receiver<bool>,
    ) -> AgentFuture<'a, AgentReply> {
        Box::pin(
            async move { Self::run_turn(&self.cfg, TurnInput::Chat(&req), &mut cancel_rx).await },
        )
    }
}

async fn run_turn_session(
    rpc: &mut StdioRpcProcess,
    opts: RpcTurn<'_>,
    approval_policy: &str,
    sandbox: &str,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<AgentReply, AgentError> {
    CodexAppServerRunner::handshake(rpc, cancel_rx).await?;

    let cwd_str = opts.cwd.to_string_lossy().into_owned();
    let (thread_id, is_new_session) = match opts.conversation_id {
        Some(existing_id) => {
            let mut params = json!({
                "threadId": existing_id,
                "cwd": cwd_str,
                "approvalPolicy": approval_policy,
                "sandbox": sandbox,
            });
            if let Some(m) = opts.model {
                params["model"] = json!(m);
            }
            let req_id = rpc.send_request("thread/resume", params).await?;
            let deadline = Some(Instant::now() + Duration::from_secs(HANDSHAKE_TIMEOUT_SECS));
            match rpc
                .wait_for_response(
                    req_id,
                    deadline,
                    cancel_rx,
                    Some((&opts.policy, handle_server_request)),
                )
                .await
            {
                Ok(res) => {
                    let tid = extract_thread_id(&res).unwrap_or_else(|| existing_id.to_string());
                    (tid, false)
                }
                Err(AgentError::Cancelled) => return Err(AgentError::Cancelled),
                Err(AgentError::Failed(err)) => {
                    eprintln!(
                        "[codex] thread/resume failed for {existing_id} ({err}); falling back to thread/start"
                    );
                    let tid = start_new_thread(
                        rpc,
                        &cwd_str,
                        opts.model,
                        approval_policy,
                        sandbox,
                        &opts.policy,
                        cancel_rx,
                    )
                    .await?;
                    (tid, true)
                }
            }
        }
        None => {
            let tid = start_new_thread(
                rpc,
                &cwd_str,
                opts.model,
                approval_policy,
                sandbox,
                &opts.policy,
                cancel_rx,
            )
            .await?;
            (tid, true)
        }
    };

    let (effective_prompt, injected_soul_hash) = opts.prompt(is_new_session);
    let mut input = vec![json!({
        "type": "text",
        "text": effective_prompt,
    })];
    for img in collect_media_image_paths(opts.media_dir) {
        input.push(json!({
            "type": "localImage",
            "path": img.to_string_lossy(),
        }));
    }

    let mut turn_params = json!({
        "threadId": thread_id,
        "input": input,
        "cwd": cwd_str,
        "approvalPolicy": approval_policy,
    });
    if let Some(m) = opts.model {
        turn_params["model"] = json!(m);
    }

    let turn_req_id = rpc.send_request("turn/start", turn_params).await?;

    let overall_deadline = opts.overall_deadline();
    let mut state = CodexTurnState {
        thread_id,
        ..Default::default()
    };
    let mut last_activity = Instant::now();

    loop {
        let step_deadline = opts.read_deadline(
            overall_deadline,
            last_activity,
            !state.active_tool_items.is_empty(),
        );

        match rpc.next_message(step_deadline, cancel_rx).await {
            Ok(Some(msg)) => {
                last_activity = Instant::now();

                match rpc
                    .dispatch(
                        msg,
                        turn_req_id,
                        Some((&opts.policy, handle_server_request)),
                    )
                    .await?
                {
                    RpcEvent::Unrelated => continue,
                    RpcEvent::RequestHandled { denied } => state.text.had_denied_action |= denied,

                    RpcEvent::Response(result) => {
                        if let Some(tid) = extract_turn_id(&result) {
                            state.turn_id = Some(tid);
                        }
                    }
                    RpcEvent::Notification { method, params } => {
                        match state.ingest_notification(&method, &params, opts.stream_tx) {
                            TurnEventOutcome::Continue => {}
                            TurnEventOutcome::Completed => break,
                            TurnEventOutcome::Interrupted => {
                                return if is_cancelled(cancel_rx) {
                                    Err(AgentError::Cancelled)
                                } else {
                                    Err(AgentError::Failed("Codex 回合被中断".to_string()))
                                };
                            }
                            TurnEventOutcome::Failed(err_msg) => {
                                return Err(AgentError::Failed(format!(
                                    "Codex 执行失败: {err_msg}"
                                )));
                            }
                        }
                    }
                }
            }
            Ok(None) => {
                if let Some(err) = state.last_error.take() {
                    return Err(AgentError::Failed(format!("Codex 执行失败: {err}")));
                }
                return Err(rpc.disconnected().await);
            }
            Err(RpcReadError::Cancelled) => {
                send_turn_interrupt(rpc, &state.thread_id, state.turn_id.as_deref()).await;
                return Err(AgentError::Cancelled);
            }
            Err(RpcReadError::Timeout) => {
                send_turn_interrupt(rpc, &state.thread_id, state.turn_id.as_deref()).await;

                return Err(opts.timeout_error("Codex", overall_deadline));
            }
            Err(RpcReadError::Io(e)) => {
                return Err(AgentError::Failed(format!(
                    "读取 codex app-server 输出失败: {e}"
                )));
            }
        }
    }

    let response = state.resolve_final_response();
    Ok(AgentReply {
        conversation_id: state.thread_id,
        response,
        injected_soul_hash,
        injected_compaction_step: None,
    })
}

async fn start_new_thread(
    rpc: &mut StdioRpcProcess,
    cwd_str: &str,
    model: Option<&str>,
    approval_policy: &str,
    sandbox: &str,
    policy: &GuestPolicy,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<String, AgentError> {
    let mut params = json!({
        "cwd": cwd_str,
        "approvalPolicy": approval_policy,
        "sandbox": sandbox,
    });
    if let Some(m) = model {
        params["model"] = json!(m);
    }
    let req_id = rpc.send_request("thread/start", params).await?;
    let deadline = Some(Instant::now() + Duration::from_secs(HANDSHAKE_TIMEOUT_SECS));
    let res = rpc
        .wait_for_response(
            req_id,
            deadline,
            cancel_rx,
            Some((policy, handle_server_request)),
        )
        .await?;
    extract_thread_id(&res).ok_or_else(|| {
        AgentError::Failed(format!(
            "Codex thread/start 响应缺少 threadId: {}",
            truncate_diag(&res.to_string(), 200)
        ))
    })
}

async fn send_turn_interrupt(rpc: &mut StdioRpcProcess, thread_id: &str, turn_id: Option<&str>) {
    let mut params = json!({ "threadId": thread_id });
    if let Some(tid) = turn_id {
        params["turnId"] = json!(tid);
    }
    let _ = rpc.send_request("turn/interrupt", params).await;
}

fn extract_thread_id(val: &Value) -> Option<String> {
    val.get("thread")
        .and_then(|t| t.get("id"))
        .and_then(Value::as_str)
        .or_else(|| val.get("threadId").and_then(Value::as_str))
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(ToString::to_string)
}

fn extract_turn_id(val: &Value) -> Option<String> {
    val.get("turn")
        .and_then(|t| t.get("id"))
        .and_then(Value::as_str)
        .or_else(|| val.get("turnId").and_then(Value::as_str))
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(ToString::to_string)
}

#[derive(Debug, Default)]
struct CodexTurnState {
    thread_id: String,
    turn_id: Option<String>,
    active_tool_items: HashSet<String>,
    current_agent_item_id: Option<String>,

    text: TurnText,
    last_completed_agent_text: Option<String>,
    last_error: Option<String>,
}

enum TurnEventOutcome {
    Continue,
    Completed,
    Interrupted,
    Failed(String),
}

impl CodexTurnState {
    fn ingest_notification(
        &mut self,
        method: &str,
        params: &Value,
        stream_tx: Option<&mpsc::UnboundedSender<StreamChunk>>,
    ) -> TurnEventOutcome {
        if params
            .get("threadId")
            .and_then(Value::as_str)
            .is_some_and(|id| id != self.thread_id)
            || self
                .turn_id
                .as_deref()
                .zip(params.get("turnId").and_then(Value::as_str))
                .is_some_and(|(expected, id)| id != expected)
        {
            return TurnEventOutcome::Continue;
        }
        match method {
            "turn/started" => {
                if let Some(tid) = extract_turn_id(params) {
                    self.turn_id = Some(tid);
                }
                TurnEventOutcome::Continue
            }
            "item/started" => {
                if let Some(item) = params.get("item") {
                    let item_type = item
                        .get("type")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .trim();
                    let item_id = item
                        .get("id")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    if is_tool_item_type(item_type) {
                        if !item_id.is_empty() {
                            self.active_tool_items.insert(item_id);
                        }

                        self.text.boundary(stream_tx);
                        self.current_agent_item_id = None;
                        self.last_completed_agent_text = None;
                    }
                }
                TurnEventOutcome::Continue
            }
            "item/agentMessage/delta" | "item/delta" => {
                let delta = params
                    .get("delta")
                    .and_then(|d| d.as_str().or_else(|| d.get("text").and_then(Value::as_str)))
                    .unwrap_or("");
                if !delta.is_empty() {
                    if let Some(id) = params.get("itemId").and_then(Value::as_str) {
                        if self
                            .current_agent_item_id
                            .as_deref()
                            .is_some_and(|prev| prev != id)
                        {
                            self.text.boundary(stream_tx);
                            self.last_completed_agent_text = None;
                        }
                        if self.current_agent_item_id.as_deref() != Some(id) {
                            self.current_agent_item_id = Some(id.to_owned());
                        }
                    }
                    self.text.push(delta, stream_tx);
                }
                TurnEventOutcome::Continue
            }
            "item/completed" => {
                if let Some(item) = params.get("item") {
                    if let Some(id) = item.get("id").and_then(Value::as_str) {
                        self.active_tool_items.remove(id);
                    }
                    let item_type = item
                        .get("type")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .trim();
                    if matches!(item_type, "agentMessage" | "agent_message")
                        && let Some(text) = extract_agent_item_text(item)
                        && !text.is_empty()
                    {
                        self.last_completed_agent_text = Some(text);
                    }
                }
                TurnEventOutcome::Continue
            }
            "turn/completed" => {
                if let Some(expected) = self.turn_id.as_deref()
                    && let Some(actual) = extract_turn_id(params)
                    && actual != expected
                {
                    return TurnEventOutcome::Continue;
                }
                let status = params
                    .get("turn")
                    .and_then(|t| t.get("status"))
                    .and_then(Value::as_str)
                    .or_else(|| params.get("status").and_then(Value::as_str))
                    .unwrap_or("completed")
                    .trim()
                    .to_ascii_lowercase();
                match status.as_str() {
                    "interrupted" | "cancelled" | "canceled" => TurnEventOutcome::Interrupted,
                    "failed" | "error" => {
                        let msg = params
                            .get("turn")
                            .and_then(|t| t.get("error"))
                            .or_else(|| params.get("error"))
                            .and_then(|e| {
                                e.get("message")
                                    .and_then(Value::as_str)
                                    .or_else(|| e.as_str())
                            })
                            .or(self.last_error.as_deref())
                            .unwrap_or("未知错误");
                        TurnEventOutcome::Failed(truncate_diag(msg, 240))
                    }

                    _ => TurnEventOutcome::Completed,
                }
            }
            "error" => {
                let will_retry = params
                    .get("willRetry")
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                let msg = params
                    .get("error")
                    .and_then(|e| {
                        e.get("message")
                            .and_then(Value::as_str)
                            .or_else(|| e.as_str())
                    })
                    .or_else(|| params.get("message").and_then(Value::as_str))
                    .unwrap_or("Codex error");
                if will_retry {
                    eprintln!("[codex] transient error (will retry): {msg}");

                    self.text.boundary(stream_tx);
                    self.text = TurnText::default();
                    self.last_completed_agent_text = None;
                    self.current_agent_item_id = None;
                    self.active_tool_items.clear();
                } else {
                    self.last_error = Some(truncate_diag(msg, 240));
                }
                TurnEventOutcome::Continue
            }
            _ => TurnEventOutcome::Continue,
        }
    }

    fn resolve_final_response(&self) -> String {
        if let Some(ref text) = self.last_completed_agent_text {
            let trimmed = text.trim();
            if !trimmed.is_empty() {
                return trimmed.to_string();
            }
        }

        self.text.finish()
    }
}
fn is_tool_item_type(item_type: &str) -> bool {
    !item_type.is_empty()
        && !matches!(
            item_type,
            "agentMessage" | "agent_message" | "userMessage" | "user_message" | "reasoning"
        )
}

fn extract_agent_item_text(item: &Value) -> Option<String> {
    if let Some(t) = item.get("text").and_then(Value::as_str) {
        let trimmed = t.trim();
        if !trimmed.is_empty() {
            return Some(trimmed.to_string());
        }
    }
    if let Some(parts) = item.get("content").and_then(Value::as_array) {
        let mut texts = Vec::new();
        for p in parts {
            if let Some(t) = p.get("text").and_then(Value::as_str)
                && !t.trim().is_empty()
            {
                texts.push(t.trim());
            }
        }
        if !texts.is_empty() {
            return Some(texts.join("\n"));
        }
    }
    None
}

pub fn format_model_list(payload: &Value, default_override: Option<&str>) -> String {
    let entries = payload
        .get("data")
        .or_else(|| payload.get("models"))
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();

    if entries.is_empty() {
        return format!(
            "Codex App Server 当前默认模型：{}",
            default_override.unwrap_or("（跟随 Codex 默认配置）")
        );
    }

    let mut lines = Vec::new();
    for entry in entries.iter().take(40) {
        let id = entry
            .get("model")
            .or_else(|| entry.get("id"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let Some(id) = id else { continue };
        let display = entry
            .get("displayName")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty() && *s != id);
        let is_default = entry
            .get("isDefault")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let mut line = format!("- {id}");
        if let Some(name) = display {
            line.push_str(&format!(" ({name})"));
        }
        if is_default {
            line.push_str(" [default]");
        }
        lines.push(line);
    }

    let header = match default_override {
        Some(m) => format!("Codex App Server 可用模型（配置默认：{m}）："),
        None => "Codex App Server 可用模型：".to_string(),
    };
    if entries.len() > 40 {
        format!(
            "{header}\n{}\n...（共 {} 个模型，已展示前 40 个）",
            lines.join("\n"),
            entries.len()
        )
    } else {
        format!("{header}\n{}", lines.join("\n"))
    }
}

#[cfg(test)]
mod tests;
