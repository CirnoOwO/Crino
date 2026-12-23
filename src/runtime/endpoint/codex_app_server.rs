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
        let result = run_turn_session(
            &mut rpc, opts, approval, sandbox, cancel_rx, quota.as_mut(),
        ).await;

        // Settle even when the user recalled the message or the turn failed.
        // A dropped future leaves a durable pending sample for the next admission.
        if let Some(meter) = quota.as_mut()
            && meter.finish(&mut rpc).await.is_err()
        {
            eprintln!("[qq-quota] settlement deferred until the next account snapshot");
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

    // Fixed-point percentage points of the entire provider window.
    const UNIT: u32 = 10_000;
    const SHARED_LIMIT: u32 = 15 * UNIT;
    const PERSONAL_LIMIT: u32 = 3 * UNIT;
    const WEEK: &str = "本周的共享额度已用完，请等周额度恢复后再试。";
    const SHORT: &str = "大家的五小时共享额度已用完，请等额度恢复后再试。";
    const PERSONAL: &str = "你在各群共用的五小时个人额度已用完，请等额度恢复后再试。";
    const UNAVAILABLE: &str = "暂时无法确认可用额度，请稍后再试。";
    const SNAPSHOT_TIMEOUT: Duration = Duration::from_secs(8);

    // All QQ guest groups share one FIFO. Owners and other channels never wait
    // on this mutex. Keep the guard until the final account sample is recorded.
    static GUEST_TURNS: Mutex<()> = Mutex::const_new(());

    pub(crate) fn notice(text: &str) -> Option<&'static str> {
        [WEEK, SHORT, PERSONAL, UNAVAILABLE].into_iter().find(|s| *s == text)
    }

    fn unavailable() -> AgentError {
        AgentError::Failed(UNAVAILABLE.to_owned())
    }

    fn now() -> Result<u64, AgentError> {
        SystemTime::now().duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs()).map_err(|_| unavailable())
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

    #[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
    struct Sample {
        short: Window,
        week: Window,
    }

    impl Sample {
        fn parse(payload: &Value, at: u64) -> Option<Self> {
            let limits = payload.pointer("/rateLimitsByLimitId/codex")
                .or_else(|| payload.get("rateLimits"))?;
            if limits.get("limitId").and_then(Value::as_str)
                .is_some_and(|id| !id.eq_ignore_ascii_case("codex"))
            {
                return None;
            }
            let mut short = None;
            let mut week = None;
            for key in ["primary", "secondary"] {
                let window = limits.get(key)?;
                match window.get("windowDurationMins")?.as_u64()? {
                    300 => short = Window::parse(window, at),
                    10080 => week = Window::parse(window, at),
                    _ => return None,
                }
            }
            Some(Self { short: short?, week: week? })
        }
    }

    async fn read_sample(
        rpc: &mut StdioRpcProcess,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<(Sample, u64), AgentError> {
        let result = tokio::time::timeout(SNAPSHOT_TIMEOUT, async {
            let id = rpc.send_request("account/rateLimits/read", json!({})).await?;
            rpc.wait_for_response(
                id, Some(Instant::now() + SNAPSHOT_TIMEOUT), cancel_rx, None,
            ).await
        }).await;
        let payload = match result {
            Ok(Ok(value)) => value,
            Ok(Err(AgentError::Cancelled)) => return Err(AgentError::Cancelled),
            _ => return Err(unavailable()),
        };
        let at = now()?;
        Ok((Sample::parse(&payload, at).ok_or_else(unavailable)?, at))
    }

    #[derive(Debug, Default, Serialize, Deserialize)]
    struct Ledger {
        short: Window,
        week: Window,
        by_qq: BTreeMap<i64, u32>,
        pending: Option<(i64, Sample)>,
    }

    impl Ledger {
        fn check(&self, uid: i64, at: u64) -> Result<(), AgentError> {
            let message = if self.week.until > at && self.week.used >= SHARED_LIMIT {
                WEEK
            } else if self.short.until > at && self.short.used >= SHARED_LIMIT {
                SHORT
            } else if self.short.until > at
                && self.by_qq.get(&uid).copied().unwrap_or(0) >= PERSONAL_LIMIT
            {
                PERSONAL
            } else {
                return Ok(());
            };
            Err(AgentError::Failed(message.to_owned()))
        }

        // Only attribute changes while a metered request was pending. Account
        // consumption between guest calls is deliberately excluded.
        fn reconcile(&mut self, sample: Sample, at: u64) -> Result<(), AgentError> {
            let charge = match self.pending {
                Some((uid, previous)) => Some((
                    uid,
                    sample.short.delta(previous.short, at)?,
                    sample.week.delta(previous.week, at)?,
                )),
                None => None,
            };
            if self.short.until <= at {
                self.short = Window::default();
                self.by_qq.clear();
            }
            if self.week.until <= at {
                self.week = Window::default();
            }
            // A missing reset time is valid only for an unused provider window.
            // Never erase an existing live guest ledger on an empty snapshot.
            if sample.short.until > at {
                self.short.until = sample.short.until;
            }
            if sample.week.until > at {
                self.week.until = sample.week.until;
            }
            if let Some((uid, short, week)) = charge {
                self.short.used = self.short.used.saturating_add(short);
                self.week.used = self.week.used.saturating_add(week);
                if short > 0 {
                    let personal = self.by_qq.entry(uid).or_default();
                    *personal = personal.saturating_add(short);
                }
            }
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
            let stamp = SystemTime::now().duration_since(UNIX_EPOCH)
                .map_err(|_| unavailable())?.as_nanos();
            let temp = path.with_extension(format!("{}.{}.tmp", std::process::id(), stamp));
            let mut file = fs::OpenOptions::new().write(true).create_new(true)
                .open(&temp).map_err(|_| unavailable())?;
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
            ledger.check(uid, now()?)?;
            Ok(Self { _guard: guard, uid, path, ledger, started: false })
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
            self.ledger.pending = Some((self.uid, sample));
            self.ledger.save(&self.path)?;
            self.started = true;
            Ok(())
        }

        pub(super) fn updated(&mut self, payload: &Value) -> Result<(), AgentError> {
            let at = now()?;
            // Other products can produce notifications on the same connection.
            let Some(sample) = Sample::parse(payload, at) else { return Ok(()); };
            if self.ledger.pending == Some((self.uid, sample)) {
                return Ok(());
            }
            self.ledger.reconcile(sample, at)?;
            self.ledger.pending = Some((self.uid, sample));
            self.ledger.save(&self.path)?;
            self.ledger.check(self.uid, at)
        }

        pub(super) async fn finish(&mut self, rpc: &mut StdioRpcProcess) -> Result<(), AgentError> {
            if !self.started {
                return Ok(());
            }
            let (_tx, mut rx) = watch::channel(false);
            let (sample, at) = read_sample(rpc, &mut rx).await?;
            self.ledger.reconcile(sample, at)?;
            self.ledger.save(&self.path)?;
            self.started = false;
            Ok(())
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        fn sample(short: u32, week: u32, short_end: u64, week_end: u64) -> Sample {
            Sample {
                short: Window { until: short_end, used: short * UNIT },
                week: Window { until: week_end, used: week * UNIT },
            }
        }

        fn turn(book: &mut Ledger, uid: i64, before: Sample, after: Sample, at: u64) {
            book.reconcile(before, at).unwrap();
            book.check(uid, at).unwrap();
            book.pending = Some((uid, before));
            book.reconcile(after, at).unwrap();
        }

        #[test]
        fn cross_group_personal_limit_and_independent_reset() {
            let mut book = Ledger::default();
            turn(&mut book, 101, sample(40, 20, 500, 900), sample(42, 21, 500, 900), 100);
            // The same QQ account in another group retains its previous usage.
            turn(&mut book, 101, sample(47, 24, 500, 900), sample(48, 25, 500, 900), 110);
            assert_eq!(book.short.used, 3 * UNIT);
            assert_eq!(book.week.used, 2 * UNIT);
            assert_eq!(book.check(101, 120), Err(AgentError::Failed(PERSONAL.into())));
            assert!(book.check(102, 120).is_ok());
            book.reconcile(sample(0, 26, 1000, 900), 500).unwrap();
            assert!(book.check(101, 500).is_ok());
            assert!(book.by_qq.is_empty());
            assert_eq!(book.week.used, 2 * UNIT);
        }

        #[test]
        fn shared_short_limit_stops_every_guest_until_reset() {
            let mut book = Ledger::default();
            for n in 0..5u32 {
                turn(&mut book, i64::from(n) + 1,
                    sample(n * 3, n, 500, 900), sample(n * 3 + 3, n + 1, 500, 900), 100);
            }
            assert_eq!(book.check(99, 499), Err(AgentError::Failed(SHORT.into())));
            assert!(book.check(99, 500).is_ok());
            book.reconcile(sample(0, 5, 1000, 900), 500).unwrap();
            assert_eq!(book.short.used, 0);
            assert_eq!(book.week.used, 5 * UNIT);
        }

        #[test]
        fn weekly_limit_survives_short_resets_and_restart() {
            let mut book = Ledger::default();
            for n in 0..5u32 {
                let at = 100 + u64::from(n) * 100;
                turn(&mut book, 77, sample(0, n * 3, at + 100, 900),
                    sample(2, n * 3 + 3, at + 100, 900), at);
            }
            let data = serde_json::to_vec(&book).unwrap();
            let mut restored: Ledger = serde_json::from_slice(&data).unwrap();
            assert_eq!(restored.check(88, 700), Err(AgentError::Failed(WEEK.into())));
            restored.reconcile(sample(0, 0, 1200, 1800), 900).unwrap();
            assert!(restored.check(88, 900).is_ok());
            assert_eq!(restored.week.used, 0);
        }

        #[test]
        fn pending_turn_is_recovered_once_without_charging_idle_account_use() {
            let mut book = Ledger::default();
            let before = sample(20, 30, 500, 900);
            book.reconcile(before, 100).unwrap();
            book.pending = Some((42, before));
            let data = serde_json::to_vec(&book).unwrap();
            let mut book: Ledger = serde_json::from_slice(&data).unwrap();
            book.reconcile(sample(23, 32, 500, 900), 110).unwrap();
            book.reconcile(sample(38, 45, 500, 900), 120).unwrap();
            assert_eq!(book.short.used, 3 * UNIT);
            assert_eq!(book.week.used, 2 * UNIT);
            assert_eq!(book.by_qq.get(&42), Some(&(3 * UNIT)));
            assert!(book.pending.is_none());
        }

        #[test]
        fn window_parser_matches_duration_and_rejects_missing_or_stale_data() {
            let payload = json!({"rateLimits": {
                "primary": {"usedPercent": 30.25, "windowDurationMins": 10080, "resetsAt": 900},
                "secondary": {"usedPercent": 1.5, "windowDurationMins": 300, "resetsAt": 500}
            }});
            let parsed = Sample::parse(&payload, 100).unwrap();
            assert_eq!(parsed.short.used, 15_000);
            assert_eq!(parsed.week.used, 302_500);
            assert!(Sample::parse(&payload, 500).is_none());
            assert!(Sample::parse(&json!({}), 100).is_none());
            assert!(Sample::parse(&json!({"rateLimits": {"primary": null}}), 100).is_none());
        }

        #[test]
        fn incremental_samples_do_not_charge_twice_and_reset_independently() {
            let mut book = Ledger::default();
            let first = sample(30, 50, 500, 900);
            let second = sample(32, 51, 500, 900);
            book.reconcile(first, 100).unwrap();
            book.pending = Some((7, first));
            book.reconcile(second, 200).unwrap();
            book.pending = Some((7, second));
            book.reconcile(second, 300).unwrap();
            assert_eq!(book.short.used, 2 * UNIT);
            book.pending = Some((7, second));
            book.reconcile(sample(1, 52, 1000, 900), 501).unwrap();
            assert_eq!(book.short.used, UNIT);
            assert_eq!(book.week.used, 2 * UNIT);
            assert_eq!(book.by_qq.get(&7), Some(&UNIT));
        }
    }
}

#[cfg(test)]
mod tests;
