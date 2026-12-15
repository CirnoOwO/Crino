use crate::core::config::{is_valid_skill_name, AppConfig};
use crate::core::persona::{
    compose_prompt, latest_compaction_step_in_file, load_memory_block, load_text_file_cached,
};
use crate::runtime::router::transcript_path_for_conversation;
use crate::runtime::{
    AgentError, AgentReply, AgentRequest, AgentRuntime, AgyError, AgyReply, GuestScope,
    RuntimeBackend, RuntimeToolPaths, StreamChunk,
};
use serde::Deserialize;
use serde_json::Value;
use std::collections::HashSet;
use std::future::Future;
use std::io::{Read as _, Seek as _, SeekFrom};
use std::path::Path;
use std::pin::Pin;
use std::process::{ExitStatus, Output, Stdio};
use std::time::{Duration, Instant, SystemTime};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, BufReader as TokioBufReader};
use tokio::process::{Child, Command};
use tokio::sync::{mpsc, watch};
use tokio::time::MissedTickBehavior;

pub(crate) fn sanitize_cli_arg(s: &str) -> std::borrow::Cow<'_, str> {
    if s.as_bytes().contains(&0) {
        std::borrow::Cow::Owned(s.replace('\0', ""))
    } else {
        std::borrow::Cow::Borrowed(s)
    }
}

#[derive(Debug, Deserialize)]
struct AgyJsonResponse {
    conversation_id: Option<String>,
    status: Option<String>,
    response: Option<String>,
    error: Option<String>,
    #[serde(default)]
    denied_actions: Option<Vec<serde_json::Value>>,
}

fn resolve_success_response(response: Option<&str>, has_denied_actions: bool) -> String {
    if let Some(trimmed) = response.map(str::trim).filter(|s| !s.is_empty()) {
        return trimmed.to_string();
    }
    if has_denied_actions {
        "唔，这个操作超出了当前会话的权限范围，我这边没法执行哦".to_string()
    } else {
        "（空回复）".to_string()
    }
}

fn summarize_denied_actions(denied: &[serde_json::Value]) -> String {
    let mut parts = Vec::new();
    for item in denied.iter().take(4) {
        let label = item
            .get("tool")
            .or_else(|| item.get("action"))
            .or_else(|| item.get("command"))
            .or_else(|| item.get("name"))
            .and_then(|v| v.as_str())
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .unwrap_or_else(|| truncate_err(&item.to_string()));
        parts.push(label);
    }
    if parts.is_empty() {
        "未授权工具调用".to_string()
    } else {
        parts.join(", ")
    }
}

fn build_denied_recovery_prompt(denied: &[serde_json::Value]) -> String {
    let summary = summarize_denied_actions(denied);
    format!(
        "[工具权限反馈：上一轮尝试的操作（{summary}）被只读权限拦截了。请不要直接放弃，换其他允许的只读思路（例如 search_web、本轮已提供的白名单只读命令，或结合刚才已经查到的信息）继续完成对用户的回答；只有当用户本身确实在要求执行写操作或越权操作时，才用自然温和的口吻直接告诉对方当前没有对应权限。]"
    )
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct StreamIdleInfo {
    elapsed_secs: u64,
    conversation_id: Option<String>,
    user_input_persisted: bool,
    saw_any_work_step: bool,
}

#[derive(Debug)]
enum AskExecError {
    Cancelled,
    StreamIdleTimeout(StreamIdleInfo),
    Failed(String),
}

#[derive(Debug, Default)]
struct StreamWatchState {
    conversation_id: Option<String>,
    user_input_persisted: bool,
    saw_any_work_step: bool,
    active_non_llm_steps: HashSet<u64>,
    current_response_step: Option<u64>,
    emitted_any_text: bool,
    final_result: Option<AgyJsonResponse>,
}

impl StreamWatchState {
    #[allow(dead_code)]
    fn ingest_line(&mut self, line: &str) -> bool {
        self.ingest_line_with_stream(line, None)
    }

    fn ingest_line_with_stream(
        &mut self,
        line: &str,
        stream_tx: Option<&mpsc::UnboundedSender<StreamChunk>>,
    ) -> bool {
        let trimmed = line.trim();
        if !trimmed.starts_with('{') {
            return false;
        }
        let Ok(v) = serde_json::from_str::<Value>(trimmed) else {
            return false;
        };
        if let Some(cid) = v
            .get("conversation_id")
            .and_then(|x| x.as_str())
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            self.conversation_id = Some(cid.to_string());
        }

        match v.get("event").and_then(|e| e.as_str()) {
            Some("init") => true,
            Some("step_update") => {
                if let Some(su) = v.get("step_update") {
                    if let Some(cid) = su
                        .get("conversation_id")
                        .and_then(|x| x.as_str())
                        .map(str::trim)
                        .filter(|s| !s.is_empty())
                    {
                        self.conversation_id = Some(cid.to_string());
                    }
                    let step_index = su.get("step_index").and_then(|x| x.as_u64());
                    let state = su
                        .get("state")
                        .and_then(|x| x.as_str())
                        .unwrap_or("")
                        .trim()
                        .to_ascii_uppercase();
                    let step_type = su
                        .get("step_type")
                        .and_then(|x| x.as_str())
                        .unwrap_or("")
                        .trim()
                        .to_ascii_lowercase();

                    match step_type.as_str() {
                        "user_input" => {
                            if matches!(state.as_str(), "DONE" | "COMPLETED") {
                                self.user_input_persisted = true;
                            }
                        }
                        "system_message" => {}
                        "agent_response" => {
                            let delta = su
                                .get("text_delta")
                                .and_then(|x| x.as_str())
                                .filter(|s| !s.is_empty());
                            if let Some(chunk) = delta {
                                self.saw_any_work_step = true;
                                if let Some(tx) = stream_tx {
                                    if step_index.is_some()
                                        && self.current_response_step.is_some()
                                        && self.current_response_step != step_index
                                        && self.emitted_any_text
                                    {
                                        let _ = tx.send(StreamChunk::Reset);
                                        self.emitted_any_text = false;
                                    }
                                    if step_index.is_some() {
                                        self.current_response_step = step_index;
                                    }
                                    let _ = tx.send(StreamChunk::Delta(chunk.to_string()));
                                    self.emitted_any_text = true;
                                }
                            } else if matches!(state.as_str(), "DONE" | "COMPLETED") {
                                self.saw_any_work_step = true;
                            }
                        }
                        other if !other.is_empty() => {
                            // Tool calls, shell commands, subagents, workflows, compaction, etc.
                            self.saw_any_work_step = true;
                            if self.emitted_any_text {
                                if let Some(tx) = stream_tx {
                                    let _ = tx.send(StreamChunk::Reset);
                                }
                                self.emitted_any_text = false;
                                self.current_response_step = None;
                            }
                            if let Some(idx) = step_index {
                                if matches!(
                                    state.as_str(),
                                    "DONE"
                                        | "COMPLETED"
                                        | "ERROR"
                                        | "FAILED"
                                        | "CANCELLED"
                                        | "CANCELED"
                                        | "DENIED"
                                        | "SKIPPED"
                                ) {
                                    self.active_non_llm_steps.remove(&idx);
                                } else if matches!(
                                    state.as_str(),
                                    "ACTIVE" | "RUNNING" | "WAITING" | "PENDING" | "IN_PROGRESS"
                                ) {
                                    self.active_non_llm_steps.insert(idx);
                                }
                            }
                        }
                        _ => {}
                    }
                }
                true
            }
            Some("result") => {
                if let Some(res_val) = v.get("result") {
                    if let Ok(parsed) = serde_json::from_value::<AgyJsonResponse>(res_val.clone()) {
                        if let Some(ref cid) = parsed.conversation_id {
                            if !cid.trim().is_empty() {
                                self.conversation_id = Some(cid.trim().to_string());
                            }
                        }
                        self.final_result = Some(parsed);
                    }
                }
                true
            }
            Some(_) => true,
            None => {
                // Backwards-compatible fallback for plain `--output-format json`.
                if v.get("status").is_some() {
                    if let Ok(parsed) = serde_json::from_value::<AgyJsonResponse>(v) {
                        if let Some(ref cid) = parsed.conversation_id {
                            if !cid.trim().is_empty() {
                                self.conversation_id = Some(cid.trim().to_string());
                            }
                        }
                        self.final_result = Some(parsed);
                        return true;
                    }
                }
                false
            }
        }
    }

    fn is_paused_for_tool(&self) -> bool {
        !self.active_non_llm_steps.is_empty()
    }
}

fn is_heavy_reasoning_model(model: Option<&str>) -> bool {
    let Some(m) = model.map(str::trim).filter(|s| !s.is_empty()) else {
        return false;
    };
    let lower = m.to_ascii_lowercase();
    ["high", "xhigh", "max", "opus"]
        .iter()
        .any(|kw| lower.contains(kw))
}

fn compute_stream_idle_budget(base_secs: u64, model: Option<&str>, attempt: usize) -> u64 {
    if base_secs == 0 {
        return 0;
    }
    let first = if is_heavy_reasoning_model(model) {
        base_secs.max(120)
    } else {
        base_secs
    };
    match attempt {
        0 => first,
        1 => first.saturating_mul(2).max(120),
        // Final fallback attempt disables idle watchdog so genuinely long silent thinking can finish.
        _ => 0,
    }
}

const STREAM_IDLE_CONTINUATION_PROMPT: &str = "[系统提示：刚才上游流式连接空闲超时，系统已自动重连。上一条用户消息及已完成的步骤均已保留在当前对话中，请直接承接上下文继续完成回复，不要重复已执行的写操作或重新复述开场白。]";

fn plan_stream_idle_retry(
    info: &StreamIdleInfo,
    current_conv_id: Option<&str>,
    current_prompt: &str,
) -> (Option<String>, String, &'static str) {
    if !info.user_input_persisted {
        return (
            current_conv_id.map(str::to_string),
            current_prompt.to_string(),
            "before_user_input",
        );
    }
    if current_conv_id.is_none() && !info.saw_any_work_step {
        // Fresh conversation stalled before any work step completed: start cleanly without orphaned turn.
        return (None, current_prompt.to_string(), "fresh_new_conv");
    }
    if let Some(cid) = info
        .conversation_id
        .as_deref()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| current_conv_id.filter(|s| !s.trim().is_empty()))
    {
        return (
            Some(cid.to_string()),
            STREAM_IDLE_CONTINUATION_PROMPT.to_string(),
            "resume_continuation",
        );
    }
    (None, current_prompt.to_string(), "fallback_fresh")
}

fn file_activity_signature(path: &Path) -> Option<(u64, SystemTime)> {
    let meta = std::fs::metadata(path).ok()?;
    let mtime = meta.modified().ok()?;
    Some((meta.len(), mtime))
}

pub fn is_cancelled(rx: &watch::Receiver<bool>) -> bool {
    *rx.borrow()
}

pub async fn wait_cancelled(rx: &mut watch::Receiver<bool>) {
    if *rx.borrow() {
        return;
    }
    while rx.changed().await.is_ok() {
        if *rx.borrow() {
            return;
        }
    }
    std::future::pending::<()>().await;
}

async fn terminate_child(child: &mut Child, pid: Option<u32>) {
    #[cfg(unix)]
    if let Some(pid) = pid {
        let _ = Command::new("/bin/kill")
            .arg("-TERM")
            .arg(pid.to_string())
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .await;
        if tokio::time::timeout(Duration::from_secs(3), child.wait())
            .await
            .is_ok()
        {
            return;
        }
    }
    let _ = child.kill().await;
    let _ = child.wait().await;
}

async fn wait_child_status(child: &mut Child, timeout_secs: u64) -> Result<std::io::Result<ExitStatus>, ()> {
    if timeout_secs == 0 {
        Ok(child.wait().await)
    } else {
        tokio::time::timeout(Duration::from_secs(timeout_secs), child.wait())
            .await
            .map_err(|_| ())
    }
}

