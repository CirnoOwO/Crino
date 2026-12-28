//! Claude ACP / Agent Client Protocol (ACP v1) runtime implementing `AgentRuntime`.
//!
//! Works with `@agentclientprotocol/claude-agent-acp`, `@zed-industries/claude-code-acp`,
//! and any standard ACP v1 agent binary communicating via newline-delimited JSON-RPC 2.0 on stdio:
//! - Handshake: `initialize` (`protocolVersion: 1`, `clientCapabilities: {}`)
//! - Session lifecycle: `session/load` (ignoring replayed history updates, with fallback to
//!   `session/new`) and `session/new`
//! - Mode & model selection: `session/set_mode`, `session/set_model` (with fallback to
//!   `session/set_config_option`)
//! - Turn execution: `session/prompt` with text + optional inline base64 `image` blocks,
//!   streaming `session/update` (`agent_message_chunk`, `tool_call`, `tool_call_update`)
//! - Cooperative permission gate: `session/request_permission` enforced by Cirno's `GuestPolicy`
//! - Cancellation: sends `session/cancel` notification before terminating the child process

mod approvals;

use crate::core::config::AppConfig;
use crate::runtime::common::media::inline_images;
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
use approvals::handle_acp_client_request;
use serde_json::{Value, json};
use std::collections::HashSet;
use std::path::Path;
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, watch};

const HANDSHAKE_TIMEOUT_SECS: u64 = 30;
const SETUP_TIMEOUT_SECS: u64 = 30;

#[derive(Debug, Default, Clone)]
struct AcpCapabilities {
    load_session: bool,
    prompt_image: bool,
}

#[derive(Debug, Default, Clone)]
struct AcpSessionInfo {
    session_id: String,
    available_modes: Vec<String>,
    available_models: Vec<(String, Option<String>)>,
    current_model: Option<String>,
    model_config_id: Option<String>,
}

#[derive(Clone)]
pub struct ClaudeAcpRunner {
    cfg: AppConfig,
}

impl ClaudeAcpRunner {
    pub fn new(cfg: AppConfig) -> Self {
        Self { cfg }
    }

