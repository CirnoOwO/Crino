//! OpenAI Codex App Server (`codex app-server`) runtime implementing `AgentRuntime`.
//!
//! Communicates with `codex app-server` over bidirectional newline-delimited JSON-RPC 2.0 on stdio:
//! - Handshake: `initialize` -> `initialized`
//! - Session lifecycle: `thread/start` / `thread/resume` (with automatic fallback to `thread/start`)
//! - Turn execution: `turn/start` with text + `localImage` attachments, streaming `item/agentMessage/delta`
//! - Tool approvals: server-initiated `item/commandExecution/requestApproval` and
//!   `item/fileChange/requestApproval` gated by Cirno's `GuestPolicy`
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
                        "name": "cirno",
                        "title": "Cirno",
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
        let account = crate::runtime::QQ_QUOTA_ACCOUNT
            .try_with(|account| *account)
            .ok()
            .flatten();
        let mut quota = match account {
            Some(uid) if !cfg.has_full_access(uid) => {
                Some(qq_quota::Meter::acquire(cfg, uid, cancel_rx).await?)
            }
            _ => None,
        };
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
        // Drawing is a separate, authenticated QQ action. Chat must not invoke it implicitly.
        let mut args = endpoint.args.clone();
        if cfg.owner_private_only {
            args.extend(["-c".into(), "features.image_generation=false".into()]);
        }
        let mut rpc = StdioRpcProcess::spawn(
            cfg,
            input.request(),
            opts.cwd,
            &endpoint.bin,
            &args,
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
        let mut result = run_turn_session(
            &mut rpc, opts, approval, sandbox, cancel_rx, quota.as_mut(),
        ).await;

        // Settle even when the user recalled the message or the turn failed.
        // A dropped future leaves a durable pending sample for the next admission.
        if let Some(meter) = quota.as_mut()
            && meter.finish(&mut rpc).await.is_err()
        {
            eprintln!("[qq-quota] settlement deferred until the next account snapshot");
        }
        if let (TurnInput::Chat(_), Some(meter), Ok(reply)) = (input, quota.as_ref(), &mut result)
            && !crate::core::reply::is_noreply_response(&reply.response)
            && let Some(message) = meter.exhausted()
        {
            reply.response.push_str("\n\n");
            reply.response.push_str(&message);
        }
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
    mut quota: Option<&mut qq_quota::Meter>,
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

    if let Some(meter) = quota.as_deref_mut() {
        meter.begin(rpc, cancel_rx).await?;
        if is_cancelled(cancel_rx) {
            return Err(AgentError::Cancelled);
        }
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
                        if method == "thread/tokenUsage/updated"
                            && let Some(meter) = quota.as_deref_mut()
                        {
                            meter.usage(&params, &state.thread_id, state.turn_id.as_deref())?;
                        }
                        if method == "account/rateLimits/updated"
                            && let Some(meter) = quota.as_deref_mut()
                            && let Err(err) = meter.updated(&params)
                        {
                            send_turn_interrupt(rpc, &state.thread_id, state.turn_id.as_deref()).await;
                            return Err(err);
                        }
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

pub(crate) mod qq_quota {
    use super::{AgentError, AppConfig, StdioRpcProcess, Value, is_cancelled, json, watch};
    use serde::{Deserialize, Serialize};
    use std::collections::BTreeMap;
    use std::fs;
    use std::io::Write;
    use std::path::{Path, PathBuf};
    use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
    use tokio::sync::{Mutex, MutexGuard};

    // The weekly pool is measured in fixed-point provider percentage points.
    const UNIT: u32 = 10_000;
    const WEEK_LIMIT: u32 = 15 * UNIT;
    // A five-hour window starts with the first admitted guest. All groups
    // share it. The pool is independent of the per-member threshold.
    const PERIOD: u64 = 5 * 3600;
    const MEMBER: u64 = 36_000;
    const POOL: u64 = 360_000;
    // Reserve one typical turn until the first actual usage report. A crash
    // or a provider that sends no usage must not make requests free.
    const RESERVE: u64 = 10_500;
    const WEEK: &str = "呜哇，大家这周的共享额度用完啦！";
    const SHORT: &str = "哎呀，大家这五小时的共享额度用完啦！";
    const PERSONAL: &str = "哎呀，你这五小时的个人额度用完啦！";
    const BOTH: &str = "呜哇，五小时额度和大家的周额度都用完啦！";
    const UNAVAILABLE: &str = "咦，咱暂时查不到周额度，稍后再来找咱吧！";
    const SNAPSHOT_TIMEOUT: Duration = Duration::from_secs(8);
    static GUEST_TURNS: Mutex<()> = Mutex::const_new(());

    // Only locally generated quota messages may pass through the QQ error filter.
    pub(crate) fn notice(text: &str) -> Option<&str> {
        if text == UNAVAILABLE {
            return Some(UNAVAILABLE);
        }
        let (reason, times) = text.split_once('\n')?;
        if ![WEEK, SHORT, PERSONAL, BOTH].contains(&reason) {
            return None;
        }
        let (short, week) = times
            .strip_prefix("五小时额度：")?
            .split_once("\n共享周额度：")?;
        let week = week.strip_suffix("\n都是北京时间哦，等冰力恢复了再来找咱吧！⑨")?;
        let valid = |s: &str| {
            s == "已恢复，下次使用时重新计时"
                || s == "平台暂未给出刷新时间"
                || (s.len() <= 40
                    && s.ends_with(" 刷新")
                    && s.trim_end_matches(" 刷新")
                        .chars()
                        .all(|c| c.is_ascii_digit() || "月日 :".contains(c)))
        };
        (valid(short) && valid(week)).then_some(text)
    }

    // Format provider Unix seconds in Beijing time, independent of container TZ.
    fn reset_time(until: u64, at: u64) -> String {
        if until == 0 {
            return "平台暂未给出刷新时间".into();
        }
        if until <= at {
            return "已恢复，下次使用时重新计时".into();
        }
        let Some(local) = until.checked_add(8 * 3600) else {
            return "平台暂未给出刷新时间".into();
        };
        let mut day = local / (24 * 3600);
        for year in 1970..=9999 {
            let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
            let days = if leap { 366 } else { 365 };
            if day >= days {
                day -= days;
                continue;
            }
            for (index, length) in [
                31,
                if leap { 29 } else { 28 },
                31,
                30,
                31,
                30,
                31,
                31,
                30,
                31,
                30,
                31,
            ]
            .into_iter()
            .enumerate()
            {
                if day < length {
                    return format!(
                        "{}月{}日 {:02}:{:02}:{:02} 刷新",
                        index + 1,
                        day + 1,
                        local / 3600 % 24,
                        local / 60 % 60,
                        local % 60
                    );
                }
                day -= length;
            }
        }
        "平台暂未给出刷新时间".into()
    }

    fn unavailable() -> AgentError {
        AgentError::Failed(UNAVAILABLE.to_owned())
    }

    fn now() -> Result<u64, AgentError> {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs())
            .map_err(|_| unavailable())
    }

    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
    struct Window {
        until: u64,
        used: u32,
    }

    impl Window {
        fn parse(value: &Value, at: u64) -> Option<Self> {
            let percent = value.get("usedPercent")?.as_f64()?;
            if !percent.is_finite() || !(0.0..=100.0).contains(&percent) {
                return None;
            }
            let used = (percent * f64::from(UNIT)).round() as u32;
            let until = match value.get("resetsAt") {
                None | Some(Value::Null) if percent == 0.0 => 0,
                Some(v) => v.as_u64().filter(|end| *end > at)?,
                None => return None,
            };
            Some(Self { until, used })
        }

        fn delta(self, previous: Self, at: u64) -> Result<u32, AgentError> {
            if previous.until <= at {
                // A turn can straddle a provider reset. Only the new window
                // still matters for admission after that boundary.
                Ok(self.used)
            } else {
                self.used.checked_sub(previous.used).ok_or_else(unavailable)
            }
        }
    }

    // Old pending records also contained a provider short window. Serde
    // ignores that obsolete field while preserving the weekly settlement.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
    struct Sample {
        week: Window,
    }

    impl Sample {
        fn parse(payload: &Value, at: u64) -> Option<Self> {
            let limits = payload
                .pointer("/rateLimitsByLimitId/codex")
                .filter(|v| v.is_object())
                .or_else(|| payload.get("rateLimits"))?;
            if limits
                .get("limitId")
                .and_then(Value::as_str)
                .is_some_and(|id| !id.eq_ignore_ascii_case("codex"))
            {
                return None;
            }
            let week = ["primary", "secondary"]
                .iter()
                .filter_map(|k| limits.get(*k))
                .find(|v| v["windowDurationMins"].as_u64() == Some(7 * 24 * 60))?;
            Some(Self {
                week: Window::parse(week, at)?,
            })
        }
    }

    async fn read_sample(
        rpc: &mut StdioRpcProcess,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<(Sample, u64), AgentError> {
        let result = tokio::time::timeout(SNAPSHOT_TIMEOUT, async {
            let id = rpc
                .send_request("account/rateLimits/read", json!({}))
                .await?;
            rpc.wait_for_response(id, Some(Instant::now() + SNAPSHOT_TIMEOUT), cancel_rx, None)
                .await
        })
        .await;
        let payload = match result {
            Ok(Ok(value)) => value,
            Ok(Err(AgentError::Cancelled)) => return Err(AgentError::Cancelled),
            _ => return Err(unavailable()),
        };
        let at = now()?;
        Ok((Sample::parse(&payload, at).ok_or_else(unavailable)?, at))
    }

    #[derive(Default, Debug, Serialize, Deserialize)]
    struct Tokens {
        until: u64,
        used: u64,
        members: BTreeMap<i64, u64>,
    }

    impl Tokens {
        fn reserve(&mut self, uid: i64, at: u64) {
            if self.until <= at {
                *self = Self {
                    until: at.saturating_add(PERIOD),
                    ..Self::default()
                };
            }
            self.charge(uid, 0, RESERVE);
        }

        fn charge(&mut self, uid: i64, refund: u64, amount: u64) {
            self.used = self.used.saturating_sub(refund).saturating_add(amount);
            let personal = self.members.entry(uid).or_default();
            *personal = personal.saturating_sub(refund).saturating_add(amount);
        }
    }

    #[derive(Debug, Default, Serialize, Deserialize)]
    struct Ledger {
        #[serde(default)]
        tokens: Tokens,
        week: Window,
        pending: Option<(i64, Sample)>,
    }

    impl Ledger {
        fn limit(&self, uid: i64, at: u64) -> Option<String> {
            let week = self.week.until > at && self.week.used >= WEEK_LIMIT;
            let shared = self.tokens.until > at && self.tokens.used >= POOL;
            let personal = self.tokens.until > at
                && self.tokens.members.get(&uid).copied().unwrap_or(0) >= MEMBER;
            let reason = match (week, shared, personal) {
                (true, false, false) => WEEK,
                (true, _, _) => BOTH,
                (_, true, _) => SHORT,
                (_, _, true) => PERSONAL,
                _ => return None,
            };
            let short = if self.tokens.until <= at {
                "已恢复，下次使用时重新计时".to_owned()
            } else {
                reset_time(self.tokens.until, at)
            };
            let weekly = reset_time(self.week.until, at);
            Some(format!(
                "{reason}\n五小时额度：{short}\n共享周额度：{weekly}\n都是北京时间哦，等冰力恢复了再来找咱吧！⑨"
            ))
        }

        fn check(&self, uid: i64, at: u64) -> Result<(), AgentError> {
            match self.limit(uid, at) {
                Some(message) => Err(AgentError::Failed(message)),
                None => Ok(()),
            }
        }

        fn reconcile(&mut self, sample: Sample, at: u64) -> Result<(), AgentError> {
            let charge = match self.pending {
                Some((_, previous)) => sample.week.delta(previous.week, at)?,
                None => 0,
            };
            if self.week.until <= at {
                self.week = Window::default();
            }
            if sample.week.until > at {
                self.week.until = sample.week.until;
            }
            self.week.used = self.week.used.saturating_add(charge);
            self.pending = None;
            Ok(())
        }

        fn load(path: &Path) -> Result<Self, AgentError> {
            match fs::read(path) {
                Ok(bytes) => serde_json::from_slice(&bytes).map_err(|_| unavailable()),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Self::default()),
                Err(_) => Err(unavailable()),
            }
        }

        fn save(&self, path: &Path) -> Result<(), AgentError> {
            let bytes = serde_json::to_vec(self).map_err(|_| unavailable())?;
            let stamp = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_err(|_| unavailable())?
                .as_nanos();
            let temp = path.with_extension(format!("{}.{}.tmp", std::process::id(), stamp));
            let mut file = fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&temp)
                .map_err(|_| unavailable())?;
            let result = file.write_all(&bytes).and_then(|_| file.sync_all());
            drop(file);
            if result.and_then(|_| fs::rename(&temp, path)).is_err() {
                let _ = fs::remove_file(&temp);
                return Err(unavailable());
            }
            Ok(())
        }
    }

    pub(super) struct Meter {
        _guard: MutexGuard<'static, ()>,
        uid: i64,
        path: PathBuf,
        ledger: Ledger,
        started: bool,
        last_total: Option<u64>,
    }

    impl Meter {
        pub(super) async fn acquire(
            cfg: &AppConfig,
            uid: i64,
            cancel_rx: &mut watch::Receiver<bool>,
        ) -> Result<Self, AgentError> {
            if uid <= 0 {
                return Err(unavailable());
            }
            let guard = tokio::select! {
                biased;
                _ = crate::runtime::wait_cancelled(cancel_rx) => return Err(AgentError::Cancelled),
                guard = GUEST_TURNS.lock() => guard,
            };
            if is_cancelled(cancel_rx) {
                return Err(AgentError::Cancelled);
            }
            fs::create_dir_all(&cfg.state_dir).map_err(|_| unavailable())?;
            let path = cfg.state_dir.join("qq-codex-guest-quota-v1.json");
            let ledger = Ledger::load(&path)?;
            // If the week rolled over during a short lockout, read its
            // new deadline before denying the turn. begin() checks again
            // before any model request can be submitted.
            let at = now()?;
            if ledger.week.until > at {
                ledger.check(uid, at)?;
            }
            Ok(Self {
                _guard: guard,
                uid,
                path,
                ledger,
                started: false,
                last_total: None,
            })
        }

        pub(super) async fn begin(
            &mut self,
            rpc: &mut StdioRpcProcess,
            cancel_rx: &mut watch::Receiver<bool>,
        ) -> Result<(), AgentError> {
            let (sample, at) = read_sample(rpc, cancel_rx).await?;
            self.ledger.reconcile(sample, at)?;
            if let Err(err) = self.ledger.check(self.uid, at) {
                self.ledger.save(&self.path)?;
                return Err(err);
            }
            if is_cancelled(cancel_rx) {
                return Err(AgentError::Cancelled);
            }
            self.ledger.tokens.reserve(self.uid, at);
            self.ledger.pending = Some((self.uid, sample));
            self.ledger.save(&self.path)?;
            self.started = true;
            Ok(())
        }

        // 'last' is the cost of the latest inference, including cached input.
        // 'total' is cumulative across the whole thread, including old turns.
        // Use it only to identify repeated usage notifications.
        pub(super) fn usage(
            &mut self,
            params: &Value,
            thread: &str,
            turn: Option<&str>,
        ) -> Result<(), AgentError> {
            if params["threadId"].as_str() != Some(thread)
                || turn.is_some_and(|id| params["turnId"].as_str() != Some(id))
            {
                return Ok(());
            }
            let usage = &params["tokenUsage"];
            let (Some(last), Some(total)) = (
                usage["last"]["totalTokens"].as_u64(),
                usage["total"]["totalTokens"].as_u64(),
            ) else {
                return Ok(());
            };
            if last == 0 || total < last || self.last_total.is_some_and(|prev| total <= prev) {
                return Ok(());
            }
            let refund = if self.last_total.is_none() {
                RESERVE
            } else {
                0
            };
            self.ledger.tokens.charge(self.uid, refund, last);
            self.last_total = Some(total);
            self.ledger.save(&self.path)
        }

        pub(super) fn exhausted(&self) -> Option<String> {
            if !self.started {
                return None;
            }
            self.ledger.limit(self.uid, now().ok()?)
        }

        pub(super) fn updated(&mut self, payload: &Value) -> Result<(), AgentError> {
            let at = now()?;
            // Other products can produce notifications on the same connection.
            let Some(sample) = Sample::parse(payload, at) else {
                return Ok(());
            };
            if self.ledger.pending == Some((self.uid, sample)) {
                return Ok(());
            }
            self.ledger.reconcile(sample, at)?;
            self.ledger.pending = Some((self.uid, sample));
            self.ledger.save(&self.path)?;
            // Allow the answer that reaches a token threshold to finish.
            if self.ledger.week.used >= WEEK_LIMIT {
                self.ledger.check(self.uid, at)?;
            }
            Ok(())
        }

        pub(super) async fn finish(&mut self, rpc: &mut StdioRpcProcess) -> Result<(), AgentError> {
            if !self.started {
                return Ok(());
            }
            let (_tx, mut rx) = watch::channel(false);
            let (sample, at) = read_sample(rpc, &mut rx).await?;
            self.ledger.reconcile(sample, at)?;
            self.ledger.save(&self.path)?;
            Ok(())
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        fn sample(percent: u32, end: u64) -> Sample {
            Sample {
                week: Window {
                    until: end,
                    used: percent * UNIT,
                },
            }
        }
        fn blocked(book: &Ledger, uid: i64, at: u64, reason: &str) {
            let Err(AgentError::Failed(msg)) = book.check(uid, at) else {
                panic!("admitted")
            };
            assert!(msg.starts_with(reason));
            assert_eq!(notice(&msg), Some(msg.as_str()));
            assert!(
                msg.contains("五小时额度：")
                    && msg.contains("共享周额度：")
                    && msg.contains("北京时间")
            );
        }
        #[test]
        fn member_reset_preserves_week() {
            let mut b = Ledger::default();
            b.reconcile(sample(31, PERIOD * 3), 10).unwrap();
            b.tokens.reserve(1, 10);
            b.tokens.charge(1, RESERVE, MEMBER - 1);
            b.check(1, 20).unwrap();
            b.tokens.charge(1, 0, 1);
            blocked(&b, 1, 20, PERSONAL);
            b.check(2, 20).unwrap();
            b.check(1, PERIOD + 10).unwrap();
            b.tokens.reserve(2, PERIOD + 10);
            assert!(!b.tokens.members.contains_key(&1));
            assert_eq!(b.tokens.used, RESERVE);
            assert_eq!(b.week.until, PERIOD * 3);
        }

        #[test]
        fn shared_pool_survives_restart() {
            let mut b = Ledger::default();
            b.reconcile(sample(0, PERIOD * 4), 1).unwrap();
            assert_eq!(MEMBER, 36_000);
            for user in 1..=9 {
                b.check(user, 10).unwrap();
                b.tokens.reserve(user, 10);
                b.tokens.charge(user, RESERVE, MEMBER);
                blocked(&b, user, 11, PERSONAL);
            }
            b.tokens.reserve(10, 12);
            b.tokens.charge(10, RESERVE, MEMBER - 1);
            b.check(11, 13).unwrap();
            b.tokens.charge(10, 0, 1);
            assert_eq!(b.tokens.used, 360_000);
            let b: Ledger = serde_json::from_slice(&serde_json::to_vec(&b).unwrap()).unwrap();
            blocked(&b, 11, PERIOD, SHORT);
            b.check(11, PERIOD + 10).unwrap();
        }

        #[test]
        fn independent_limits() {
            let mut b = Ledger::default();
            b.tokens.reserve(1, 15);
            b.tokens.charge(1, RESERVE, MEMBER);
            b.week = sample(15, PERIOD * 2).week;
            blocked(&b, 1, 16, BOTH);
            blocked(&b, 2, 16, WEEK);
            blocked(&b, 1, PERIOD + 15, WEEK);
            assert!(b.limit(1, PERIOD + 15).unwrap().contains("已恢复"));
            b.week.until = 25;
            blocked(&b, 1, 25, PERSONAL);
            b.check(2, 25).unwrap();
        }

        #[test]
        fn recover_legacy_pending_once() {
            let old = json!({"short":{"until":500,"used":1},"by_qq":{"7":1},
                "week":{"until":900,"used":UNIT},
                "pending":[7,{"short":{"until":500,"used":1},"week":{"until":900,"used":3*UNIT}}]});
            let mut b: Ledger = serde_json::from_value(old).unwrap();
            assert_eq!(b.tokens.used, 0);
            b.reconcile(sample(5, 900), 100).unwrap();
            b.reconcile(sample(9, 900), 110).unwrap();
            assert_eq!(b.week.used, 3 * UNIT);
            assert!(b.pending.is_none());
        }

        #[test]
        fn locate_week_without_short() {
            let week = json!({"usedPercent":13.25,"windowDurationMins":7*24*60,"resetsAt":900});
            let other = json!({"usedPercent":1,"windowDurationMins":300,"resetsAt":500});
            for v in [
                json!({"primary":week}),
                json!({"primary":week,"secondary":null}),
                json!({"primary":other,"secondary":week}),
            ] {
                let r = json!({"rateLimits":v});
                assert_eq!(
                    Sample::parse(&r, 600).unwrap().week.used,
                    13 * UNIT + UNIT / 4
                );
                assert!(Sample::parse(&r, 900).is_none());
            }
            for bad in [
                json!({}),
                json!({"rateLimits":{"primary":other}}),
                json!({"rateLimits":{"limitId":"other","primary":week}}),
            ] {
                assert!(Sample::parse(&bad, 100).is_none());
            }
        }

        #[test]
        fn weekly_delta_after_reset() {
            let mut b = Ledger::default();
            b.tokens.reserve(1, 20);
            for (start, end, at) in [
                (sample(50, 100), sample(51, 100), 30),
                (sample(51, 100), sample(51, 100), 50),
                (sample(51, 100), sample(2, 200), 110),
            ] {
                b.pending = Some((1, start));
                b.reconcile(end, at).unwrap();
            }
            assert_eq!(b.week.used, 2 * UNIT);
            assert_eq!(b.tokens.used, RESERVE);
        }

        #[test]
        fn beijing_dates_and_error_filter() {
            assert_eq!(reset_time(16 * 3600, 0), "1月2日 00:00:00 刷新");
            assert_eq!(
                reset_time((365 * 2 + 31 + 28) * 24 * 3600, 0),
                "2月29日 08:00:00 刷新"
            );
            assert_eq!(reset_time(365 * 24 * 3600 - 1, 0), "1月1日 07:59:59 刷新");
            assert!(notice("Codex 执行失败").is_none());
            assert!(notice(&format!("{WEEK}\n账号信息")).is_none());
        }

        #[tokio::test]
        async fn deduplicate_current_turn_usage() {
            let path = std::env::temp_dir().join(format!("tokens-{}", std::process::id()));
            let mut m = Meter {
                _guard: GUEST_TURNS.lock().await,
                uid: 3,
                path: path.clone(),
                ledger: Ledger::default(),
                started: true,
                last_total: None,
            };
            m.ledger.tokens.reserve(3, 20);
            let update = |turn: &str, last: u64, total: u64| json!({"threadId":"a","turnId":turn,"tokenUsage":{"last":{"totalTokens":last},"total":{"totalTokens":total}}});
            m.usage(&update("x", 100, 800), "a", Some("b")).unwrap();
            assert_eq!(m.ledger.tokens.used, RESERVE);
            for event in [
                update("b", 50, 900),
                update("b", 50, 900),
                update("b", 10, 910),
            ] {
                m.usage(&event, "a", Some("b")).unwrap();
            }
            let saved = Ledger::load(&path).unwrap();
            assert_eq!(saved.tokens.used, 60);
            assert_eq!(saved.tokens.members[&3], 60);
            fs::remove_file(path).unwrap();
        }
    }
}

#[cfg(test)]
mod tests;