pub(crate) async fn run_command_cancellable(
    cmd: &mut Command,
    timeout_secs: u64,
    spawn_err_prefix: &str,
    timeout_msg: String,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<Output, AgyError> {
    if is_cancelled(cancel_rx) {
        return Err(AgyError::Cancelled);
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| AgyError::Failed(format!("{spawn_err_prefix}: {e}")))?;
    let pid = child.id();

    let stdout_pipe = child.stdout.take();
    let stderr_pipe = child.stderr.take();
    let stdout_task = tokio::spawn(async move {
        let mut buf = Vec::new();
        if let Some(mut out) = stdout_pipe {
            let _ = out.read_to_end(&mut buf).await;
        }
        buf
    });
    let stderr_task = tokio::spawn(async move {
        let mut buf = Vec::new();
        if let Some(mut err) = stderr_pipe {
            let _ = err.read_to_end(&mut buf).await;
        }
        buf
    });

    let status = tokio::select! {
        biased;
        _ = wait_cancelled(cancel_rx) => {
            terminate_child(&mut child, pid).await;
            stdout_task.abort();
            stderr_task.abort();
            return Err(AgyError::Cancelled);
        }
        res = wait_child_status(&mut child, timeout_secs) => {
            match res {
                Ok(Ok(status)) => status,
                Ok(Err(e)) => {
                    terminate_child(&mut child, pid).await;
                    stdout_task.abort();
                    stderr_task.abort();
                    return Err(AgyError::Failed(format!("{spawn_err_prefix}: {e}")));
                }
                Err(()) => {
                    terminate_child(&mut child, pid).await;
                    stdout_task.abort();
                    stderr_task.abort();
                    return Err(AgyError::Failed(timeout_msg));
                }
            }
        }
    };

    let stdout = stdout_task.await.unwrap_or_default();
    let stderr = stderr_task.await.unwrap_or_default();
    if is_cancelled(cancel_rx) {
        return Err(AgyError::Cancelled);
    }
    Ok(Output {
        status,
        stdout,
        stderr,
    })
}

pub struct AgyRunner {
    cfg: AppConfig,
}

impl AgyRunner {
    pub fn new(cfg: AppConfig) -> Self {
        if let Some(ref guest_home) = cfg.guest_home {
            let _ = ensure_guest_keychain_link(guest_home);
            let source_dir = cfg.guest_skills_source_dir();
            let staging_dir = cfg.guest_skills_staging_dir();
            let allowed = cfg.guest_allowed_skills();
            match sync_guest_skills_dir(&source_dir, &staging_dir, guest_home, &allowed) {
                Ok(synced) => {
                    eprintln!(
                        "[agy] synced guest skills ({}): {:?}",
                        synced.len(),
                        synced
                    );
                }
                Err(err) => {
                    eprintln!("[agy] guest skills sync failed: {err}");
                }
            }
        }
        Self { cfg }
    }

    fn apply_env(&self, cmd: &mut Command, is_owner: bool) {
        if !self.cfg.proxy_url.is_empty() {
            cmd.env("HTTP_PROXY", &self.cfg.proxy_url);
            cmd.env("HTTPS_PROXY", &self.cfg.proxy_url);
            cmd.env("NO_PROXY", "localhost,127.0.0.1,100.64.0.0/10,192.168.0.0/16");
        }
        if let Some(ref threshold) = self.cfg.auto_compact_override {
            if !threshold.trim().is_empty() {
                cmd.env("AGY_CLI_AUTO_COMPACT_OVERRIDE", threshold.trim());
            }
        }
        // Prevent agy from switching to file-based token storage if madoka was launched via SSH.
        cmd.env_remove("SSH_CONNECTION");
        cmd.env_remove("SSH_CLIENT");
        cmd.env_remove("SSH_TTY");
        cmd.env("MADOKA_STATE_DIR", &self.cfg.state_dir);
        cmd.env("MADOKA_SCRIPTS_DIR", &self.cfg.scripts_dir);
        cmd.env("MADOKA_OWNER_NAME", &self.cfg.owner_name);
        if !is_owner {
            if let Some(ref guest_home) = self.cfg.guest_home {
                let _ = ensure_guest_keychain_link(guest_home);
                cmd.env("HOME", guest_home);
            }
        }
    }

    pub async fn list_models(&self, mut cancel_rx: watch::Receiver<bool>) -> Result<String, AgyError> {
        let mut cmd = Command::new(&self.cfg.agy_bin);
        cmd.arg("models")
            .current_dir(&self.cfg.guest_cwd)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);
        self.apply_env(&mut cmd, true);

        let output = run_command_cancellable(
            &mut cmd,
            20,
            "启动 agy models 失败",
            "agy models 超时".to_string(),
            &mut cancel_rx,
        )
        .await?;

        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        if !output.status.success() {
            return Err(AgyError::Failed(format!("agy models 失败: {stderr}")));
        }
        Ok(if stdout.is_empty() { stderr } else { stdout })
    }

    #[allow(clippy::too_many_arguments)]
    pub async fn ask(
        &self,
        is_owner: bool,
        prompt: &str,
        conversation_id: Option<&str>,
        model: Option<&str>,
        last_soul_hash: Option<&str>,
        turns_since_soul: u64,
        last_compaction_step: Option<u64>,
        media_dir: Option<&Path>,
        guest_scope: Option<GuestScope>,
        repo_ids: &[&str],
        progress_file: Option<&Path>,
        stream_tx: Option<mpsc::UnboundedSender<StreamChunk>>,
        mut cancel_rx: watch::Receiver<bool>,
    ) -> Result<AgyReply, AgyError> {
        if is_cancelled(&cancel_rx) {
            return Err(AgyError::Cancelled);
        }

        let cwd: &Path = resolve_ask_cwd(is_owner, &self.cfg.owner_cwd, &self.cfg.guest_cwd);

        let effective_conv_id = match (is_owner, conversation_id, self.cfg.guest_home.as_deref()) {
            (false, Some(cid), Some(guest_home))
                if guest_conversation_has_ephemeral_workspace(guest_home, cid) =>
            {
                eprintln!(
                    "[agy] guest conversation {cid} is bound to an ephemeral turn media dir; starting fresh session"
                );
                None
            }
            _ => conversation_id,
        };

        let is_new_session = effective_conv_id.is_none();
        let pre_compaction_step = effective_conv_id.and_then(|cid| {
            latest_compaction_step(cid, is_owner, self.cfg.guest_home.as_deref())
        });
        let compacted = match (pre_compaction_step, last_compaction_step) {
            (Some(cur), Some(prev)) => cur > prev,
            (Some(_), None) => true,
            _ => false,
        };
        let soul_text = self
            .cfg
            .soul_path
            .as_deref()
            .and_then(load_text_file_cached);
        let soul_light_text = self
            .cfg
            .soul_light_path
            .as_deref()
            .and_then(load_text_file_cached);
        let memory_text = load_memory_block(self.cfg.memory_dir.as_deref(), is_owner);
        let (effective_prompt, injected_soul_hash) = compose_prompt(
            prompt,
            soul_text.as_deref(),
            soul_light_text.as_deref(),
            memory_text.as_deref(),
            is_new_session,
            compacted,
            last_soul_hash,
            turns_since_soul,
            self.cfg.soul_refresh_turns,
        );
        let injected_compaction_step = if injected_soul_hash.is_some() {
            eprintln!(
                "[soul] full injection (new={} compacted={} pre_cp={:?} last_cp={:?} turns_since={})",
                is_new_session,
                compacted,
                pre_compaction_step,
                last_compaction_step,
                turns_since_soul
            );
            Some(pre_compaction_step.unwrap_or(0))
        } else {
            None
        };

        let mut current_conv_id = effective_conv_id.map(str::to_string);
        let mut current_prompt = effective_prompt;
        let mut net_recovered_once = false;
        let mut parsed_opt: Option<AgyJsonResponse> = None;

        for attempt in 0..=2usize {
            let idle_budget =
                compute_stream_idle_budget(self.cfg.stream_idle_timeout_secs, model, attempt);
            let mut cmd = self.build_ask_command(
                is_owner,
                cwd,
                &current_prompt,
                current_conv_id.as_deref(),
                model,
                media_dir,
                guest_scope,
                repo_ids,
                progress_file,
            );

            match self
                .execute_ask_command_streaming(
                    &mut cmd,
                    idle_budget,
                    progress_file,
                    stream_tx.as_ref(),
                    &mut cancel_rx,
                )
                .await
            {
                Ok(p) => {
                    parsed_opt = Some(p);
                    break;
                }
                Err(AskExecError::Cancelled) => return Err(AgyError::Cancelled),
                Err(AskExecError::StreamIdleTimeout(info)) => {
                    if attempt < 2 && !is_cancelled(&cancel_rx) {
                        if let Some(ref tx) = stream_tx {
                            let _ = tx.send(StreamChunk::Reset);
                        }
                        eprintln!(
                            "[stream-watchdog] attempt={} idle {}s > {}s (conv={:?} user_input_persisted={} saw_work={}) -> recovering & retrying",
                            attempt + 1,
                            info.elapsed_secs,
                            idle_budget,
                            info.conversation_id.as_deref().or(current_conv_id.as_deref()),
                            info.user_input_persisted,
                            info.saw_any_work_step
                        );
                        let _ = self
                            .try_network_recovery("stream idle watchdog timeout", &mut cancel_rx)
                            .await?;
                        let (next_conv_id, next_prompt, mode_label) = plan_stream_idle_retry(
                            &info,
                            current_conv_id.as_deref(),
                            &current_prompt,
                        );
                        let next_budget = compute_stream_idle_budget(
                            self.cfg.stream_idle_timeout_secs,
                            model,
                            attempt + 1,
                        );
                        eprintln!(
                            "[stream-watchdog] retrying attempt={} idle_budget={}s mode={} conv={:?}",
                            attempt + 2,
                            next_budget,
                            mode_label,
                            next_conv_id.as_deref()
                        );
                        current_conv_id = next_conv_id;
                        current_prompt = next_prompt;
                        continue;
                    }
                    return Err(AgyError::Failed(format!(
                        "Antigravity 流式响应空闲超时（>{}s）",
                        info.elapsed_secs
                    )));
                }
                Err(AskExecError::Failed(err_msg)) => {
                    if !net_recovered_once
                        && is_recoverable_network_error(&err_msg)
                        && !is_cancelled(&cancel_rx)
                    {
                        net_recovered_once = true;
                        if let Some(ref tx) = stream_tx {
                            let _ = tx.send(StreamChunk::Reset);
                        }
                        eprintln!("[net-recover] caught recoverable agy error: {err_msg}");
                        if self.try_network_recovery(&err_msg, &mut cancel_rx).await? {
                            continue;
                        }
                    }
                    return Err(AgyError::Failed(err_msg));
                }
            }
        }
        let parsed = parsed_opt.ok_or_else(|| {
            AgyError::Failed("Antigravity 多次重试后仍未返回有效结果".to_string())
        })?;
        let conv_id = parsed.conversation_id.clone().unwrap_or_default();
        let denied = parsed.denied_actions.as_deref().unwrap_or(&[]);
        let has_denied = !denied.is_empty();
        let trimmed_resp = parsed
            .response
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty());

        if has_denied {
            eprintln!(
                "[agy-denied] is_owner={is_owner} conv_id={conv_id} has_resp={} denied={}",
                trimmed_resp.is_some(),
                summarize_denied_actions(denied)
            );
        }

        // Defense-in-depth fallback: if a guest turn still hits a hard permission wall and exits
        // with an empty response (e.g. hook missed or timed out), feed the denial back into the
        // same conversation once so the agent can pivot to allowed read-only tools or decline in character.
        if !is_owner && trimmed_resp.is_none() && has_denied && !conv_id.is_empty() {
            if let Some(ref tx) = stream_tx {
                let _ = tx.send(StreamChunk::Reset);
            }
            let recovery_prompt = build_denied_recovery_prompt(denied);
            let mut retry_cmd = self.build_ask_command(
                false,
                cwd,
                &recovery_prompt,
                Some(conv_id.as_str()),
                model,
                media_dir,
                guest_scope,
                repo_ids,
                None,
            );
            let denied_idle_budget =
                compute_stream_idle_budget(self.cfg.stream_idle_timeout_secs, model, 0);
            if let Ok(retry_parsed) = self
                .execute_ask_command_streaming(
                    &mut retry_cmd,
                    denied_idle_budget,
                    None,
                    stream_tx.as_ref(),
                    &mut cancel_rx,
                )
                .await
            {
                let retry_conv_id = retry_parsed
                    .conversation_id
                    .filter(|s| !s.is_empty())
                    .unwrap_or(conv_id);
                let retry_has_denied = retry_parsed
                    .denied_actions
                    .as_deref()
                    .is_some_and(|v| !v.is_empty());
                let retry_refined = extract_final_turn_response(
                    &retry_conv_id,
                    false,
                    self.cfg.guest_home.as_deref(),
                );
                let retry_raw = retry_refined.as_deref().or(retry_parsed.response.as_deref());
                return Ok(AgyReply {
                    conversation_id: retry_conv_id,
                    response: resolve_success_response(
                        retry_raw,
                        retry_has_denied || has_denied,
                    ),
                    injected_soul_hash,
                    injected_compaction_step,
                });
            }
        }

        let refined = extract_final_turn_response(
            &conv_id,
            is_owner,
            self.cfg.guest_home.as_deref(),
        );
        if let (Some(clean), Some(raw)) = (refined.as_deref(), trimmed_resp) {
            if clean != raw {
                eprintln!(
                    "[agy] refined multi-step response via transcript for conv={} (raw_len={} -> clean_len={})",
                    conv_id,
                    raw.len(),
                    clean.len()
                );
            }
        }
        let chosen_raw = refined.as_deref().or(parsed.response.as_deref());
        Ok(AgyReply {
            conversation_id: conv_id,
            response: resolve_success_response(chosen_raw, has_denied),
            injected_soul_hash,
            injected_compaction_step,
        })
    }

    #[allow(clippy::too_many_arguments)]
    fn build_ask_command(
        &self,
        is_owner: bool,
        cwd: &Path,
        effective_prompt: &str,
        conversation_id: Option<&str>,
        model: Option<&str>,
        media_dir: Option<&Path>,
        guest_scope: Option<GuestScope>,
        repo_ids: &[&str],
        progress_file: Option<&Path>,
    ) -> Command {
        let mut cmd = Command::new(&self.cfg.agy_bin);
        cmd.arg("-p")
            .arg(sanitize_cli_arg(effective_prompt).as_ref())
            .arg("--output-format")
            .arg("stream-json")
            .current_dir(cwd)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        if is_owner {
            match self.cfg.owner_mode.as_str() {
                "" => {}
                "bypass" | "dangerously-skip-permissions" => {
                    cmd.arg("--dangerously-skip-permissions");
                }
                mode => {
                    cmd.arg("--mode").arg(sanitize_cli_arg(mode).as_ref());
                }
            }
        } else {
            cmd.arg("--disable-slash-commands");
            let mut tools = self.cfg.runtime_tool_paths();
            let staging_dir = self.cfg.guest_skills_staging_dir();
            let synced_skills = if let Some(ref guest_home) = self.cfg.guest_home {
                let source_dir = self.cfg.guest_skills_source_dir();
                let allowed = self.cfg.guest_allowed_skills();
                match sync_guest_skills_dir(&source_dir, &staging_dir, guest_home, &allowed) {
                    Ok(s) => s,
                    Err(err) => {
                        eprintln!("[agy] guest skills sync failed before turn: {err}");
                        Vec::new()
                    }
                }
            } else {
                Vec::new()
            };
            if !synced_skills.is_empty() {
                tools.guest_skills_dir = Some(staging_dir.clone());
                cmd.env("MADOKA_GUEST_SKILLS_DIR", &staging_dir);
            } else {
                cmd.env_remove("MADOKA_GUEST_SKILLS_DIR");
            }
            cmd.env("MADOKA_HTMLSCOPE_BIN", &tools.htmlscope_bin);
            cmd.env("MADOKA_XHSSCOPE_BIN", &tools.xhsscope_bin);
            cmd.env("MADOKA_LINUXDOSCOPE_BIN", &tools.linuxdoscope_bin);
            cmd.env(
                "MADOKA_GUEST_IMAGE_COOLDOWN_SECS",
                self.cfg.guest_image_gen_cooldown_secs().to_string(),
            );
            cmd.env(
                "MADOKA_GUEST_IMAGE_RATE_FILE",
                self.cfg.guest_image_rate_limit_path(),
            );
            let turn_start_secs = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(0);
            cmd.env("MADOKA_GUEST_TURN_START", turn_start_secs.to_string());
            if let Some(guest_brain) = self.cfg.guest_brain_dir() {
                cmd.env("MADOKA_GUEST_BRAIN_DIR", guest_brain);
            } else {
                cmd.env_remove("MADOKA_GUEST_BRAIN_DIR");
            }
            if let Some(dir) = media_dir {
                cmd.arg("--settings")
                    .arg(build_guest_scoped_settings(dir, guest_scope, repo_ids, &tools));
                cmd.env("MADOKA_GUEST_MEDIA_DIR", dir);
            } else if let Some(ref skills_dir) = tools.guest_skills_dir {
                cmd.arg("--settings")
                    .arg(build_guest_skills_only_settings(skills_dir));
            } else if let Some(ref guest_home) = self.cfg.guest_home {
                let settings_path = guest_home.join(".gemini/antigravity-cli/settings.json");
                cmd.arg("--settings").arg(settings_path);
            }
            if let Some(scope) = guest_scope {
                cmd.env("MADOKA_GUEST_SCOPE", scope.as_arg());
            } else {
                cmd.env_remove("MADOKA_GUEST_SCOPE");
            }
            if !repo_ids.is_empty() {
                cmd.env("MADOKA_GUEST_REPOS", repo_ids.join(","));
            } else {
                cmd.env_remove("MADOKA_GUEST_REPOS");
            }
        }
        if let Some(cid) = conversation_id {
            cmd.arg("--conversation").arg(sanitize_cli_arg(cid).as_ref());
        }
        if let Some(m) = model {
            cmd.arg("--model").arg(sanitize_cli_arg(m).as_ref());
        }
        self.apply_env(&mut cmd, is_owner);
        if is_owner {
            if let Some(pf) = progress_file {
                cmd.env("MADOKA_PROGRESS_FILE", pf);
            }
        }
        cmd
    }

    async fn try_network_recovery(
        &self,
        reason: &str,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<bool, AgyError> {
        let recover_bin = self.cfg.agy_net_recover_bin();
        if !recover_bin.exists() {
            return Ok(false);
        }
        let mut cmd = Command::new(&recover_bin);
        let safe_reason = truncate_err(reason);
        cmd.arg("--reason")
            .arg(sanitize_cli_arg(&safe_reason).as_ref())
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);
        match run_command_cancellable(
            &mut cmd,
            120,
            "启动网络自愈脚本失败",
            "网络自愈脚本超时".to_string(),
            cancel_rx,
        )
        .await
        {
            Ok(out) => {
                let stdout = String::from_utf8_lossy(&out.stdout);
                let stderr = String::from_utf8_lossy(&out.stderr);
                eprintln!(
                    "[net-recover] exit={:?} stdout={} stderr={}",
                    out.status.code(),
                    stdout.trim(),
                    stderr.trim()
                );
                Ok(out.status.success())
            }
            Err(AgyError::Cancelled) => Err(AgyError::Cancelled),
            Err(AgyError::Failed(e)) => {
                eprintln!("[net-recover] error: {e}");
                Ok(false)
            }
        }
    }

    async fn execute_ask_command_streaming(
        &self,
        cmd: &mut Command,
        idle_timeout_secs: u64,
        progress_file: Option<&Path>,
        stream_tx: Option<&mpsc::UnboundedSender<StreamChunk>>,
        cancel_rx: &mut watch::Receiver<bool>,
    ) -> Result<AgyJsonResponse, AskExecError> {
        run_ask_command_streaming(
            cmd,
            self.cfg.timeout_secs,
            idle_timeout_secs,
            progress_file,
            stream_tx,
            cancel_rx,
        )
        .await
    }
}