    async fn initialize(
        rpc: &mut StdioRpcProcess,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<AcpCapabilities, AgentError> {
        let init_id = rpc
            .send_request(
                "initialize",
                json!({
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {
                        "name": "cirno",
                        "version": env!("CARGO_PKG_VERSION"),
                    }
                }),
            )
            .await?;

        let deadline = Some(Instant::now() + Duration::from_secs(HANDSHAKE_TIMEOUT_SECS));
        let res = rpc
            .wait_for_response(init_id, deadline, cancel_rx, None)
            .await?;
        Ok(parse_acp_capabilities(&res))
    }

    async fn run_turn(
        cfg: &AppConfig,
        input: TurnInput<'_>,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<AgentReply, AgentError> {
        if is_cancelled(cancel_rx) {
            return Err(AgentError::Cancelled);
        }
        let endpoint = &cfg.claude_acp;
        let opts = RpcTurn::new(
            cfg,
            input,
            cfg.runtime_model(RuntimeBackend::ClaudeAcp),
            endpoint.timeout_secs,
            endpoint.idle_timeout_secs,
        );
        let mut rpc = StdioRpcProcess::spawn(
            cfg,
            input.request(),
            opts.cwd,
            &endpoint.bin,
            &endpoint.args,
            "claude-acp",
        )?;

        let mode = match input {
            TurnInput::Router(_) => "default",
            TurnInput::Chat(req) if req.is_owner => endpoint.owner_mode.trim(),
            TurnInput::Chat(_) => endpoint.guest_mode.trim(),
        };
        let result = run_acp_turn(&mut rpc, opts, mode, cancel_rx).await;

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
impl AgentRuntime for ClaudeAcpRunner {
    fn backend_kind(&self) -> RuntimeBackend {
        RuntimeBackend::ClaudeAcp
    }

    fn list_models<'a>(&'a self, mut cancel_rx: watch::Receiver<bool>) -> AgentFuture<'a, String> {
        Box::pin(async move {
            if is_cancelled(&cancel_rx) {
                return Err(AgentError::Cancelled);
            }
            let cwd = &self.cfg.guest_cwd;

            let endpoint = &self.cfg.claude_acp;
            let mut rpc = StdioRpcProcess::spawn(
                &self.cfg,
                None,
                cwd,
                &endpoint.bin,
                &endpoint.args,
                "claude-acp",
            )?;
            let default_model = self.cfg.runtime_model(RuntimeBackend::ClaudeAcp);
            let result = async {
                let _caps = Self::initialize(&mut rpc, &mut cancel_rx).await?;
                let session = create_new_session(&mut rpc, cwd, &mut cancel_rx).await?;
                Ok::<String, AgentError>(format_acp_models(&session, default_model))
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

async fn run_acp_turn(
    rpc: &mut StdioRpcProcess,
    opts: RpcTurn<'_>,
    mode_id: &str,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<AgentReply, AgentError> {
    let caps = ClaudeAcpRunner::initialize(rpc, cancel_rx).await?;

    let (session, is_new_session) = match (opts.conversation_id, caps.load_session) {
        (Some(existing_id), true) => {
            let cwd_str = opts.cwd.to_string_lossy().into_owned();
            let req_id = rpc
                .send_request(
                    "session/load",
                    json!({
                        "sessionId": existing_id,
                        "cwd": cwd_str,
                        "mcpServers": [],
                    }),
                )
                .await?;
            let deadline = Some(Instant::now() + Duration::from_secs(SETUP_TIMEOUT_SECS));
            // Any `session/update` notifications during `session/load` are historical replay and
            // are intentionally ignored by `wait_for_response`.
            match rpc
                .wait_for_response(
                    req_id,
                    deadline,
                    cancel_rx,
                    Some((&opts.policy, handle_acp_client_request)),
                )
                .await
            {
                Ok(res) => {
                    let mut info = parse_acp_session_info(&res);
                    if info.session_id.is_empty() {
                        info.session_id = existing_id.to_string();
                    }
                    (info, false)
                }
                Err(AgentError::Cancelled) => return Err(AgentError::Cancelled),
                Err(AgentError::Failed(err)) => {
                    eprintln!(
                        "[claude-acp] session/load failed for {existing_id} ({err}); falling back to session/new"
                    );
                    let info = create_new_session(rpc, opts.cwd, cancel_rx).await?;
                    (info, true)
                }
            }
        }
        (Some(existing_id), false) => {
            eprintln!(
                "[claude-acp] agent does not advertise loadSession; starting new session instead of {existing_id}"
            );
            let info = create_new_session(rpc, opts.cwd, cancel_rx).await?;
            (info, true)
        }
        (None, _) => {
            let info = create_new_session(rpc, opts.cwd, cancel_rx).await?;
            (info, true)
        }
    };

    // Configure permission mode when requested & supported.

    if !mode_id.is_empty() {
        let mode_applicable = session.available_modes.is_empty()
            || session.available_modes.iter().any(|m| m == mode_id);
        if mode_applicable {
            let req_id = rpc
                .send_request(
                    "session/set_mode",
                    json!({
                        "sessionId": session.session_id,
                        "modeId": mode_id,
                    }),
                )
                .await?;
            let deadline = Some(Instant::now() + Duration::from_secs(SETUP_TIMEOUT_SECS));
            match rpc
                .wait_for_response(
                    req_id,
                    deadline,
                    cancel_rx,
                    Some((&opts.policy, handle_acp_client_request)),
                )
                .await
            {
                Ok(_) => {}
                Err(AgentError::Cancelled) => return Err(AgentError::Cancelled),
                Err(AgentError::Failed(err)) => {
                    eprintln!("[claude-acp] session/set_mode({mode_id}) ignored: {err}")
                }
            }
        }
    }

    // Configure model when requested.
    if let Some(model_id) = opts
        .model
        .filter(|id| Some(*id) != session.current_model.as_deref())
    {
        set_session_model(rpc, &session, model_id, &opts.policy, cancel_rx).await?;
    }

        let (mut effective_prompt, injected_soul_hash) = opts.prompt(is_new_session);
        crate::runtime::restore_qq(&mut effective_prompt,is_new_session);
    let mut prompt_blocks = vec![json!({
        "type": "text",
        "text": effective_prompt,
    })];

    if caps.prompt_image {
        for (mime, data) in inline_images(opts.media_dir) {
            let mut block = json!({"type":"image","mimeType":mime});
            block["data"] = Value::String(data);
            prompt_blocks.push(block);
        }
    }
    let mut params = json!({"sessionId":session.session_id});
    params["prompt"] = Value::Array(prompt_blocks);
    let prompt_req_id = rpc.send_request("session/prompt", params).await?;
    let overall_deadline = opts.overall_deadline();
    let mut state = AcpTurnState::default();
    let mut last_activity = Instant::now();

    loop {
        let step_deadline = opts.read_deadline(
            overall_deadline,
            last_activity,
            !state.active_tool_calls.is_empty(),
        );
        match rpc.next_message(step_deadline, cancel_rx).await {
            Ok(Some(msg)) => {
                last_activity = Instant::now();

                match rpc
                    .dispatch(
                        msg,
                        prompt_req_id,
                        Some((&opts.policy, handle_acp_client_request)),
                    )
                    .await?
                {
                    RpcEvent::Unrelated => continue,
                    RpcEvent::RequestHandled { denied } => state.text.had_denied_action |= denied,

                    RpcEvent::Response(result) => {
                        if result["stopReason"]
                            .as_str()
                            .is_some_and(|s| s.eq_ignore_ascii_case("cancelled"))
                        {
                            return if is_cancelled(cancel_rx) {
                                Err(AgentError::Cancelled)
                            } else {
                                Err(AgentError::Failed("Claude ACP 回合被中断".into()))
                            };
                        }
                        break;
                    }
                    RpcEvent::Notification { method, params } => {
                        if method == "session/update"
                            && params["sessionId"]
                                .as_str()
                                .is_none_or(|id| id == session.session_id)
                        {
                            state.ingest_session_update(&params, opts.stream_tx);
                        }
                    }
                }
            }
            Ok(None) => return Err(rpc.disconnected().await),
            Err(RpcReadError::Cancelled) => {
                let _ = rpc
                    .send_notification("session/cancel", json!({ "sessionId": session.session_id }))
                    .await;
                return Err(AgentError::Cancelled);
            }
            Err(RpcReadError::Timeout) => {
                let _ = rpc
                    .send_notification("session/cancel", json!({ "sessionId": session.session_id }))
                    .await;

                return Err(opts.timeout_error("Claude ACP", overall_deadline));
            }
            Err(RpcReadError::Io(e)) => {
                return Err(AgentError::Failed(format!("读取 claude-acp 输出失败: {e}")));
            }
        }
    }

    Ok(AgentReply {
        quota_notice: None,
        conversation_id: session.session_id,
        response: state.text.finish(),
        injected_soul_hash,
        injected_compaction_step: None,
    })
}

async fn create_new_session(
    rpc: &mut StdioRpcProcess,
    cwd: &Path,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<AcpSessionInfo, AgentError> {
    let cwd_str = cwd.to_string_lossy().into_owned();
    let req_id = rpc
        .send_request(
            "session/new",
            json!({
                "cwd": cwd_str,
                "mcpServers": [],
            }),
        )
        .await?;
    let deadline = Some(Instant::now() + Duration::from_secs(SETUP_TIMEOUT_SECS));
    let res = rpc
        .wait_for_response(req_id, deadline, cancel_rx, None)
        .await?;
    let info = parse_acp_session_info(&res);
    if info.session_id.is_empty() {
        return Err(AgentError::Failed(format!(
            "Claude ACP session/new 响应缺少 sessionId: {}",
            truncate_diag(&res.to_string(), 200)
        )));
    }
    Ok(info)
}

async fn set_session_model(
    rpc: &mut StdioRpcProcess,
    session: &AcpSessionInfo,
    model_id: &str,
    policy: &GuestPolicy,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<(), AgentError> {
    let req_id = rpc
        .send_request(
            "session/set_model",
            json!({
                "sessionId": session.session_id,
                "modelId": model_id,
            }),
        )
        .await?;
    let deadline = Some(Instant::now() + Duration::from_secs(SETUP_TIMEOUT_SECS));
    match rpc
        .wait_for_response(
            req_id,
            deadline,
            cancel_rx,
            Some((policy, handle_acp_client_request)),
        )
        .await
    {
        Ok(_) => Ok(()),
        Err(AgentError::Cancelled) => Err(AgentError::Cancelled),
        Err(AgentError::Failed(err)) => {
            // Fall back to ACP `session/set_config_option` if the agent uses configOptions for models.
            if let Some(ref config_id) = session.model_config_id {
                let cfg_req_id = rpc
                    .send_request(
                        "session/set_config_option",
                        json!({
                            "sessionId": session.session_id,
                            "configId": config_id,
                            "value": model_id,
                        }),
                    )
                    .await?;
                let deadline2 = Some(Instant::now() + Duration::from_secs(SETUP_TIMEOUT_SECS));
                match rpc
                    .wait_for_response(
                        cfg_req_id,
                        deadline2,
                        cancel_rx,
                        Some((policy, handle_acp_client_request)),
                    )
                    .await
                {
                    Ok(_) => {}
                    Err(AgentError::Cancelled) => return Err(AgentError::Cancelled),
                    Err(AgentError::Failed(err2)) => eprintln!(
                        "[claude-acp] model override ({model_id}) failed via set_model ({err}) and set_config_option ({err2})"
                    ),
                }
            } else {
                eprintln!("[claude-acp] session/set_model({model_id}) ignored: {err}");
            }
            Ok(())
        }
    }
}

fn parse_acp_capabilities(result: &Value) -> AcpCapabilities {
    let caps = result
        .get("agentCapabilities")
        .or_else(|| result.get("capabilities"))
        .unwrap_or(&Value::Null);
    let load_session = caps
        .get("loadSession")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let prompt_image = caps
        .get("promptCapabilities")
        .and_then(|p| p.get("image"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    AcpCapabilities {
        load_session,
        prompt_image,
    }
}

fn parse_acp_session_info(result: &Value) -> AcpSessionInfo {
    let session_id = result
        .get("sessionId")
        .and_then(Value::as_str)
        .map(str::trim)
        .unwrap_or("")
        .to_string();

    let mut available_modes = Vec::new();
    if let Some(modes) = result
        .get("modes")
        .and_then(|m| m.get("availableModes"))
        .and_then(Value::as_array)
    {
        for m in modes {
            if let Some(id) = m.get("id").and_then(Value::as_str) {
                available_modes.push(id.to_string());
            }
        }
    }

    let mut available_models: Vec<(String, Option<String>)> = Vec::new();
    let mut current_model: Option<String> = None;
    let mut model_config_id: Option<String> = None;

    if let Some(models_obj) = result.get("models") {
        current_model = models_obj
            .get("currentModelId")
            .and_then(Value::as_str)
            .map(ToString::to_string);
        if let Some(arr) = models_obj.get("availableModels").and_then(Value::as_array) {
            for m in arr {
                if let Some(id) = m
                    .get("modelId")
                    .or_else(|| m.get("id"))
                    .and_then(Value::as_str)
                {
                    let name = m
                        .get("name")
                        .and_then(Value::as_str)
                        .map(str::trim)
                        .filter(|s| !s.is_empty() && *s != id)
                        .map(ToString::to_string);
                    available_models.push((id.to_string(), name));
                }
            }
        }
    }

    if let Some(cfg_opts) = result.get("configOptions").and_then(Value::as_array) {
        for opt in cfg_opts {
            let id = opt.get("id").and_then(Value::as_str).unwrap_or("");
            let category = opt.get("category").and_then(Value::as_str).unwrap_or("");
            if id.eq_ignore_ascii_case("model") || category.eq_ignore_ascii_case("model") {
                model_config_id = Some(id.to_string());
                if current_model.is_none() {
                    current_model = opt
                        .get("currentValue")
                        .and_then(Value::as_str)
                        .map(ToString::to_string);
                }
                if available_models.is_empty()
                    && let Some(values) = opt.get("options").and_then(Value::as_array)
                {
                    for v in values {
                        if let Some(val_id) = v
                            .get("value")
                            .or_else(|| v.get("id"))
                            .and_then(Value::as_str)
                        {
                            let name = v
                                .get("name")
                                .and_then(Value::as_str)
                                .map(str::trim)
                                .filter(|s| !s.is_empty() && *s != val_id)
                                .map(ToString::to_string);
                            available_models.push((val_id.to_string(), name));
                        }
                    }
                }
            }
        }
    }

    AcpSessionInfo {
        session_id,
        available_modes,
        available_models,
        current_model,
        model_config_id,
    }
}

fn format_acp_models(session: &AcpSessionInfo, default_override: Option<&str>) -> String {
    let default_label = default_override
        .or(session.current_model.as_deref())
        .unwrap_or("（跟随 Claude ACP 默认）");

    if session.available_models.is_empty() {
        return format!("Claude ACP 当前默认模型：{default_label}");
    }

    let mut lines = Vec::new();
    for (id, name) in session.available_models.iter().take(40) {
        let mut line = format!("- {id}");
        if let Some(display) = name {
            line.push_str(&format!(" ({display})"));
        }
        if session.current_model.as_deref() == Some(id.as_str()) {
            line.push_str(" [current]");
        }
        lines.push(line);
    }

    format!(
        "Claude ACP 可用模型（默认：{default_label}）：\n{}",
        lines.join("\n")
    )
}

#[derive(Debug, Default)]
struct AcpTurnState {
    active_tool_calls: HashSet<String>,

    text: TurnText,
}

impl AcpTurnState {
    fn ingest_session_update(
        &mut self,
        params: &Value,
        stream_tx: Option<&mpsc::UnboundedSender<StreamChunk>>,
    ) {
        let Some(update) = params
            .get("update")
            .or_else(|| params.get("sessionUpdate").filter(|v| v.is_object()))
        else {
            return;
        };
        let kind = update
            .get("sessionUpdate")
            .or_else(|| update.get("type"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim();

        match kind {
            "agent_message_chunk" | "agent_output" => {
                let text = extract_acp_chunk_text(update);

                self.text.push(&text, stream_tx);
            }
            "tool_call" | "tool_call_update" => {
                let call_id = update
                    .get("toolCallId")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let status = update
                    .get("status")
                    .and_then(Value::as_str)
                    .unwrap_or("in_progress")
                    .trim()
                    .to_ascii_lowercase();
                let is_terminal = matches!(
                    status.as_str(),
                    "completed" | "failed" | "cancelled" | "canceled" | "error"
                );
                if !call_id.is_empty() {
                    if is_terminal {
                        self.active_tool_calls.remove(&call_id);
                    } else {
                        self.active_tool_calls.insert(call_id);
                    }
                }

                self.text.boundary(stream_tx);
            }
            _ => {}
        }
    }
}
fn extract_acp_chunk_text(update: &Value) -> String {
    if let Some(content) = update.get("content") {
        if let Some(obj) = content.as_object() {
            let ctype = obj.get("type").and_then(Value::as_str).unwrap_or("text");
            if ctype == "text"
                && let Some(t) = obj.get("text").and_then(Value::as_str)
            {
                return t.to_string();
            }
        } else if let Some(arr) = content.as_array() {
            let mut joined = String::new();
            for item in arr {
                let ctype = item.get("type").and_then(Value::as_str).unwrap_or("text");
                if ctype == "text"
                    && let Some(t) = item.get("text").and_then(Value::as_str)
                {
                    joined.push_str(t);
                }
            }
            if !joined.is_empty() {
                return joined;
            }
        }
    }
    update
        .get("text")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string()
}

#[cfg(test)]
mod tests;