impl AgentRuntime for AgyRunner {
    fn backend_kind(&self) -> RuntimeBackend {
        RuntimeBackend::AgyAcp
    }

    fn list_models<'a>(
        &'a self,
        cancel_rx: watch::Receiver<bool>,
    ) -> Pin<Box<dyn Future<Output = Result<String, AgentError>> + Send + 'a>> {
        Box::pin(async move { self.list_models(cancel_rx).await })
    }

    fn ask<'a>(
        &'a self,
        req: AgentRequest<'a>,
        cancel_rx: watch::Receiver<bool>,
    ) -> Pin<Box<dyn Future<Output = Result<AgentReply, AgentError>> + Send + 'a>> {
        Box::pin(async move {
            self.ask(
                req.is_owner,
                req.prompt,
                req.conversation_id,
                req.model,
                req.last_soul_hash,
                req.turns_since_soul,
                req.last_compaction_step,
                req.media_dir,
                req.guest_scope,
                req.repo_ids,
                req.progress_file,
                req.stream_tx,
                cancel_rx,
            )
            .await
        })
    }
}

async fn run_ask_command_streaming(
    cmd: &mut Command,
    overall_timeout_secs: u64,
    idle_timeout_secs: u64,
    progress_file: Option<&Path>,
    stream_tx: Option<&mpsc::UnboundedSender<StreamChunk>>,
    cancel_rx: &mut watch::Receiver<bool>,
) -> Result<AgyJsonResponse, AskExecError> {
        if is_cancelled(cancel_rx) {
            return Err(AskExecError::Cancelled);
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| AskExecError::Failed(format!("调用 agy 失败: {e}")))?;
        let pid = child.id();

        let stdout_pipe = child
            .stdout
            .take()
            .ok_or_else(|| AskExecError::Failed("无法获取 agy stdout 管道".to_string()))?;
        let stderr_pipe = child.stderr.take();
        let stderr_task = tokio::spawn(async move {
            let mut buf = Vec::new();
            if let Some(mut err) = stderr_pipe {
                let _ = err.read_to_end(&mut buf).await;
            }
            buf
        });

        let mut stdout_lines = TokioBufReader::new(stdout_pipe).lines();
        let mut watch_state = StreamWatchState::default();
        let mut raw_stdout_tail = String::new();
        let mut last_activity = Instant::now();
        let mut last_progress_sig = progress_file.and_then(file_activity_signature);
        let overall_deadline = if overall_timeout_secs > 0 {
            Some(Instant::now() + Duration::from_secs(overall_timeout_secs))
        } else {
            None
        };
        let mut tick = tokio::time::interval(Duration::from_secs(2));
        tick.set_missed_tick_behavior(MissedTickBehavior::Delay);

        loop {
            tokio::select! {
                biased;
                _ = wait_cancelled(cancel_rx) => {
                    terminate_child(&mut child, pid).await;
                    stderr_task.abort();
                    return Err(AskExecError::Cancelled);
                }
                line_res = stdout_lines.next_line() => {
                    match line_res {
                        Ok(Some(line)) => {
                            if !line.trim().is_empty() {
                                if raw_stdout_tail.len() > 8192 {
                                    raw_stdout_tail.clear();
                                }
                                raw_stdout_tail.push_str(&line);
                                raw_stdout_tail.push('\n');
                            }
                            if watch_state.ingest_line_with_stream(&line, stream_tx) {
                                last_activity = Instant::now();
                            }
                        }
                        Ok(None) => break,
                        Err(_) => break,
                    }
                }
                _ = tick.tick() => {
                    if let Some(deadline) = overall_deadline {
                        if Instant::now() >= deadline {
                            terminate_child(&mut child, pid).await;
                            stderr_task.abort();
                            return Err(AskExecError::Failed(format!(
                                "Antigravity 响应超时（>{}s）",
                                overall_timeout_secs
                            )));
                        }
                    }
                    if idle_timeout_secs > 0 && watch_state.final_result.is_none() {
                        if watch_state.is_paused_for_tool() {
                            // Active tool / subagent / compaction step: keep watchdog paused & fresh.
                            last_activity = Instant::now();
                        } else {
                            if let Some(pf) = progress_file {
                                let sig = file_activity_signature(pf);
                                if sig.is_some() && sig != last_progress_sig {
                                    last_progress_sig = sig;
                                    last_activity = Instant::now();
                                }
                            }
                            let elapsed = last_activity.elapsed().as_secs();
                            if elapsed >= idle_timeout_secs {
                                terminate_child(&mut child, pid).await;
                                stderr_task.abort();
                                return Err(AskExecError::StreamIdleTimeout(StreamIdleInfo {
                                    elapsed_secs: elapsed,
                                    conversation_id: watch_state.conversation_id.clone(),
                                    user_input_persisted: watch_state.user_input_persisted,
                                    saw_any_work_step: watch_state.saw_any_work_step,
                                }));
                            }
                        }
                    }
                }
            }
        }

        let remaining_wait = if let Some(deadline) = overall_deadline {
            let now = Instant::now();
            if now >= deadline {
                1
            } else {
                (deadline - now).as_secs().max(1)
            }
        } else if watch_state.final_result.is_some() {
            15
        } else {
            0
        };

        let status = tokio::select! {
            biased;
            _ = wait_cancelled(cancel_rx) => {
                terminate_child(&mut child, pid).await;
                stderr_task.abort();
                return Err(AskExecError::Cancelled);
            }
            res = wait_child_status(&mut child, remaining_wait) => {
                match res {
                    Ok(Ok(status)) => status,
                    Ok(Err(e)) => {
                        terminate_child(&mut child, pid).await;
                        stderr_task.abort();
                        return Err(AskExecError::Failed(format!("调用 agy 失败: {e}")));
                    }
                    Err(()) => {
                        terminate_child(&mut child, pid).await;
                        stderr_task.abort();
                        if let Some(parsed) = watch_state.final_result {
                            return validate_parsed_response(parsed);
                        }
                        return Err(AskExecError::Failed(format!(
                            "Antigravity 响应超时（>{}s）",
                            overall_timeout_secs
                        )));
                    }
                }
            }
        };

        let stderr_bytes = stderr_task.await.unwrap_or_default();
        if is_cancelled(cancel_rx) {
            return Err(AskExecError::Cancelled);
        }

        let parsed = match watch_state.final_result {
            Some(p) => p,
            None => {
                let stderr = String::from_utf8_lossy(&stderr_bytes);
                return Err(AskExecError::Failed(format!(
                    "agy 未返回 JSON（code={:?}）: {}",
                    status.code(),
                    truncate_err(if stderr.trim().is_empty() {
                        &raw_stdout_tail
                    } else {
                        &stderr
                    })
                )));
            }
        };

        validate_parsed_response(parsed)
    }

fn validate_parsed_response(parsed: AgyJsonResponse) -> Result<AgyJsonResponse, AskExecError> {
    if parsed.status.as_deref() != Some("SUCCESS") {
        let err_msg = parsed
            .error
            .or(parsed.response)
            .unwrap_or_else(|| "未知错误".to_string());
        return Err(AskExecError::Failed(format!(
            "agy 执行失败: {}",
            truncate_err(&err_msg)
        )));
    }
    Ok(parsed)
}

pub fn is_recoverable_network_error(err: &str) -> bool {
    let lower = err.to_ascii_lowercase();
    const MARKERS: &[&str] = &[
        "eligibility check failed",
        "network issue connecting",
        "loadcodeassist",
        ": eof",
        "unexpected eof",
        "connection reset",
        "connection refused",
        "broken pipe",
        "tls",
        "ssl",
        "proxyconnect",
        "dial tcp",
        "i/o timeout",
        "timed out",
        "stream idle timeout",
        "空闲超时",
        "响应超时",
        "502 bad gateway",
        "503 service unavailable",
        "504 gateway timeout",
        "user location is not supported",
        "code 400",
    ];
    MARKERS.iter().any(|m| lower.contains(m))
}

fn escape_regex_literal(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        if matches!(ch, '.' | '^' | '$' | '|' | '?' | '*' | '+' | '(' | ')' | '[' | ']' | '{' | '}' | '\\') {
            out.push('\\');
        }
        out.push(ch);
    }
    out
}

/// Always anchor guest sessions to the persistent read-only `guest_cwd` rather than a
/// per-turn ephemeral `media_dir` (which is deleted after the first turn finishes, causing
/// subsequent resumed turns to fail every `run_command` with "no such directory").
/// Access to the current turn's `media_dir` is granted via `--settings` `read_file(...)`
/// rules and `MADOKA_GUEST_MEDIA_DIR`.
pub(crate) fn resolve_ask_cwd<'a>(
    is_owner: bool,
    owner_cwd: &'a Path,
    guest_cwd: &'a Path,
) -> &'a Path {
    if is_owner {
        owner_cwd
    } else {
        guest_cwd
    }
}

pub(crate) fn guest_conversation_has_ephemeral_workspace(
    guest_home: &Path,
    conv_id: &str,
) -> bool {
    let cid = conv_id.trim();
    if cid.is_empty()
        || !cid
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return false;
    }
    let db_path = guest_home.join(".gemini/antigravity-cli/conversation_summaries.db");
    if !db_path.is_file() {
        return false;
    }
    let query = format!(
        "SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = '{cid}' LIMIT 1;"
    );
    // Note: conversation_summaries.db uses SQLite WAL mode. Passing `-readonly` fails with
    // SQLITE_CANTOPEN (14) when no `-shm` file currently exists. Use `PRAGMA query_only = ON`
    // instead so SQLite can open WAL databases cleanly while remaining strictly read-only.
    let Ok(output) = std::process::Command::new("/usr/bin/sqlite3")
        .arg("-cmd")
        .arg(".timeout 3000")
        .arg("-cmd")
        .arg("PRAGMA query_only = ON;")
        .arg(&db_path)
        .arg(&query)
        .stdin(Stdio::null())
        .output()
    else {
        return false;
    };
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        eprintln!(
            "[agy] sqlite3 workspace check failed for {cid} (code={:?}): {}",
            output.status.code(),
            stderr.trim()
        );
        return false;
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    stdout.contains("/madoka-media/turn-")
}

#[cfg(test)]
pub fn build_guest_media_settings(media_dir: &Path, tools: &RuntimeToolPaths) -> String {
    build_guest_scoped_settings(media_dir, None, &[], tools)
}

fn push_read_file_dir_rules(allow: &mut Vec<serde_json::Value>, dir: &Path) {
    let dir_str = dir.to_string_lossy();
    if dir_str.is_empty() {
        return;
    }
    let mut push_unique = |entry: String| {
        if !allow.iter().any(|v| v.as_str() == Some(entry.as_str())) {
            allow.push(serde_json::Value::String(entry));
        }
    };
    push_unique(format!("read_file({dir_str})"));
    if dir_str.starts_with("/tmp/") || dir_str == "/tmp" {
        push_unique(format!("read_file(/private{dir_str})"));
    }
    if let Ok(canon) = std::fs::canonicalize(dir) {
        let c_str = canon.to_string_lossy();
        push_unique(format!("read_file({c_str})"));
    }
}

pub fn build_guest_skills_only_settings(skills_dir: &Path) -> String {
    let mut allow = vec![serde_json::Value::String("read_url(*)".to_string())];
    push_read_file_dir_rules(&mut allow, skills_dir);
    let deny = vec![
        "write_file(*)",
        "edit_file(*)",
        "command(*)",
        "execute_url(*)",
        "download_url(*)",
        "mcp(*)",
        "read_file(/Users)",
        "read_file(/etc)",
        "read_file(/private/etc)",
        "read_file(/var)",
        "read_file(/private/var)",
        "read_file(/Volumes)",
        "read_file(/opt)",
        "read_file(/Library)",
        "read_file(/System)",
    ];
    serde_json::json!({
        "agentMode": "",
        "toolPermission": "request-review",
        "permissions": {
            "allow": allow,
            "deny": deny
        }
    })
    .to_string()
}

pub fn build_guest_scoped_settings(
    media_dir: &Path,
    scope: Option<GuestScope>,
    repo_ids: &[&str],
    tools: &RuntimeToolPaths,
) -> String {
    let dir_str = media_dir.to_string_lossy();
    let mut allow = vec![serde_json::Value::String("read_url(*)".to_string())];
    push_read_file_dir_rules(&mut allow, media_dir);
    if let Some(ref skills_dir) = tools.guest_skills_dir {
        push_read_file_dir_rules(&mut allow, skills_dir);
    }

    let mut deny: Vec<&str> = Vec::new();
    let mut has_allowed_commands = false;
    let mut has_scoped_html_work = false;
    if let Some(s) = scope {
        let qqscope_str = tools.qqscope_bin.to_string_lossy();
        let bin_re = escape_regex_literal(&qqscope_str);
        let dir_re = escape_regex_literal(&dir_str);
        let scope_arg = s.as_arg();
        let cmd_rule = format!(
            "command(regex:^{bin_re} --scope {scope_arg} --media-dir {dir_re} (history|search|msg|members|essence|files|file-get|forward|download|react|escalate)( [^\\r\\n;|&`$><\\\\()]*)?$)"
        );
        allow.push(serde_json::Value::String(cmd_rule));

        let webscope_str = tools.webscope_bin.to_string_lossy();
        let web_bin_re = escape_regex_literal(&webscope_str);
        let web_rule = format!(
            "command(regex:^{web_bin_re} (fetch|head)( [^\\r\\n;|&`$><\\\\()]*)?$)"
        );
        allow.push(serde_json::Value::String(web_rule));

        let biliscope_str = tools.biliscope_bin.to_string_lossy();
        let bili_bin_re = escape_regex_literal(&biliscope_str);
        let bili_rule = format!(
            "command(regex:^{bili_bin_re} --media-dir {dir_re} (video|frames|audio|search|user|user-videos|hot|rank)( [^\\r\\n;|&`$><\\\\()]*)?$)"
        );
        allow.push(serde_json::Value::String(bili_rule));

        let htmlscope_str = tools.htmlscope_bin.to_string_lossy();
        let html_bin_re = escape_regex_literal(&htmlscope_str);
        let html_rule = format!(
            "command(regex:^{html_bin_re} --media-dir {dir_re} render( [^\\r\\n;|&`$><\\\\()]*)?$)"
        );
        allow.push(serde_json::Value::String(html_rule));

        let xhsscope_str = tools.xhsscope_bin.to_string_lossy();
        let xhs_bin_re = escape_regex_literal(&xhsscope_str);
        let xhs_rule = format!(
            "command(regex:^{xhs_bin_re} --media-dir {dir_re} (info|download)( [^\\r\\n;|&`$><\\\\()]*)?$)"
        );
        allow.push(serde_json::Value::String(xhs_rule));

        let linuxdoscope_str = tools.linuxdoscope_bin.to_string_lossy();
        let linuxdo_bin_re = escape_regex_literal(&linuxdoscope_str);
        let linuxdo_rule = format!(
            "command(regex:^{linuxdo_bin_re} feed (top|latest|develop|resource|gossip|general|welfare)( [^\\r\\n;|&`$><\\\\()]*)?$)"
        );
        allow.push(serde_json::Value::String(linuxdo_rule));

        let work_dir = media_dir.join("work");
        let work_str = work_dir.to_string_lossy();
        allow.push(serde_json::Value::String(format!("write_file({work_str})")));
        allow.push(serde_json::Value::String(format!("edit_file({work_str})")));
        if work_str.starts_with("/tmp/") {
            allow.push(serde_json::Value::String(format!("write_file(/private{work_str})")));
            allow.push(serde_json::Value::String(format!("edit_file(/private{work_str})")));
        }
        if let Ok(canon_work) = std::fs::canonicalize(&work_dir) {
            let cw_str = canon_work.to_string_lossy();
            let w_entry = format!("write_file({cw_str})");
            if !allow.iter().any(|v| v.as_str() == Some(w_entry.as_str())) {
                allow.push(serde_json::Value::String(w_entry));
            }
            let e_entry = format!("edit_file({cw_str})");
            if !allow.iter().any(|v| v.as_str() == Some(e_entry.as_str())) {
                allow.push(serde_json::Value::String(e_entry));
            }
        }
        has_allowed_commands = true;
        has_scoped_html_work = true;
    }
    if !has_scoped_html_work {
        deny.push("write_file(*)");
        deny.push("edit_file(*)");
    } else {
        deny.extend([
            "write_file(/Users)",
            "write_file(/etc)",
            "write_file(/private/etc)",
            "write_file(/var)",
            "write_file(/private/var)",
            "write_file(/Volumes)",
            "write_file(/opt)",
            "write_file(/Library)",
            "write_file(/System)",
            "edit_file(/Users)",
            "edit_file(/etc)",
            "edit_file(/private/etc)",
            "edit_file(/var)",
            "edit_file(/private/var)",
            "edit_file(/Volumes)",
            "edit_file(/opt)",
            "edit_file(/Library)",
            "edit_file(/System)",
        ]);
    }
    for repo_id in repo_ids {
        let reposcope_str = tools.reposcope_bin.to_string_lossy();
        let repo_bin_re = escape_regex_literal(&reposcope_str);
        let repo_id_re = escape_regex_literal(repo_id);
        let cmd_rule = format!(
            "command(regex:^{repo_bin_re} --repo {repo_id_re} (find|search|read|tree|log|status)( [^\\r\\n;|&`$><\\\\()]*)?$)"
        );
        allow.push(serde_json::Value::String(cmd_rule));
        has_allowed_commands = true;
    }
    if !has_allowed_commands {
        deny.push("command(*)");
    }
    deny.extend([
        "execute_url(*)",
        "download_url(*)",
        "mcp(*)",
        "read_file(/Users)",
        "read_file(/etc)",
        "read_file(/private/etc)",
        "read_file(/var)",
        "read_file(/private/var)",
        "read_file(/Volumes)",
        "read_file(/opt)",
        "read_file(/Library)",
        "read_file(/System)",
    ]);

    let settings = serde_json::json!({
        "agentMode": "",
        "toolPermission": "request-review",
        "permissions": {
            "allow": allow,
            "deny": deny
        }
    });
    settings.to_string()
}

#[cfg(target_os = "macos")]
fn ensure_guest_keychain_link(guest_home: &Path) -> std::io::Result<()> {
    let Some(real_home) = std::env::var_os("HOME").filter(|v| !v.is_empty()) else {
        return Ok(());
    };
    ensure_guest_keychain_link_from(Path::new(&real_home), guest_home)
}

#[cfg(not(target_os = "macos"))]
fn ensure_guest_keychain_link(_guest_home: &Path) -> std::io::Result<()> {
    Ok(())
}

#[cfg(unix)]
fn ensure_guest_keychain_link_from(real_home: &Path, guest_home: &Path) -> std::io::Result<()> {
    if real_home == guest_home {
        return Ok(());
    }
    let src = real_home.join("Library").join("Keychains");
    if !src.exists() {
        return Ok(());
    }
    let lib_dir = guest_home.join("Library");
    let dst = lib_dir.join("Keychains");

    if let Ok(meta) = std::fs::symlink_metadata(&dst) {
        if meta.file_type().is_symlink() {
            if dst.exists() {
                return Ok(());
            }
            std::fs::remove_file(&dst)?;
        } else {
            return Ok(());
        }
    }

    std::fs::create_dir_all(&lib_dir)?;
    std::os::unix::fs::symlink(&src, &dst)
}

const MAX_GUEST_SKILL_FILE_BYTES: u64 = 512 * 1024;

fn guest_skills_sync_lock() -> &'static std::sync::Mutex<()> {
    static LOCK: std::sync::OnceLock<std::sync::Mutex<()>> = std::sync::OnceLock::new();
    LOCK.get_or_init(|| std::sync::Mutex::new(()))
}

fn write_file_atomic_if_changed(dst: &Path, bytes: &[u8], read_only: bool) -> std::io::Result<()> {
    if let Ok(existing) = std::fs::read(dst) {
        if existing == bytes {
            return Ok(());
        }
    }
    let parent = dst.parent().ok_or_else(|| {
        std::io::Error::new(std::io::ErrorKind::InvalidInput, "destination has no parent")
    })?;
    std::fs::create_dir_all(parent)?;
    let file_name = dst
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("tmp");
    let nanos = SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp_path = parent.join(format!(".{file_name}.tmp.{}.{nanos}", std::process::id()));
    std::fs::write(&tmp_path, bytes)?;
    #[cfg(unix)]
    if read_only {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&tmp_path, std::fs::Permissions::from_mode(0o444));
    }
    #[cfg(not(unix))]
    let _ = read_only;
    if let Err(err) = std::fs::rename(&tmp_path, dst) {
        let _ = std::fs::remove_file(&tmp_path);
        return Err(err);
    }
    Ok(())
}

fn read_safe_skill_file(skill_root_canon: &Path, candidate: &Path) -> Option<Vec<u8>> {
    let meta = std::fs::metadata(candidate).ok()?;
    if !meta.is_file() || meta.len() > MAX_GUEST_SKILL_FILE_BYTES {
        return None;
    }
    let canon = std::fs::canonicalize(candidate).ok()?;
    if !canon.starts_with(skill_root_canon) {
        return None;
    }
    std::fs::read(&canon).ok()
}

/// Safely materialize whitelisted guest skills into `staging_dir` (outside `/Users`)
/// and write `<guest_home>/.gemini/config/skills.json` with `include_only`.
///
/// Security invariants:
/// - Only skills listed in `allowed_skills` with valid `[A-Za-z0-9][A-Za-z0-9_-]*` names are synced.
/// - Prefers `GUEST_SKILL.md` over `SKILL.md` so guest instructions never leak host paths/credentials.
/// - Copies only `SKILL.md` and optional non-hidden `.md`/`.txt` regular files inside `references/`.
/// - Never copies `.env`, `scripts/`, hidden files, or symlinks escaping the skill directory.
/// - Removes stale skill directories whenever removed from the whitelist (hot-reload safe).
pub fn sync_guest_skills_dir(
    source_dir: &Path,
    staging_dir: &Path,
    guest_home: &Path,
    allowed_skills: &[String],
) -> std::io::Result<Vec<String>> {
    let _guard = guest_skills_sync_lock()
        .lock()
        .unwrap_or_else(|e| e.into_inner());

    std::fs::create_dir_all(staging_dir)?;

    let mut seen = HashSet::new();
    let mut synced = Vec::new();

    for raw_name in allowed_skills {
        let name = raw_name.trim();
        if !is_valid_skill_name(name) || !seen.insert(name.to_string()) {
            continue;
        }
        let skill_src = source_dir.join(name);
        if !skill_src.is_dir() {
            continue;
        }
        let Ok(skill_src_canon) = std::fs::canonicalize(&skill_src) else {
            continue;
        };

        let guest_md = skill_src_canon.join("GUEST_SKILL.md");
        let default_md = skill_src_canon.join("SKILL.md");
        let skill_bytes = read_safe_skill_file(&skill_src_canon, &guest_md)
            .or_else(|| read_safe_skill_file(&skill_src_canon, &default_md));
        let Some(skill_bytes) = skill_bytes else {
            continue;
        };

        let dst_skill_dir = staging_dir.join(name);
        std::fs::create_dir_all(&dst_skill_dir)?;
        write_file_atomic_if_changed(&dst_skill_dir.join("SKILL.md"), &skill_bytes, true)?;

        // Sync optional safe references/*.md|*.txt files (non-hidden regular files only).
        let src_refs = skill_src_canon.join("references");
        let dst_refs = dst_skill_dir.join("references");
        let mut active_ref_names = HashSet::new();
        if src_refs.is_dir() {
            if let Ok(entries) = std::fs::read_dir(&src_refs) {
                for entry in entries.flatten() {
                    let fname_os = entry.file_name();
                    let Some(fname) = fname_os.to_str() else {
                        continue;
                    };
                    if fname.starts_with('.') {
                        continue;
                    }
                    let path = entry.path();
                    let lower = fname.to_ascii_lowercase();
                    if !(lower.ends_with(".md") || lower.ends_with(".txt")) {
                        continue;
                    }
                    let Ok(sym_meta) = std::fs::symlink_metadata(&path) else {
                        continue;
                    };
                    if sym_meta.file_type().is_symlink() || !sym_meta.is_file() {
                        continue;
                    }
                    let Some(ref_bytes) = read_safe_skill_file(&skill_src_canon, &path) else {
                        continue;
                    };
                    std::fs::create_dir_all(&dst_refs)?;
                    write_file_atomic_if_changed(&dst_refs.join(fname), &ref_bytes, true)?;
                    active_ref_names.insert(fname.to_string());
                }
            }
        }
        if dst_refs.exists() {
            if active_ref_names.is_empty() {
                let _ = std::fs::remove_dir_all(&dst_refs);
            } else if let Ok(entries) = std::fs::read_dir(&dst_refs) {
                for entry in entries.flatten() {
                    let fname = entry.file_name();
                    let keep = fname
                        .to_str()
                        .is_some_and(|s| active_ref_names.contains(s));
                    if !keep {
                        let p = entry.path();
                        if p.is_dir() {
                            let _ = std::fs::remove_dir_all(&p);
                        } else {
                            let _ = std::fs::remove_file(&p);
                        }
                    }
                }
            }
        }

        // Remove any unexpected files/dirs inside dst_skill_dir.
        if let Ok(entries) = std::fs::read_dir(&dst_skill_dir) {
            for entry in entries.flatten() {
                let fname = entry.file_name();
                let keep = fname
                    .to_str()
                    .is_some_and(|s| s == "SKILL.md" || (s == "references" && !active_ref_names.is_empty()));
                if !keep {
                    let p = entry.path();
                    if p.is_dir() {
                        let _ = std::fs::remove_dir_all(&p);
                    } else {
                        let _ = std::fs::remove_file(&p);
                    }
                }
            }
        }

        synced.push(name.to_string());
    }

    // Remove stale skill entries from staging_dir that are no longer whitelisted.
    let active_set: HashSet<&str> = synced.iter().map(String::as_str).collect();
    if let Ok(entries) = std::fs::read_dir(staging_dir) {
        for entry in entries.flatten() {
            let fname = entry.file_name();
            let keep = fname
                .to_str()
                .is_some_and(|s| active_set.contains(s));
            if !keep {
                let p = entry.path();
                if p.is_dir() {
                    let _ = std::fs::remove_dir_all(&p);
                } else {
                    let _ = std::fs::remove_file(&p);
                }
            }
        }
    }

    // Write <guest_home>/.gemini/config/skills.json cleanly.
    let config_dir = guest_home.join(".gemini").join("config");
    std::fs::create_dir_all(&config_dir)?;
    let skills_json_path = config_dir.join("skills.json");
    let manifest = if synced.is_empty() {
        serde_json::json!({ "entries": [] })
    } else {
        serde_json::json!({
            "entries": [
                {
                    "path": staging_dir.to_string_lossy(),
                    "include_only": synced
                }
            ]
        })
    };
    let mut rendered = serde_json::to_string_pretty(&manifest).unwrap_or_else(|_| "{\"entries\":[]}".to_string());
    rendered.push('\n');
    write_file_atomic_if_changed(&skills_json_path, rendered.as_bytes(), false)?;

    Ok(synced)
}

fn latest_compaction_step(
    conversation_id: &str,
    is_owner: bool,
    guest_home: Option<&Path>,
) -> Option<u64> {
    let path = transcript_path_for_conversation(conversation_id, is_owner, guest_home)?;
    latest_compaction_step_in_file(&path)
}

fn truncate_err(s: &str) -> String {
    let trimmed = s.trim();
    let mut out: String = trimmed.chars().take(400).collect();
    if trimmed.chars().count() > 400 {
        out.push_str("...");
    }
    out
}

fn is_pure_noreply_text(text: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return false;
    }
    let lower = trimmed.to_ascii_lowercase();
    if lower == "[[noreply]]" {
        return true;
    }
    if lower.contains("[[noreply]]") {
        let stripped = lower.replace("[[noreply]]", "");
        return stripped
            .chars()
            .all(|c| c.is_whitespace() || matches!(c, '。' | '.' | '!' | '！' | '`' | '"' | '\''));
    }
    false
}

fn read_file_tail_utf8(path: &Path, max_bytes: u64) -> Option<(String, bool)> {
    let mut file = std::fs::File::open(path).ok()?;
    let len = file.metadata().ok()?.len();
    let truncated = len > max_bytes;
    let start = len.saturating_sub(max_bytes);
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut buf = Vec::with_capacity((len - start) as usize);
    file.read_to_end(&mut buf).ok()?;
    let text = String::from_utf8_lossy(&buf).into_owned();
    Some((text, truncated))
}

/// Extract only the true user-facing final assistant response after the last `USER_INPUT`
/// in `transcript_full.jsonl`:
/// - Drops intermediate `PLANNER_RESPONSE` narration emitted alongside `tool_calls`.
/// - Drops intermediate reactive-wait `PLANNER_RESPONSE` yields emitted before background
///   `SYSTEM_MESSAGE` wakeups or subsequent tool executions (`GENERIC` / `tool_calls`).
/// - Preserves the final real reply if a late post-reply `SYSTEM_MESSAGE` produces `[[noreply]]`.
/// - Preserves pure `[[noreply]]` when the turn intentionally stayed silent.
pub fn extract_final_turn_response_from_transcript_text(raw: &str) -> Option<String> {
    let mut parsed_lines: Vec<Value> = Vec::new();
    for line in raw.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || !trimmed.starts_with('{') {
            continue;
        }
        if let Ok(obj) = serde_json::from_str::<Value>(trimmed) {
            parsed_lines.push(obj);
        }
    }

    let last_user_idx = parsed_lines
        .iter()
        .rposition(|obj| obj.get("type").and_then(Value::as_str) == Some("USER_INPUT"))?;

    let mut last_real_text: Option<String> = None;
    let mut saw_noreply = false;

    for obj in &parsed_lines[last_user_idx + 1..] {
        let typ = obj.get("type").and_then(Value::as_str).unwrap_or("");
        if typ == "GENERIC" {
            // Tool execution happened after any prior yield text; clear obsolete wait narration.
            last_real_text = None;
            saw_noreply = false;
            continue;
        }
        if typ != "PLANNER_RESPONSE" {
            continue;
        }
        let has_tool_calls = obj
            .get("tool_calls")
            .and_then(Value::as_array)
            .is_some_and(|arr| !arr.is_empty());
        if has_tool_calls {
            // Agent resumed calling tools; any prior yield narration is obsolete.
            last_real_text = None;
            saw_noreply = false;
            continue;
        }
        let text = obj
            .get("content")
            .and_then(Value::as_str)
            .or_else(|| obj.get("response").and_then(Value::as_str))
            .map(str::trim)
            .unwrap_or("");
        if text.is_empty() {
            continue;
        }
        if is_pure_noreply_text(text) {
            saw_noreply = true;
        } else {
            // Keep only the latest non-tool reply (overwriting earlier wait yields).
            last_real_text = Some(text.to_string());
            saw_noreply = false;
        }
    }

    if let Some(reply) = last_real_text {
        Some(reply)
    } else if saw_noreply {
        Some("[[noreply]]".to_string())
    } else {
        None
    }
}

fn extract_final_turn_response(
    conversation_id: &str,
    is_owner: bool,
    guest_home: Option<&Path>,
) -> Option<String> {
    let base_path = transcript_path_for_conversation(conversation_id, is_owner, guest_home)?;
    let full_path = base_path.with_file_name("transcript_full.jsonl");
    let target = if full_path.is_file() {
        full_path
    } else if base_path.is_file() {
        base_path
    } else {
        return None;
    };

    for window in [512 * 1024u64, 2 * 1024 * 1024u64, 8 * 1024 * 1024u64] {
        let (tail, truncated) = read_file_tail_utf8(&target, window)?;
        let slice = if truncated {
            match tail.find('\n') {
                Some(idx) => &tail[idx + 1..],
                None => continue,
            }
        } else {
            tail.as_str()
        };
        if let Some(clean) = extract_final_turn_response_from_transcript_text(slice) {
            return Some(clean);
        }
        if !truncated {
            break;
        }
    }
    None
}

pub fn split_chunks(text: &str, max_chars: usize) -> Vec<String> {
    if text.chars().count() <= max_chars {
        return vec![text.to_string()];
    }
    let mut chunks = Vec::new();
    let mut current = String::new();
    let mut count = 0usize;

    for line in text.split_inclusive('\n') {
        let line_len = line.chars().count();
        if count > 0 && count + line_len > max_chars {
            chunks.push(current.trim_end_matches('\n').to_string());
            current = String::new();
            count = 0;
        }
        if line_len > max_chars {
            for ch in line.chars() {
                current.push(ch);
                count += 1;
                if count >= max_chars {
                    chunks.push(current);
                    current = String::new();
                    count = 0;
                }
            }
        } else {
            current.push_str(line);
            count += line_len;
        }
    }
    if !current.trim().is_empty() {
        chunks.push(current.trim_end_matches('\n').to_string());
    }
    chunks
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_chunks_handles_utf8_safely() {
        let text = "第一行内容\n第二行内容很长很长\n第三行内容";
        let parts = split_chunks(text, 10);
        assert!(parts.len() >= 2);
        let rejoined = parts.join("\n");
        assert!(rejoined.contains("第一行内容"));
        assert!(rejoined.contains("第三行内容"));
    }

    fn test_tools() -> RuntimeToolPaths {
        RuntimeToolPaths {
            qqscope_bin: std::path::PathBuf::from("/opt/madoka/scripts/channels/qq/qqscope"),
            reposcope_bin: std::path::PathBuf::from("/opt/madoka/scripts/core/reposcope"),
            webscope_bin: std::path::PathBuf::from("/opt/madoka/scripts/core/webscope"),
            biliscope_bin: std::path::PathBuf::from("/opt/madoka/scripts/core/biliscope"),
            htmlscope_bin: std::path::PathBuf::from("/opt/madoka/scripts/core/htmlscope"),
            xhsscope_bin: std::path::PathBuf::from("/opt/madoka/scripts/core/xhsscope"),
            linuxdoscope_bin: std::path::PathBuf::from("/opt/madoka/scripts/core/linuxdoscope"),
            guest_skills_dir: None,
            net_recover_bin: std::path::PathBuf::from("/opt/madoka/scripts/runtime/agy-net-recover.py"),
        }
    }

    #[cfg(unix)]
    #[test]
    fn ensure_guest_keychain_link_creates_and_repairs_symlink() {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root = std::env::temp_dir().join(format!("madoka-keychain-test-{nanos}"));
        let real_home = root.join("real_home");
        let guest_home = root.join("guest_home");
        let real_keychains = real_home.join("Library").join("Keychains");
        std::fs::create_dir_all(&real_keychains).unwrap();
        std::fs::create_dir_all(&guest_home).unwrap();

        ensure_guest_keychain_link_from(&real_home, &guest_home).unwrap();
        let dst = guest_home.join("Library").join("Keychains");
        assert!(std::fs::symlink_metadata(&dst).unwrap().file_type().is_symlink());
        assert_eq!(std::fs::read_link(&dst).unwrap(), real_keychains);

        // Broken symlink gets repaired.
        std::fs::remove_file(&dst).unwrap();
        std::os::unix::fs::symlink(root.join("missing"), &dst).unwrap();
        ensure_guest_keychain_link_from(&real_home, &guest_home).unwrap();
        assert_eq!(std::fs::read_link(&dst).unwrap(), real_keychains);

        let _ = std::fs::remove_dir_all(&root);
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn run_command_cancellable_terminates_running_child() {
        let (tx, mut rx) = watch::channel(false);
        let mut cmd = Command::new("/bin/sleep");
        cmd.arg("30")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        let started = std::time::Instant::now();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(80)).await;
            let _ = tx.send(true);
        });

        let res = run_command_cancellable(
            &mut cmd,
            0,
            "sleep failed",
            "timeout".to_string(),
            &mut rx,
        )
        .await;
        assert_eq!(res.unwrap_err(), AgyError::Cancelled);
        assert!(started.elapsed() < Duration::from_secs(2));
    }

    #[test]
    fn guest_media_settings_allow_only_turn_dir_without_glob_and_deny_host() {
        let tools = test_tools();
        let json_str = build_guest_media_settings(Path::new("/tmp/madoka-media/turn-123"), &tools);
        let v: serde_json::Value = serde_json::from_str(&json_str).unwrap();
        assert_eq!(v["toolPermission"], "request-review");
        assert_eq!(v["agentMode"], "");
        let allow: Vec<&str> = v["permissions"]["allow"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|x| x.as_str())
            .collect();
        assert!(allow.contains(&"read_url(*)"));
        assert!(allow.contains(&"read_file(/tmp/madoka-media/turn-123)"));
        assert!(allow.contains(&"read_file(/private/tmp/madoka-media/turn-123)"));
        assert!(!allow.iter().any(|s| s.ends_with("/*)")));

        let deny: Vec<&str> = v["permissions"]["deny"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|x| x.as_str())
            .collect();
        assert!(deny.contains(&"command(*)"));
        assert!(deny.contains(&"write_file(*)"));
        assert!(deny.contains(&"read_file(/Users)"));
    }

    #[test]
    fn guest_scoped_settings_lock_command_regex_to_scope_and_dir() {
        let tools = test_tools();
        let json_str = build_guest_scoped_settings(
            Path::new("/tmp/madoka-media/turn-99"),
            Some(GuestScope::Group(100001)),
            &[],
            &tools,
        );
        let v: serde_json::Value = serde_json::from_str(&json_str).unwrap();
        assert_eq!(v["toolPermission"], "request-review");
        let allow: Vec<&str> = v["permissions"]["allow"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|x| x.as_str())
            .collect();
        let expected_rule = "command(regex:^/opt/madoka/scripts/channels/qq/qqscope --scope group:100001 --media-dir /tmp/madoka-media/turn-99 (history|search|msg|members|essence|files|file-get|forward|download|react|escalate)( [^\\r\\n;|&`$><\\\\()]*)?$)";
        assert!(allow.contains(&expected_rule), "allow rules were: {allow:?}");
        let expected_web_rule = "command(regex:^/opt/madoka/scripts/core/webscope (fetch|head)( [^\\r\\n;|&`$><\\\\()]*)?$)";
        assert!(allow.contains(&expected_web_rule), "allow rules were: {allow:?}");
        let expected_bili_rule = "command(regex:^/opt/madoka/scripts/core/biliscope --media-dir /tmp/madoka-media/turn-99 (video|frames|audio|search|user|user-videos|hot|rank)( [^\\r\\n;|&`$><\\\\()]*)?$)";
        assert!(allow.contains(&expected_bili_rule), "allow rules were: {allow:?}");
        let expected_html_rule = "command(regex:^/opt/madoka/scripts/core/htmlscope --media-dir /tmp/madoka-media/turn-99 render( [^\\r\\n;|&`$><\\\\()]*)?$)";
        assert!(allow.contains(&expected_html_rule), "allow rules were: {allow:?}");
        let expected_xhs_rule = "command(regex:^/opt/madoka/scripts/core/xhsscope --media-dir /tmp/madoka-media/turn-99 (info|download)( [^\\r\\n;|&`$><\\\\()]*)?$)";
        assert!(allow.contains(&expected_xhs_rule), "allow rules were: {allow:?}");
        let expected_linuxdo_rule = "command(regex:^/opt/madoka/scripts/core/linuxdoscope feed (top|latest|develop|resource|gossip|general|welfare)( [^\\r\\n;|&`$><\\\\()]*)?$)";
        assert!(allow.contains(&expected_linuxdo_rule), "allow rules were: {allow:?}");
        assert!(allow.contains(&"read_file(/tmp/madoka-media/turn-99)"));
        assert!(allow.contains(&"write_file(/tmp/madoka-media/turn-99/work)"));
        assert!(allow.contains(&"edit_file(/tmp/madoka-media/turn-99/work)"));
        assert!(!allow.iter().any(|s| s.contains("reposcope")));

        let deny: Vec<&str> = v["permissions"]["deny"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|x| x.as_str())
            .collect();
        assert!(!deny.contains(&"command(*)"));
        assert!(!deny.contains(&"write_file(*)"));
        assert!(deny.contains(&"write_file(/Users)"));
        assert!(deny.contains(&"edit_file(/Users)"));
        assert!(deny.contains(&"mcp(*)"));
        assert!(deny.contains(&"execute_url(*)"));
        assert!(deny.contains(&"download_url(*)"));
        assert!(deny.contains(&"read_file(/Users)"));
    }

    #[test]
    fn guest_scoped_settings_include_reposcope_only_for_granted_repos() {
        let tools = test_tools();
        let json_str = build_guest_scoped_settings(
            Path::new("/tmp/madoka-media/turn-100"),
            Some(GuestScope::Group(100002)),
            &["sample-docs"],
            &tools,
        );
        let v: serde_json::Value = serde_json::from_str(&json_str).unwrap();
        let allow: Vec<&str> = v["permissions"]["allow"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|x| x.as_str())
            .collect();
        let expected_repo_rule = "command(regex:^/opt/madoka/scripts/core/reposcope --repo sample-docs (find|search|read|tree|log|status)( [^\\r\\n;|&`$><\\\\()]*)?$)";
        assert!(
            allow.contains(&expected_repo_rule),
            "allow rules were: {allow:?}"
        );
        let deny: Vec<&str> = v["permissions"]["deny"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|x| x.as_str())
            .collect();
        assert!(deny.contains(&"write_file(/Users)"));
        assert!(deny.contains(&"read_file(/Users)"));
    }

    #[test]
    fn resolves_denied_and_empty_agy_responses_gracefully() {
        let denied_json = r#"{"conversation_id":"c1","status":"SUCCESS","response":"","denied_actions":[{"action":"command"}]}"#;
        let parsed: AgyJsonResponse = serde_json::from_str(denied_json).unwrap();
        let has_denied = parsed.denied_actions.as_deref().is_some_and(|v| !v.is_empty());
        assert_eq!(
            resolve_success_response(parsed.response.as_deref(), has_denied),
            "唔，这个操作超出了当前会话的权限范围，我这边没法执行哦"
        );

        let empty_json = r#"{"conversation_id":"c2","status":"SUCCESS","response":"   "}"#;
        let parsed_empty: AgyJsonResponse = serde_json::from_str(empty_json).unwrap();
        assert_eq!(
            resolve_success_response(
                parsed_empty.response.as_deref(),
                parsed_empty.denied_actions.as_deref().is_some_and(|v| !v.is_empty()),
            ),
            "（空回复）"
        );

        assert_eq!(
            resolve_success_response(Some("  正常回复  "), true),
            "正常回复"
        );
    }

    #[test]
    fn extracts_final_response_skipping_tool_narration_and_trailing_noreply() {
        // Case 1: Intermediate tool-calling narrations + real final reply + background task [[noreply]]
        let transcript = [
            r#"{"type":"USER_INPUT","content":"旧问题"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"旧回复"}"#,
            r#"{"type":"USER_INPUT","content":"新问题"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Setting up build cache on worker...","tool_calls":[{"name":"run_command"}]}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Claiming lemma now.","tool_calls":[{"name":"run_command"}]}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"好啦，已经跑完并验证通过啦！"}"#,
            r#"{"type":"SYSTEM_MESSAGE","content":"Task task-5150 finished"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"[[noreply]]"}"#,
        ]
        .join("\n");
        assert_eq!(
            extract_final_turn_response_from_transcript_text(&transcript).as_deref(),
            Some("好啦，已经跑完并验证通过啦！")
        );

        // Case 2: Intentional pure [[noreply]] turn
        let silent = [
            r#"{"type":"USER_INPUT","content":"路过插一句"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"[[noreply]]"}"#,
        ]
        .join("\n");
        assert_eq!(
            extract_final_turn_response_from_transcript_text(&silent).as_deref(),
            Some("[[noreply]]")
        );

        // Case 3: Reactive background-task wait narrations (tool_calls=[]) before SYSTEM_MESSAGE wakeups
        let bg_waits = [
            r#"{"type":"USER_INPUT","content":"跑一下搜索"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"","tool_calls":[{"name":"run_command"}]}"#,
            r#"{"type":"GENERIC","content":"Tool is running as a background task"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Waiting for task-1 to complete."}"#,
            r#"{"type":"SYSTEM_MESSAGE","content":"Task task-1 finished"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Still waiting for task-2 to complete."}"#,
            r#"{"type":"SYSTEM_MESSAGE","content":"Task task-2 finished"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"","tool_calls":[{"name":"write_file"}]}"#,
            r#"{"type":"GENERIC","content":"Created file."}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"交卷啦！！[[split]] 跑完啦"}"#,
        ]
        .join("\n");
        assert_eq!(
            extract_final_turn_response_from_transcript_text(&bg_waits).as_deref(),
            Some("交卷啦！！[[split]] 跑完啦")
        );

        // Case 4: Silent autonomous turn that waited on a background task before final [[noreply]]
        let silent_with_bg = [
            r#"{"type":"USER_INPUT","content":"[自主清醒时刻]"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"","tool_calls":[{"name":"run_command"}]}"#,
            r#"{"type":"GENERIC","content":"Tool is running as a background task"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"Waiting for background check."}"#,
            r#"{"type":"SYSTEM_MESSAGE","content":"Task finished"}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"","tool_calls":[{"name":"write_file"}]}"#,
            r#"{"type":"GENERIC","content":"Updated diary."}"#,
            r#"{"type":"PLANNER_RESPONSE","content":"[[noreply]]"}"#,
        ]
        .join("\n");
        assert_eq!(
            extract_final_turn_response_from_transcript_text(&silent_with_bg).as_deref(),
            Some("[[noreply]]")
        );
    }

    #[test]
    fn classifies_recoverable_network_errors_accurately() {
        assert!(is_recoverable_network_error(
            "agy 执行失败: Eligibility check failed: Post \"https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist\": EOF"
        ));
        assert!(is_recoverable_network_error(
            "agy 执行失败: There was a network issue connecting to the server, please try again."
        ));
        assert!(is_recoverable_network_error("Antigravity 响应超时（>300s）"));
        assert!(is_recoverable_network_error("code 400: User location is not supported"));

        assert!(!is_recoverable_network_error("解析 agy JSON 失败: expected value"));
        assert!(!is_recoverable_network_error("agy 执行失败: authentication failed"));
        assert!(!is_recoverable_network_error("权限拒绝：不允许访问"));
    }

    #[test]
    fn sanitize_cli_arg_strips_nul_bytes_without_allocating_for_clean_text() {
        let clean = sanitize_cli_arg("正常文本\n第二行");
        assert!(matches!(clean, std::borrow::Cow::Borrowed(_)));
        assert_eq!(clean.as_ref(), "正常文本\n第二行");

        let dirty = sanitize_cli_arg("第一段\n\0第二段\0结尾");
        assert!(matches!(dirty, std::borrow::Cow::Owned(_)));
        assert_eq!(dirty.as_ref(), "第一段\n第二段结尾");
        assert!(!dirty.as_bytes().contains(&0));
    }

    #[test]
    fn resolve_ask_cwd_always_uses_persistent_guest_cwd() {
        let owner_dir = Path::new("/opt/workspace");
        let guest_dir = Path::new("/opt/workspace/madoka/empty_cwd");
        assert_eq!(resolve_ask_cwd(true, owner_dir, guest_dir), owner_dir);
        assert_eq!(resolve_ask_cwd(false, owner_dir, guest_dir), guest_dir);
    }

    #[test]
    fn detects_guest_conversations_bound_to_ephemeral_media_dirs() {
        let tmp_home = std::env::temp_dir().join(format!(
            "madoka-guest-ws-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let db_dir = tmp_home.join(".gemini/antigravity-cli");
        std::fs::create_dir_all(&db_dir).unwrap();
        let db_path = db_dir.join("conversation_summaries.db");

        let init_sql = r#"
            PRAGMA journal_mode = WAL;
            CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY,
                workspace_uris TEXT NOT NULL
            );
            INSERT INTO conversation_summaries VALUES
                ('bad-conv-1', '["file:///private/tmp/madoka-media/turn-26183-109"]'),
                ('good-conv-2', '["file:///opt/workspace/madoka/empty_cwd"]');
        "#;
        let status = std::process::Command::new("/usr/bin/sqlite3")
            .arg(&db_path)
            .arg(init_sql)
            .status()
            .expect("sqlite3 should be available");
        assert!(status.success());
        // Simulate idle WAL database with no active -shm file (where sqlite3 -readonly fails with code 14).
        let _ = std::fs::remove_file(db_dir.join("conversation_summaries.db-shm"));
        let _ = std::fs::remove_file(db_dir.join("conversation_summaries.db-wal"));

        assert!(guest_conversation_has_ephemeral_workspace(&tmp_home, "bad-conv-1"));
        assert!(!guest_conversation_has_ephemeral_workspace(&tmp_home, "good-conv-2"));
        assert!(!guest_conversation_has_ephemeral_workspace(&tmp_home, "missing-conv"));
        assert!(!guest_conversation_has_ephemeral_workspace(&tmp_home, "bad' OR '1'='1"));

        let _ = std::fs::remove_dir_all(&tmp_home);
    }

    #[test]
    fn stream_watch_state_tracks_tools_resume_and_result() {
        let mut st = StreamWatchState::default();
        assert!(st.ingest_line(r#"{"event":"init","conversation_id":"conv-1","init":{"model":"m"}}"#));
        assert_eq!(st.conversation_id.as_deref(), Some("conv-1"));
        assert!(!st.user_input_persisted);
        assert!(!st.is_paused_for_tool());

        // Resumed turn user_input + system_message do NOT count as work steps or pause timer
        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"conversation_id":"conv-1","step_index":2,"state":"DONE","step_type":"user_input"}}"#));
        assert!(st.user_input_persisted);
        assert!(!st.saw_any_work_step);
        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"conversation_id":"conv-1","step_index":3,"state":"DONE","step_type":"system_message"}}"#));
        assert!(!st.saw_any_work_step);
        assert!(!st.is_paused_for_tool());

        // Parallel tools pause watchdog until ALL finish
        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"step_index":4,"state":"ACTIVE","step_type":"tool","tool_name":"run_command"}}"#));
        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"step_index":5,"state":"ACTIVE","step_type":"tool","tool_name":"search_web"}}"#));
        assert!(st.saw_any_work_step);
        assert!(st.is_paused_for_tool());

        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"step_index":4,"state":"DONE","step_type":"tool","tool_name":"run_command"}}"#));
        assert!(st.is_paused_for_tool(), "step 5 is still active");

        assert!(st.ingest_line(r#"{"event":"step_update","step_update":{"step_index":5,"state":"DONE","step_type":"tool","tool_name":"search_web"}}"#));
        assert!(!st.is_paused_for_tool(), "all tools finished");

        // Final result unwraps nested result object
        assert!(st.ingest_line(r#"{"event":"result","result":{"conversation_id":"conv-1","status":"SUCCESS","response":"搞定啦"}}"#));
        let res = st.final_result.expect("result should be parsed");
        assert_eq!(res.status.as_deref(), Some("SUCCESS"));
        assert_eq!(res.response.as_deref(), Some("搞定啦"));
    }

    #[test]
    fn stream_idle_budget_and_retry_plan_prevent_false_kills_and_duplicates() {
        // Normal model: 60s -> 120s -> disabled
        assert_eq!(compute_stream_idle_budget(60, None, 0), 60);
        assert_eq!(compute_stream_idle_budget(60, Some("gemini-4-hydrogen-medium"), 0), 60);
        assert_eq!(compute_stream_idle_budget(60, None, 1), 120);
        assert_eq!(compute_stream_idle_budget(60, None, 2), 0);

        // Heavy reasoning models get 120s initial grace floor -> 240s -> disabled
        assert_eq!(compute_stream_idle_budget(60, Some("Gemini 4 Neon (High)"), 0), 120);
        assert_eq!(compute_stream_idle_budget(60, Some("Gemini 4 Neon (High)"), 1), 240);
        assert_eq!(compute_stream_idle_budget(60, Some("Gemini 4 Neon (High)"), 2), 0);

        // 0 disables watchdog entirely
        assert_eq!(compute_stream_idle_budget(0, None, 0), 0);

        // Retry plan: before user_input -> exact same conv & prompt
        let before_ui = StreamIdleInfo {
            elapsed_secs: 60,
            conversation_id: Some("c1".into()),
            user_input_persisted: false,
            saw_any_work_step: false,
        };
        assert_eq!(
            plan_stream_idle_retry(&before_ui, Some("c1"), "orig"),
            (Some("c1".into()), "orig".into(), "before_user_input")
        );

        // Fresh new conv stalled before any work -> start clean (None) with orig prompt
        let fresh_stall = StreamIdleInfo {
            elapsed_secs: 60,
            conversation_id: Some("orphan".into()),
            user_input_persisted: true,
            saw_any_work_step: false,
        };
        assert_eq!(
            plan_stream_idle_retry(&fresh_stall, None, "orig"),
            (None, "orig".into(), "fresh_new_conv")
        );

        // Existing conv or mid-turn after tools -> resume with continuation prompt (no duplicate tools/user msg)
        let mid_turn = StreamIdleInfo {
            elapsed_secs: 60,
            conversation_id: Some("c2".into()),
            user_input_persisted: true,
            saw_any_work_step: true,
        };
        let (cid, prompt, mode) = plan_stream_idle_retry(&mid_turn, Some("c2"), "orig");
        assert_eq!(cid.as_deref(), Some("c2"));
        assert_eq!(mode, "resume_continuation");
        assert!(prompt.contains("自动重连"));
    }

    #[tokio::test]
    async fn stream_watchdog_pauses_during_active_tools_and_fires_on_true_stall() {
        let (_tx, mut cancel_rx) = watch::channel(false);

        // 1. Active tool runs 4s while idle_timeout is 2s -> MUST NOT false-kill!
        let mut tool_cmd = Command::new("/bin/sh");
        tool_cmd
            .arg("-c")
            .arg(
                r#"printf '%s\n' '{"event":"init","conversation_id":"t-conv"}'
printf '%s\n' '{"event":"step_update","step_update":{"step_index":0,"state":"DONE","step_type":"user_input"}}'
printf '%s\n' '{"event":"step_update","step_update":{"step_index":1,"state":"ACTIVE","step_type":"tool","tool_name":"run_command"}}'
sleep 4
printf '%s\n' '{"event":"step_update","step_update":{"step_index":1,"state":"DONE","step_type":"tool","tool_name":"run_command"}}'
printf '%s\n' '{"event":"result","result":{"conversation_id":"t-conv","status":"SUCCESS","response":"tool-ok"}}'"#,
            )
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);
        let ok_res = run_ask_command_streaming(&mut tool_cmd, 0, 2, None, None, &mut cancel_rx)
            .await
            .expect("active tool should pause idle watchdog and succeed");
        assert_eq!(ok_res.response.as_deref(), Some("tool-ok"));

        // 2. True silent stall after user_input DONE with idle_timeout=2s -> MUST fire quickly!
        let mut stall_cmd = Command::new("/bin/sh");
        stall_cmd
            .arg("-c")
            .arg(
                r#"printf '%s\n' '{"event":"init","conversation_id":"s-conv"}'
printf '%s\n' '{"event":"step_update","step_update":{"step_index":0,"state":"DONE","step_type":"user_input"}}'
sleep 20"#,
            )
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);
        let started = Instant::now();
        let err = run_ask_command_streaming(&mut stall_cmd, 0, 2, None, None, &mut cancel_rx)
            .await
            .expect_err("silent stall should trigger StreamIdleTimeout");
        assert!(started.elapsed() < Duration::from_secs(8));
        match err {
            AskExecError::StreamIdleTimeout(info) => {
                assert_eq!(info.conversation_id.as_deref(), Some("s-conv"));
                assert!(info.user_input_persisted);
                assert!(!info.saw_any_work_step);
            }
            other => panic!("expected StreamIdleTimeout, got {other:?}"),
        }
    }

    #[test]
    fn stream_watch_forwards_deltas_and_resets_on_tool_step() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut st = StreamWatchState::default();
        assert!(st.ingest_line_with_stream(
            r#"{"event":"step_update","step_update":{"step_index":2,"state":"ACTIVE","step_type":"agent_response","text_delta":"先帮你"}}"#,
            Some(&tx),
        ));
        assert!(st.ingest_line_with_stream(
            r#"{"event":"step_update","step_update":{"step_index":2,"state":"ACTIVE","step_type":"agent_response","text_delta":"查一下"}}"#,
            Some(&tx),
        ));
        // Intermediate tool call resets obsolete pre-tool narration.
        assert!(st.ingest_line_with_stream(
            r#"{"event":"step_update","step_update":{"step_index":3,"state":"ACTIVE","step_type":"tool","tool_name":"read_file"}}"#,
            Some(&tx),
        ));
        assert!(st.ingest_line_with_stream(
            r#"{"event":"step_update","step_update":{"step_index":4,"state":"ACTIVE","step_type":"agent_response","text_delta":"查到了"}}"#,
            Some(&tx),
        ));

        let mut events = Vec::new();
        while let Ok(ev) = rx.try_recv() {
            events.push(ev);
        }
        assert_eq!(
            events,
            vec![
                StreamChunk::Delta("先帮你".into()),
                StreamChunk::Delta("查一下".into()),
                StreamChunk::Reset,
                StreamChunk::Delta("查到了".into()),
            ]
        );
    }

    #[test]
    fn sync_guest_skills_dir_materializes_sanitized_subset_and_cleans_stale() {
        let nanos = SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root = std::env::temp_dir().join(format!(
            "madoka-guest-skills-test-{}-{nanos}",
            std::process::id()
        ));
        let src = root.join("src_skills");
        let staging = root.join("staging");
        let guest_home = root.join("guest_home");

        // Skill A: has both GUEST_SKILL.md and SKILL.md + sensitive .env + scripts + safe references.
        let skill_a = src.join("demo-service");
        std::fs::create_dir_all(skill_a.join("scripts")).unwrap();
        std::fs::create_dir_all(skill_a.join("references")).unwrap();
        std::fs::write(skill_a.join("SKILL.md"), "owner version with /Users/secret").unwrap();
        std::fs::write(skill_a.join("GUEST_SKILL.md"), "guest sanitized version").unwrap();
        std::fs::write(skill_a.join(".env"), "API_KEY=secret").unwrap();
        std::fs::write(skill_a.join("scripts/run.py"), "print('host')").unwrap();
        std::fs::write(skill_a.join("references/guide.md"), "safe reference").unwrap();
        std::fs::write(skill_a.join("references/.secret.md"), "hidden").unwrap();
        std::fs::write(skill_a.join("references/leak.env"), "SECRET=1").unwrap();

        // Skill B: only SKILL.md.
        let skill_b = src.join("chuanzi-banter");
        std::fs::create_dir_all(&skill_b).unwrap();
        std::fs::write(skill_b.join("SKILL.md"), "banter guide").unwrap();

        // Skill C: sensitive owner-only skill (not whitelisted).
        let skill_c = src.join("bitwarden");
        std::fs::create_dir_all(&skill_c).unwrap();
        std::fs::write(skill_c.join("SKILL.md"), "vault").unwrap();

        let synced = sync_guest_skills_dir(
            &src,
            &staging,
            &guest_home,
            &[
                "demo-service".to_string(),
                "chuanzi-banter".to_string(),
                "../escape".to_string(),
                "missing-skill".to_string(),
            ],
        )
        .unwrap();
        assert_eq!(
            synced,
            vec!["demo-service".to_string(), "chuanzi-banter".to_string()]
        );

        // Prefers GUEST_SKILL.md and strips .env / scripts / hidden / non-md refs.
        assert_eq!(
            std::fs::read_to_string(staging.join("demo-service/SKILL.md")).unwrap(),
            "guest sanitized version"
        );
        assert!(!staging.join("demo-service/.env").exists());
        assert!(!staging.join("demo-service/scripts").exists());
        assert_eq!(
            std::fs::read_to_string(staging.join("demo-service/references/guide.md")).unwrap(),
            "safe reference"
        );
        assert!(!staging.join("demo-service/references/.secret.md").exists());
        assert!(!staging.join("demo-service/references/leak.env").exists());
        assert!(!staging.join("bitwarden").exists());
        assert_eq!(
            std::fs::read_to_string(staging.join("chuanzi-banter/SKILL.md")).unwrap(),
            "banter guide"
        );

        // Manifest points to staging dir with include_only.
        let manifest_raw =
            std::fs::read_to_string(guest_home.join(".gemini/config/skills.json")).unwrap();
        let manifest: Value = serde_json::from_str(&manifest_raw).unwrap();
        assert_eq!(manifest["entries"][0]["path"], staging.to_string_lossy().as_ref());
        assert_eq!(
            manifest["entries"][0]["include_only"],
            serde_json::json!(["demo-service", "chuanzi-banter"])
        );

        // Hot-reload removal cleans stale directory and updates skills.json.
        let synced2 = sync_guest_skills_dir(
            &src,
            &staging,
            &guest_home,
            &["chuanzi-banter".to_string()],
        )
        .unwrap();
        assert_eq!(synced2, vec!["chuanzi-banter".to_string()]);
        assert!(!staging.join("demo-service").exists());
        assert!(staging.join("chuanzi-banter/SKILL.md").is_file());

        // Empty whitelist empties staging and writes entries: [].
        let synced3 = sync_guest_skills_dir(&src, &staging, &guest_home, &[]).unwrap();
        assert!(synced3.is_empty());
        assert!(!staging.join("chuanzi-banter").exists());
        let manifest_empty: Value = serde_json::from_str(
            &std::fs::read_to_string(guest_home.join(".gemini/config/skills.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(manifest_empty["entries"], serde_json::json!([]));

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn guest_scoped_settings_allow_guest_skills_dir_and_content_scopes_while_denying_users() {
        let mut tools = test_tools();
        tools.guest_skills_dir = Some(std::path::PathBuf::from("/tmp/madoka-guest-skills"));
        let json_str = build_guest_scoped_settings(
            Path::new("/tmp/madoka-media/turn-99"),
            Some(GuestScope::Group(100001)),
            &[],
            &tools,
        );
        let v: Value = serde_json::from_str(&json_str).unwrap();
        let allow: Vec<&str> = v["permissions"]["allow"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|x| x.as_str())
            .collect();
        let deny: Vec<&str> = v["permissions"]["deny"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|x| x.as_str())
            .collect();

        assert!(allow.contains(&"read_file(/tmp/madoka-guest-skills)"));
        assert!(allow.contains(&"read_file(/private/tmp/madoka-guest-skills)"));
        assert!(allow.iter().any(|r| r.contains("biliscope") && r.contains("frames")));
        assert!(allow.iter().any(|r| r.contains("xhsscope") && r.contains("(info|download)")));
        assert!(allow.iter().any(|r| r.contains("linuxdoscope") && r.contains("feed")));
        assert!(deny.contains(&"read_file(/Users)"));
    }
}
